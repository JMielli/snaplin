"""Embedded GStreamer video player (playbin + appsink -> Gdk.MemoryTexture) and SnapLin timeline editor."""

from __future__ import annotations

import math
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import cairo
import gi
from PIL import Image

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, Gio, GLib, Gst, Gtk

from snaplin.editor.canvas_widget import ToolStyle
from snaplin.editor.renderer import render_annotations_overlay_to_surface
from snaplin.export.still import copy_png_to_clipboard
from snaplin.i18n import tr
from snaplin.models.commands import (
    AddAnnotationCommand,
    DeleteAnnotationCommand,
    MoveAnnotationCommand,
    RestyleAnnotationCommand,
    UndoStack,
)
from snaplin.models.frame import CaptureFrame
from snaplin.models.scene import Annotation, Scene, Stroke, hex_to_rgba_floats
from snaplin.system import next_copy_name, sanitize_ascii_filename
from snaplin.ui.widgets import create_action_button, create_toggle_button, show_popover_menu
from snaplin.video.recorder import (
    VIDEO_COMPRESSION_PRESETS,
    VideoInfo,
    compress_video,
    cut_video_segment,
    disable_unstable_vaapi_plugins,
    estimate_compressed_size_bytes,
    export_video_to_gif,
    extract_video_frame,
    format_file_size,
    get_compression_preset,
    probe_video_info,
    render_annotated_video,
    trim_video,
)


def unpack_rgba_buffer(
    data: bytes,
    width: int,
    height: int,
    stride: int = 0,
    offset: int = 0,
) -> Optional[bytes]:
    """Extract tightly packed RGBA8 bytes from a GStreamer buffer honoring VideoMeta stride/offset."""
    w = int(width)
    h = int(height)
    if w <= 0 or h <= 0:
        return None
    row_bytes = w * 4
    eff_stride = int(stride) if int(stride) >= row_bytes else row_bytes
    off = max(0, int(offset))
    needed = off + (h - 1) * eff_stride + row_bytes
    if len(data) < needed:
        return None
    if off == 0 and eff_stride == row_bytes:
        expected = row_bytes * h
        return data if len(data) == expected else data[:expected]
    out = bytearray(row_bytes * h)
    for y in range(h):
        src_start = off + y * eff_stride
        dst_start = y * row_bytes
        out[dst_start : dst_start + row_bytes] = data[src_start : src_start + row_bytes]
    return bytes(out)


def format_timecode(sec: float) -> str:
    sec = max(0.0, float(sec))
    mins = int(sec // 60)
    rem = sec - mins * 60
    return f"{mins:02d}:{rem:04.1f}"


def format_ruler_tick(sec: float) -> str:
    sec = max(0.0, float(sec))
    mins = int(sec // 60)
    secs = int(round(sec - mins * 60))
    if secs == 60:
        mins += 1
        secs = 0
    return f"{mins:02d}:{secs:02d}"


def choose_ruler_step(duration: float, track_w: float) -> float:
    """Choose a clean human-friendly tick interval in seconds adapted to available pixel width."""
    if duration <= 0.0 or track_w <= 0.0:
        return 1.0
    max_labels = max(2, int(track_w // 96))
    raw_step = duration / max_labels
    for cand in (0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 30.0, 60.0, 120.0, 300.0, 600.0):
        if cand >= raw_step:
            return cand
    return 600.0


def choose_ruler_sub_step(step: float) -> float:
    """Return a clean minor-tick subdivision in seconds for a given major ruler step."""
    sub_map = {
        0.1: 0.05,
        0.2: 0.1,
        0.5: 0.1,
        1.0: 0.2,
        2.0: 0.5,
        5.0: 1.0,
        10.0: 2.0,
        15.0: 5.0,
        30.0: 5.0,
        60.0: 15.0,
    }
    if step in sub_map:
        return sub_map[step]
    return max(0.05, float(step) / 4.0)


def clamp_timeline_zoom(zoom: float, duration: float = 0.0) -> float:
    """Clamp timeline zoom factor between 1.0 and a duration-scaled upper bound."""
    dur = max(0.0, float(duration))
    max_zoom = max(20.0, min(60.0, dur / 1.5)) if dur > 0.0 else 10.0
    return max(1.0, min(max_zoom, float(zoom)))


def compute_timeline_content_width(viewport_w: float, zoom: float) -> int:
    """Compute timeline content width in pixels from viewport width and zoom factor."""
    vw = max(0.0, float(viewport_w))
    return max(int(vw), int(round(vw * float(zoom))))


def compute_zoom_scroll_x(
    pos_sec: float,
    duration: float,
    old_zoom: float,
    new_zoom: float,
    old_scroll_x: float,
    viewport_w: float,
    pad_x: float = 28.0,
) -> float:
    """Compute horizontal scroll offset after zooming so the playhead stays in view."""
    if viewport_w <= 0.0 or new_zoom <= 1.0 + 1e-6 or duration <= 0.0:
        return 0.0
    old_cw = compute_timeline_content_width(viewport_w, old_zoom)
    new_cw = compute_timeline_content_width(viewport_w, new_zoom)
    old_tw = max(10.0, old_cw - pad_x * 2.0)
    new_tw = max(10.0, new_cw - pad_x * 2.0)
    old_px = time_to_pixel(pos_sec, duration, pad_x, old_tw)
    new_px = time_to_pixel(pos_sec, duration, pad_x, new_tw)
    if old_scroll_x <= old_px <= old_scroll_x + viewport_w:
        anchor = old_px - old_scroll_x
    else:
        anchor = viewport_w * 0.5
    max_scroll = max(0.0, new_cw - viewport_w)
    return max(0.0, min(max_scroll, new_px - anchor))


def compute_auto_scroll_x(
    pos_x: float,
    scroll_x: float,
    viewport_w: float,
    content_w: float,
) -> Optional[float]:
    """Return a new horizontal scroll offset when pos_x moves outside the visible band."""
    if viewport_w <= 0.0 or content_w <= viewport_w + 1.0:
        return None
    margin = min(20.0, viewport_w * 0.10)
    max_scroll = max(0.0, content_w - viewport_w)
    if pos_x < scroll_x + margin:
        target = max(0.0, min(max_scroll, pos_x - margin))
    elif pos_x > scroll_x + viewport_w - margin:
        target = max(0.0, min(max_scroll, pos_x - viewport_w * 0.25))
    else:
        return None
    return target if abs(target - scroll_x) >= 1.0 else None


def build_video_sink_pipeline_description(n_threads: int) -> str:
    """Build non-leaky GStreamer video-sink bin description for smooth RGBA frame delivery."""
    threads = max(1, int(n_threads))
    return (
        f"queue max-size-buffers=4 ! "
        f"videoconvert n-threads={threads} ! video/x-raw,format=RGBA ! "
        f"appsink name=vsink emit-signals=true max-buffers=1 drop=true sync=true"
    )


def compute_fitted_video_rect(
    widget_w: float,
    widget_h: float,
    video_w: int,
    video_h: int,
) -> tuple[float, float, float, float]:
    """Return (ox, oy, draw_w, draw_h) matching Gtk.Picture aspect-preserving fit."""
    ww = max(1.0, float(widget_w))
    wh = max(1.0, float(widget_h))
    vw = max(1, int(video_w))
    vh = max(1, int(video_h))
    scale = min(ww / vw, wh / vh)
    draw_w = vw * scale
    draw_h = vh * scale
    ox = (ww - draw_w) / 2.0
    oy = (wh - draw_h) / 2.0
    return (ox, oy, draw_w, draw_h)


def widget_to_video_coords(
    wx: float,
    wy: float,
    widget_w: float,
    widget_h: float,
    video_w: int,
    video_h: int,
) -> tuple[float, float]:
    """Convert widget coordinates inside the video stage into native video pixel coordinates."""
    ox, oy, draw_w, draw_h = compute_fitted_video_rect(widget_w, widget_h, video_w, video_h)
    vx = ((wx - ox) / max(1e-6, draw_w)) * max(1, int(video_w))
    vy = ((wy - oy) / max(1e-6, draw_h)) * max(1, int(video_h))
    return (vx, vy)


def _tune_audio_sink_element(el) -> None:
    if el is None:
        return
    for prop, val in (("buffer-time", 40000), ("latency-time", 10000), ("provide-clock", False)):
        try:
            if el.find_property(prop) is not None:
                el.set_property(prop, val)
        except Exception:
            pass


def _create_low_latency_audio_sink(has_audio: bool):
    """Create a low-latency GStreamer audio sink, or non-blocking fakesink when silent."""
    if not has_audio:
        fake = Gst.ElementFactory.make("fakesink", None)
        if fake is not None:
            for prop, val in (("sync", False), ("async", False)):
                try:
                    if fake.find_property(prop) is not None:
                        fake.set_property(prop, val)
                except Exception:
                    pass
        return fake
    asink = (
        Gst.ElementFactory.make("autoaudiosink", None)
        or Gst.ElementFactory.make("pulsesink", None)
        or Gst.ElementFactory.make("fakesink", None)
    )
    if asink is not None:
        _tune_audio_sink_element(asink)
        if isinstance(asink, Gst.Bin):
            try:
                asink.connect("child-added", lambda _b, child, *_a: _tune_audio_sink_element(child))
            except Exception:
                pass
    return asink


def time_to_pixel(t: float, duration: float, track_x: float, track_w: float) -> float:
    if duration <= 0.0 or track_w <= 0.0:
        return track_x
    ratio = max(0.0, min(1.0, t / duration))
    return track_x + ratio * track_w


def pixel_to_time(px: float, duration: float, track_x: float, track_w: float) -> float:
    if duration <= 0.0 or track_w <= 0.0:
        return 0.0
    ratio = max(0.0, min(1.0, (px - track_x) / track_w))
    return ratio * duration


def clamp_trim_range(in_sec: float, out_sec: float, duration: float, min_gap: float = 0.1) -> tuple[float, float]:
    dur = max(0.0, float(duration))
    if dur <= min_gap:
        return (0.0, dur)
    i = max(0.0, min(dur - min_gap, float(in_sec)))
    o = max(i + min_gap, min(dur, float(out_sec)))
    return (i, o)


TRIM_LANE_BOTTOM = 30.0
TRACK_BAR_Y = 52.0
TRACK_BAR_H = 22.0
TIMELINE_MIN_HEIGHT = 132
TIMELINE_DEFAULT_HEIGHT = 156
TIMELINE_MAX_HEIGHT = 380
RULER_HEIGHT = 28.0


def compute_default_annotation_span(
    pos_sec: float,
    in_sec: float,
    out_sec: float,
    duration: float,
    default_len: float = 3.0,
    min_span: float = 0.2,
) -> tuple[float, float]:
    """Return initial [start_sec, end_sec] for a newly added video annotation.

    Uses IN -> OUT if the user explicitly customized the trim span; otherwise creates a
    short window starting at the current playhead (default 3.0s).
    """
    dur = max(0.0, float(duration))
    if dur <= 0.0:
        s = max(0.0, float(pos_sec))
        return (round(s, 2), round(s + max(min_span, float(default_len)), 2))

    custom_in_out = (float(in_sec) > 0.05) or (float(out_sec) < dur - 0.05)
    if custom_in_out and (float(out_sec) - float(in_sec)) >= min(dur, min_span):
        s = max(0.0, min(dur, float(in_sec)))
        e = max(s, min(dur, float(out_sec)))
        return (round(s, 2), round(e, 2))

    p = max(0.0, min(dur, float(pos_sec)))
    span = min(dur, max(min_span, float(default_len)))
    s = p
    e = min(dur, s + span)
    if e - s < min(dur, 0.5):
        s = max(0.0, dur - span)
        e = dur
    return (round(s, 2), round(e, 2))


@dataclass(frozen=True)
class TimelineAnnotationSpan:
    """Descriptor for an annotation/effect span rendered in the timeline's lower track."""

    ann_id: int
    kind: str
    start_sec: float
    end_sec: float
    color_hex: str = "#22D3EEFF"
    label: str = ""
    variant: str = ""


def pack_annotation_lanes(spans: list[TimelineAnnotationSpan]) -> tuple[dict[int, int], int]:
    """Greedily pack overlapping spans into non-overlapping horizontal lanes."""
    if not spans:
        return ({}, 1)
    ordered = sorted(spans, key=lambda s: (float(s.start_sec), float(s.end_sec), int(s.ann_id)))
    lane_ends: list[float] = []
    assignments: dict[int, int] = {}
    for sp in ordered:
        start_s = float(sp.start_sec)
        end_s = max(start_s, float(sp.end_sec))
        placed = -1
        for i, last_end in enumerate(lane_ends):
            if last_end <= start_s + 1e-4:
                lane_ends[i] = end_s
                placed = i
                break
        if placed < 0:
            placed = len(lane_ends)
            lane_ends.append(end_s)
        assignments[sp.ann_id] = placed
    return (assignments, max(1, len(lane_ends)))


@dataclass(frozen=True)
class TimelineLayout:
    """Computed vertical geometry for VideoTimelineBar."""

    trim_lane_bottom: float
    playhead_pill_y: float
    track_bar_y: float
    track_bar_h: float
    ann_band_y: float
    ann_band_h: float
    ruler_y: float
    row_h: float
    row_gap: float
    lane_count: int


def compute_timeline_layout(height: float, lane_count: int = 1) -> TimelineLayout:
    """Compute vertical lane coordinates expanding the annotation band with widget height."""
    h = max(float(TIMELINE_MIN_HEIGHT), float(height))
    trim_lane_bottom = TRIM_LANE_BOTTOM
    playhead_pill_y = 32.0
    track_bar_y = TRACK_BAR_Y
    track_bar_h = TRACK_BAR_H
    ann_band_y = track_bar_y + track_bar_h + 2.0
    ruler_y = max(ann_band_y + 26.0, h - RULER_HEIGHT)
    ann_band_h = max(24.0, ruler_y - ann_band_y - 4.0)
    lanes = max(1, int(lane_count))
    pad_v = 3.0
    row_gap = 3.0 if lanes > 1 else 0.0
    avail = max(16.0, ann_band_h - pad_v * 2.0 - row_gap * (lanes - 1))
    row_h = max(14.0, min(28.0, avail / lanes))
    return TimelineLayout(
        trim_lane_bottom=trim_lane_bottom,
        playhead_pill_y=playhead_pill_y,
        track_bar_y=track_bar_y,
        track_bar_h=track_bar_h,
        ann_band_y=ann_band_y,
        ann_band_h=ann_band_h,
        ruler_y=ruler_y,
        row_h=row_h,
        row_gap=row_gap,
        lane_count=lanes,
    )


def pick_timeline_drag_target(
    x: float,
    y: float,
    in_x: float,
    out_x: float,
    pos_x: float,
    *,
    bar_y: float = TRACK_BAR_Y,
    bar_h: float = TRACK_BAR_H,
) -> str:
    """Decide whether a click at (x, y) grabs the 'in' marker, 'out' marker, or 'playhead'.

    The IN/OUT trim handles occupy a dedicated upper lane (y <= TRIM_LANE_BOTTOM) well above
    the playhead pill and video track bar, so trim handles and the timestamp selector never overlap.
    """
    d_in = abs(x - in_x)
    d_out = abs(x - out_x)

    # Dedicated upper trim-marker lane (IN/OUT pills + downward tabs)
    if y <= TRIM_LANE_BOTTOM:
        if d_in <= 40.0 and d_in <= d_out:
            return "in"
        if d_out <= 40.0:
            return "out"
        return "playhead"

    # Anywhere on the playhead pill, track bar, or timestamp ruler always scrubs the playhead
    return "playhead"


def pick_timeline_interaction(
    x: float,
    y: float,
    in_x: float,
    out_x: float,
    pos_x: float,
    span_rects: list[tuple[int, float, float, float, float]],
    layout: TimelineLayout,
    *,
    edge_tol: float = 7.0,
) -> tuple[str, Optional[int]]:
    """Hit-test timeline controls including trim handles, annotation span edges/bodies, and playhead."""
    if y <= layout.trim_lane_bottom:
        return (pick_timeline_drag_target(x, y, in_x, out_x, pos_x), None)

    if layout.ann_band_y <= y <= layout.ann_band_y + layout.ann_band_h:
        for aid, rx, ry, rw, rh in reversed(span_rects):
            if ry <= y <= ry + rh and (rx - 3.0) <= x <= (rx + rw + 3.0):
                if rw >= 14.0 and x <= rx + edge_tol:
                    return ("ann_start", aid)
                if rw >= 14.0 and x >= rx + rw - edge_tol:
                    return ("ann_end", aid)
                return ("ann_move", aid)

    return ("playhead", None)


def annotation_kind_color_rgba(kind: str, color_hex: str) -> tuple[float, float, float]:
    """Return a high-contrast RGB accent color for a timeline annotation/effect pill."""
    fixed = {
        "blur": (0.55, 0.36, 0.96),
        "highlight": (0.96, 0.76, 0.12),
        "step": (0.16, 0.78, 0.52),
        "stamp": (0.96, 0.62, 0.14),
        "magnify": (0.14, 0.78, 0.92),
    }
    if kind in fixed:
        return fixed[kind]
    try:
        r, g, b, _a = hex_to_rgba_floats(color_hex)
        # Lift very dark colors so icons/bars stay legible on the dark timeline background
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        if lum < 0.25:
            return (0.36, 0.64, 0.96)
        return (r, g, b)
    except Exception:
        return (0.20, 0.76, 0.90)


def _tl_rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    r = max(0.0, min(r, w / 2.0, h / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + w - r, y + h - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + h - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


def draw_annotation_kind_icon(
    cr: cairo.Context,
    kind: str,
    cx: float,
    cy: float,
    size: float,
) -> None:
    """Draw a crisp pure-Cairo vector icon representing the annotation or effect kind."""
    s = max(8.0, float(size))
    h = s * 0.5
    cr.save()
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.set_line_width(max(1.2, s * 0.14))

    if kind == "blur":
        cell = s / 3.0
        x0, y0 = cx - h, cy - h
        for row in range(3):
            for col in range(3):
                if (row + col) % 2 == 0:
                    cr.rectangle(x0 + col * cell + 0.4, y0 + row * cell + 0.4, cell - 0.8, cell - 0.8)
        cr.fill()
    elif kind == "arrow":
        x1, y1 = cx - h * 0.85, cy + h * 0.75
        x2, y2 = cx + h * 0.85, cy - h * 0.75
        cr.move_to(x1, y1)
        cr.line_to(x2, y2)
        cr.stroke()
        ang = math.atan2(y2 - y1, x2 - x1)
        hl = s * 0.42
        for da in (-0.52, 0.52):
            cr.move_to(x2, y2)
            cr.line_to(x2 - hl * math.cos(ang + da), y2 - hl * math.sin(ang + da))
            cr.stroke()
    elif kind == "line":
        cr.move_to(cx - h * 0.85, cy + h * 0.7)
        cr.line_to(cx + h * 0.85, cy - h * 0.7)
        cr.stroke()
    elif kind == "shape":
        _tl_rounded_rect(cr, cx - h * 0.82, cy - h * 0.68, s * 0.82, s * 0.68, s * 0.14)
        cr.stroke()
    elif kind == "callout":
        _tl_rounded_rect(cr, cx - h * 0.85, cy - h * 0.78, s * 0.85, s * 0.56, s * 0.16)
        cr.stroke()
        cr.move_to(cx - h * 0.35, cy + h * 0.34)
        cr.line_to(cx - h * 0.55, cy + h * 0.85)
        cr.line_to(cx + h * 0.05, cy + h * 0.34)
        cr.stroke()
    elif kind == "text":
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(s * 0.95)
        ext = cr.text_extents("T")
        cr.move_to(cx - ext.width / 2.0 - ext.x_bearing, cy - ext.height / 2.0 - ext.y_bearing)
        cr.show_text("T")
    elif kind == "highlight":
        cr.move_to(cx - h * 0.8, cy + h * 0.75)
        cr.line_to(cx + h * 0.8, cy + h * 0.75)
        cr.stroke()
        cr.move_to(cx - h * 0.45, cy + h * 0.35)
        cr.line_to(cx + h * 0.45, cy - h * 0.75)
        cr.line_to(cx + h * 0.78, cy - h * 0.42)
        cr.line_to(cx - h * 0.12, cy + h * 0.65)
        cr.close_path()
        cr.fill()
    elif kind == "pen":
        cr.move_to(cx - h * 0.85, cy + h * 0.55)
        cr.curve_to(cx - h * 0.25, cy - h * 0.8, cx + h * 0.25, cy + h * 0.8, cx + h * 0.85, cy - h * 0.55)
        cr.stroke()
    elif kind == "step":
        cr.arc(cx, cy, h * 0.85, 0.0, math.tau)
        cr.stroke()
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(s * 0.62)
        ext = cr.text_extents("1")
        cr.move_to(cx - ext.width / 2.0 - ext.x_bearing, cy - ext.height / 2.0 - ext.y_bearing)
        cr.show_text("1")
    elif kind == "stamp":
        pts = []
        for i in range(10):
            ang = -math.pi / 2.0 + i * (math.pi / 5.0)
            rad = h * 0.92 if i % 2 == 0 else h * 0.42
            pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
        cr.move_to(*pts[0])
        for px, py in pts[1:]:
            cr.line_to(px, py)
        cr.close_path()
        cr.fill()
    elif kind == "magnify":
        r = h * 0.58
        mcx, mcy = cx - h * 0.16, cy - h * 0.16
        cr.arc(mcx, mcy, r, 0.0, math.tau)
        cr.stroke()
        cr.move_to(mcx + r * 0.72, mcy + r * 0.72)
        cr.line_to(cx + h * 0.88, cy + h * 0.88)
        cr.stroke()
    else:
        cr.arc(cx, cy, h * 0.55, 0.0, math.tau)
        cr.fill()

    cr.restore()


class VideoTimelineBar(Gtk.DrawingArea):
    """Interactive Cairo timeline with IN/OUT trim lane, video track, annotation/effect icons band, and zoomable ruler."""

    PAD_X = 28.0

    def __init__(
        self,
        on_seek: Callable[..., None],
        on_range_changed: Callable[[float, float], None],
        on_annotation_selected: Optional[Callable[[int], None]] = None,
        on_annotation_time_preview: Optional[Callable[[int, float, float], None]] = None,
        on_annotation_time_committed: Optional[Callable[[int, float, float, float, float], None]] = None,
    ) -> None:
        super().__init__()
        self.set_content_height(TIMELINE_MIN_HEIGHT)
        self.set_size_request(-1, TIMELINE_MIN_HEIGHT)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_draw_func(self._on_draw)

        self._on_seek = on_seek
        self._on_range_changed = on_range_changed
        self._on_annotation_selected = on_annotation_selected
        self._on_annotation_time_preview = on_annotation_time_preview
        self._on_annotation_time_committed = on_annotation_time_committed

        self.duration: float = 0.0
        self.position: float = 0.0
        self.in_sec: float = 0.0
        self.out_sec: float = 0.0
        self.zoom: float = 1.0
        self.scroll_x: float = 0.0
        self._drag_target: Optional[str] = None  # "in" | "out" | "playhead" | "ann_start" | "ann_end" | "ann_move"
        self._drag_start_x: float = 0.0
        self._drag_ann_id: Optional[int] = None
        self._drag_ann_orig: tuple[float, float] = (0.0, 0.0)
        self._drag_ann_cur: tuple[float, float] = (0.0, 0.0)
        self._drag_ann_moved: bool = False
        self._spans: list[TimelineAnnotationSpan] = []
        self._selected_ann_id: Optional[int] = None
        self._hovered_ann_id: Optional[int] = None

        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.add_controller(drag)

        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_motion_leave)
        self.add_controller(motion)

    def configure(self, duration: float) -> None:
        self.duration = max(0.0, float(duration))
        self.position = 0.0
        self.in_sec = 0.0
        self.out_sec = self.duration
        self.zoom = clamp_timeline_zoom(self.zoom, self.duration)
        if self.zoom <= 1.0 + 1e-6:
            self.scroll_x = 0.0
        self.queue_draw()

    def virtual_content_width(self, viewport_w: Optional[float] = None) -> int:
        vw = float(viewport_w) if viewport_w is not None else float(self.get_width())
        return compute_timeline_content_width(vw, self.zoom)

    def _clamped_scroll_x(self, viewport_w: float) -> float:
        if viewport_w <= 0.0 or self.zoom <= 1.0 + 1e-6:
            return 0.0
        cw = float(compute_timeline_content_width(viewport_w, self.zoom))
        max_scroll = max(0.0, cw - viewport_w)
        return max(0.0, min(max_scroll, float(self.scroll_x)))

    def set_zoom(self, zoom: float, viewport_w: float = 0.0) -> None:
        self.zoom = clamp_timeline_zoom(zoom, self.duration)
        vw = float(viewport_w) if viewport_w > 0.0 else float(self.get_width())
        self.scroll_x = self._clamped_scroll_x(vw)
        self.queue_draw()

    def set_scroll_x(self, scroll_x: float, viewport_w: float = 0.0) -> None:
        vw = float(viewport_w) if viewport_w > 0.0 else float(self.get_width())
        if vw > 0.0:
            cw = float(compute_timeline_content_width(vw, self.zoom))
            max_scroll = max(0.0, cw - vw)
            new_sx = 0.0 if self.zoom <= 1.0 + 1e-6 else max(0.0, min(max_scroll, float(scroll_x)))
        else:
            new_sx = 0.0 if self.zoom <= 1.0 + 1e-6 else max(0.0, float(scroll_x))
        if abs(new_sx - self.scroll_x) >= 0.25 or (new_sx == 0.0 and self.scroll_x != 0.0):
            self.scroll_x = new_sx
            self.queue_draw()
        else:
            self.scroll_x = new_sx

    def set_position(self, pos: float) -> None:
        if self._drag_target == "playhead":
            return
        self.position = max(0.0, min(self.duration, float(pos)))
        self.queue_draw()

    def set_in_point(self, t: float) -> None:
        self.in_sec, self.out_sec = clamp_trim_range(t, self.out_sec, self.duration)
        self._on_range_changed(self.in_sec, self.out_sec)
        self.queue_draw()

    def set_out_point(self, t: float) -> None:
        self.in_sec, self.out_sec = clamp_trim_range(self.in_sec, t, self.duration)
        self._on_range_changed(self.in_sec, self.out_sec)
        self.queue_draw()

    def set_annotation_spans(
        self,
        spans: list[TimelineAnnotationSpan] | list[tuple[int, float, float]],
        selected_id: Optional[int] = None,
    ) -> None:
        normalized: list[TimelineAnnotationSpan] = []
        for item in spans:
            if isinstance(item, TimelineAnnotationSpan):
                normalized.append(item)
            else:
                aid, s_sec, e_sec = item
                normalized.append(
                    TimelineAnnotationSpan(
                        ann_id=int(aid),
                        kind="shape",
                        start_sec=float(s_sec),
                        end_sec=float(e_sec),
                    )
                )
        self._spans = normalized
        self._selected_ann_id = selected_id
        self.queue_draw()

    def _track_geom(self) -> tuple[float, float]:
        vw = max(60.0, float(self.get_width()))
        cw = max(vw, float(compute_timeline_content_width(vw, self.zoom)))
        return (self.PAD_X, max(10.0, cw - self.PAD_X * 2.0))

    def _compute_span_rects(
        self,
        vw: float,
        tx: float,
        tw: float,
        sx: float,
        height: float,
    ) -> tuple[list[tuple[int, float, float, float, float]], dict[int, TimelineAnnotationSpan], TimelineLayout]:
        assignments, lane_count = pack_annotation_lanes(self._spans)
        layout = compute_timeline_layout(height, lane_count)
        span_by_id = {sp.ann_id: sp for sp in self._spans}
        ordered = sorted(
            self._spans,
            key=lambda sp: (sp.ann_id == self._selected_ann_id, sp.ann_id),
        )
        rects: list[tuple[int, float, float, float, float]] = []
        if self.duration <= 0.0:
            return (rects, span_by_id, layout)

        pad_v = 3.0
        for sp in ordered:
            lane = assignments.get(sp.ann_id, 0)
            row_y = layout.ann_band_y + pad_v + lane * (layout.row_h + layout.row_gap)
            raw_l = time_to_pixel(sp.start_sec, self.duration, tx, tw) - sx
            raw_r = time_to_pixel(sp.end_sec, self.duration, tx, tw) - sx
            if raw_r <= 0.0 or raw_l >= vw:
                continue
            draw_l = max(0.0, raw_l)
            draw_r = min(vw, max(raw_l + 14.0, raw_r))
            if draw_r > draw_l:
                rects.append((sp.ann_id, draw_l, row_y, draw_r - draw_l, layout.row_h))
        return (rects, span_by_id, layout)

    def _on_motion_leave(self, _ctrl) -> None:
        changed = self._hovered_ann_id is not None
        self._hovered_ann_id = None
        self.set_cursor_from_name(None)
        self.set_tooltip_text(None)
        if changed:
            self.queue_draw()

    def _on_motion(self, _ctrl, x: float, y: float) -> None:
        if self._drag_target is not None or self.duration <= 0.0:
            return
        vw = float(self.get_width())
        vh = float(self.get_height() or TIMELINE_DEFAULT_HEIGHT)
        if vw <= 0.0:
            return
        tx, tw = self._track_geom()
        sx = self._clamped_scroll_x(vw)
        in_x = time_to_pixel(self.in_sec, self.duration, tx, tw) - sx
        out_x = time_to_pixel(self.out_sec, self.duration, tx, tw) - sx
        pos_x = time_to_pixel(self.position, self.duration, tx, tw) - sx
        rects, span_by_id, layout = self._compute_span_rects(vw, tx, tw, sx, vh)
        target, aid = pick_timeline_interaction(x, y, in_x, out_x, pos_x, rects, layout)

        if target in ("ann_start", "ann_end"):
            self.set_cursor_from_name("ew-resize")
        elif target == "ann_move":
            self.set_cursor_from_name("grab")
        elif target in ("in", "out"):
            self.set_cursor_from_name("pointer")
        else:
            self.set_cursor_from_name(None)

        if aid is not None and aid in span_by_id:
            sp = span_by_id[aid]
            tool_name = sp.label or sp.kind
            self.set_tooltip_text(
                tr(
                    "vid_tl_ann_tooltip",
                    tool=tool_name,
                    start=format_timecode(sp.start_sec),
                    end=format_timecode(sp.end_sec),
                )
            )
        else:
            self.set_tooltip_text(None)

        if aid != self._hovered_ann_id:
            self._hovered_ann_id = aid
            self.queue_draw()

    def _on_drag_begin(self, _g, x: float, y: float) -> None:
        if self.duration <= 0.0:
            return
        vw = float(self.get_width())
        vh = float(self.get_height() or TIMELINE_DEFAULT_HEIGHT)
        tx, tw = self._track_geom()
        sx = self._clamped_scroll_x(vw)
        in_x = time_to_pixel(self.in_sec, self.duration, tx, tw) - sx
        out_x = time_to_pixel(self.out_sec, self.duration, tx, tw) - sx
        pos_x = time_to_pixel(self.position, self.duration, tx, tw) - sx
        self._drag_start_x = x

        rects, span_by_id, layout = self._compute_span_rects(vw, tx, tw, sx, vh)
        target, aid = pick_timeline_interaction(x, y, in_x, out_x, pos_x, rects, layout)
        self._drag_target = target
        self._drag_ann_id = aid
        self._drag_ann_moved = False

        if target in ("ann_start", "ann_end", "ann_move") and aid is not None and aid in span_by_id:
            sp = span_by_id[aid]
            self._drag_ann_orig = (sp.start_sec, sp.end_sec)
            self._drag_ann_cur = (sp.start_sec, sp.end_sec)
            self._selected_ann_id = aid
            if self._on_annotation_selected is not None:
                self._on_annotation_selected(aid)
            self.queue_draw()
            return

        if self._drag_target == "playhead":
            t = pixel_to_time(x + sx, self.duration, tx, tw)
            self.position = t
            self._on_seek(t, True)
            self.queue_draw()

    def _on_drag_update(self, _g, offset_x: float, _oy: float) -> None:
        if self._drag_target is None or self.duration <= 0.0:
            return
        tx, tw = self._track_geom()
        sx = self._clamped_scroll_x(float(self.get_width()))
        x = self._drag_start_x + offset_x
        t = pixel_to_time(x + sx, self.duration, tx, tw)
        if self._drag_target == "in":
            # Move ONLY the green IN marker; keep video playhead / timestamp completely independent!
            self.in_sec, self.out_sec = clamp_trim_range(t, self.out_sec, self.duration)
            self._on_range_changed(self.in_sec, self.out_sec)
        elif self._drag_target == "out":
            # Move ONLY the red OUT marker; keep video playhead / timestamp completely independent!
            self.in_sec, self.out_sec = clamp_trim_range(self.in_sec, t, self.duration)
            self._on_range_changed(self.in_sec, self.out_sec)
        elif self._drag_target in ("ann_start", "ann_end", "ann_move") and self._drag_ann_id is not None:
            if not self._drag_ann_moved and abs(offset_x) < 2.0:
                return
            self._drag_ann_moved = True
            orig_s, orig_e = self._drag_ann_orig
            min_gap = min(0.1, self.duration)
            if self._drag_target == "ann_start":
                new_s = max(0.0, min(orig_e - min_gap, t))
                new_e = orig_e
            elif self._drag_target == "ann_end":
                new_s = orig_s
                new_e = min(self.duration, max(orig_s + min_gap, t))
            else:
                start_t = pixel_to_time(self._drag_start_x + sx, self.duration, tx, tw)
                dt = t - start_t
                span_len = max(min_gap, orig_e - orig_s)
                new_s = max(0.0, min(max(0.0, self.duration - span_len), orig_s + dt))
                new_e = min(self.duration, new_s + span_len)
            new_s = round(new_s, 2)
            new_e = round(max(new_s, new_e), 2)
            self._drag_ann_cur = (new_s, new_e)
            self._spans = [
                TimelineAnnotationSpan(
                    ann_id=sp.ann_id,
                    kind=sp.kind,
                    start_sec=new_s if sp.ann_id == self._drag_ann_id else sp.start_sec,
                    end_sec=new_e if sp.ann_id == self._drag_ann_id else sp.end_sec,
                    color_hex=sp.color_hex,
                    label=sp.label,
                    variant=sp.variant,
                )
                for sp in self._spans
            ]
            if self._on_annotation_time_preview is not None:
                self._on_annotation_time_preview(self._drag_ann_id, new_s, new_e)
        else:
            self.position = t
            self._on_seek(t, False)
        self.queue_draw()

    def _on_drag_end(self, _g, _ox: float, _oy: float) -> None:
        target = self._drag_target
        aid = self._drag_ann_id
        orig_s, orig_e = self._drag_ann_orig
        cur_s, cur_e = self._drag_ann_cur
        moved = self._drag_ann_moved

        self._drag_target = None
        self._drag_ann_id = None
        self._drag_ann_moved = False

        if target == "playhead" and self.duration > 0.0:
            self._on_seek(self.position, True)
        elif target in ("ann_start", "ann_end", "ann_move") and aid is not None:
            if moved and (abs(cur_s - orig_s) > 1e-3 or abs(cur_e - orig_e) > 1e-3):
                if self._on_annotation_time_committed is not None:
                    self._on_annotation_time_committed(aid, orig_s, orig_e, cur_s, cur_e)
            elif self.duration > 0.0:
                if self.position < orig_s - 1e-3 or self.position > orig_e + 1e-3:
                    self.position = orig_s
                    self._on_seek(orig_s, True)
                    self.queue_draw()

    def _draw_pill(
        self,
        cr: cairo.Context,
        cx: float,
        y_top: float,
        text: str,
        bg_rgba: tuple[float, float, float, float],
        fg_rgba: tuple[float, float, float, float],
        width: int,
    ) -> None:
        cr.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(10.5)
        ext = cr.text_extents(text)
        pw = ext.width + 10.0
        ph = 16.0
        px = max(4.0, min(width - pw - 4.0, cx - pw / 2.0))
        cr.set_source_rgba(*bg_rgba)
        cr.rectangle(px, y_top, pw, ph)
        cr.fill()
        cr.set_source_rgba(*fg_rgba)
        cr.move_to(px + 5.0, y_top + 12.0)
        cr.show_text(text)

    def _on_draw(self, _area, cr: cairo.Context, width: int, height: int) -> None:
        if width <= 0 or height <= 0:
            return
        vw = float(width)
        vh = float(height)
        cw = max(vw, float(compute_timeline_content_width(vw, self.zoom)))
        sx = self._clamped_scroll_x(vw)
        tx, tw = self.PAD_X, max(10.0, cw - self.PAD_X * 2.0)

        span_rects, span_by_id, layout = self._compute_span_rects(vw, tx, tw, sx, vh)
        bar_y = layout.track_bar_y
        bar_h = layout.track_bar_h
        ann_y = layout.ann_band_y
        ann_h = layout.ann_band_h
        ruler_y = layout.ruler_y

        # Background
        cr.set_source_rgba(0.11, 0.12, 0.14, 1.0)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        # Subtle upper lane separator for IN/OUT trim handles
        cr.set_source_rgba(0.15, 0.16, 0.19, 1.0)
        cr.rectangle(0, 0, width, layout.trim_lane_bottom)
        cr.fill()
        cr.set_source_rgba(0.24, 0.26, 0.30, 0.65)
        cr.set_line_width(1.0)
        cr.move_to(0, layout.trim_lane_bottom)
        cr.line_to(width, layout.trim_lane_bottom)
        cr.stroke()

        # Full track groove (clipped to visible viewport)
        groove_l = max(0.0, tx - sx)
        groove_r = min(vw, tx + tw - sx)
        if groove_r > groove_l:
            cr.set_source_rgba(0.24, 0.26, 0.30, 1.0)
            cr.rectangle(groove_l, bar_y, groove_r - groove_l, bar_h)
            cr.fill()

            # Dedicated lower annotation/effects groove
            cr.set_source_rgba(0.14, 0.16, 0.20, 1.0)
            cr.rectangle(groove_l, ann_y, groove_r - groove_l, ann_h)
            cr.fill()
            cr.set_source_rgba(0.26, 0.29, 0.35, 0.55)
            cr.set_line_width(1.0)
            cr.move_to(groove_l, ann_y)
            cr.line_to(groove_r, ann_y)
            cr.stroke()

        if self.duration <= 0.0:
            return

        # Timestamp ruler ticks, subtle vertical guide lines & labels (adaptive to zoom)
        step = choose_ruler_step(self.duration, tw)
        sub_step = choose_ruler_sub_step(step)
        cr.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(10.5)
        t_vis_start = pixel_to_time(max(tx, sx - 80.0), self.duration, tx, tw)
        t_vis_end = pixel_to_time(min(tx + tw, sx + vw + 80.0), self.duration, tx, tw)
        start_idx = max(0, int(math.floor(t_vis_start / step)))
        t = start_idx * step
        last_label_right = -100.0
        while t <= min(self.duration, t_vis_end) + 1e-6:
            x = time_to_pixel(t, self.duration, tx, tw) - sx
            if -2.0 <= x <= vw + 2.0:
                cr.set_source_rgba(0.32, 0.35, 0.42, 0.25)
                cr.set_line_width(1.0)
                cr.move_to(x, bar_y)
                cr.line_to(x, ruler_y - 2.0)
                cr.stroke()

                cr.set_source_rgba(0.62, 0.66, 0.72, 0.92)
                cr.set_line_width(1.2)
                cr.move_to(x, ruler_y)
                cr.line_to(x, ruler_y + 9.0)
                cr.stroke()

            if -60.0 <= x <= vw + 60.0:
                lbl = format_ruler_tick(t) if step >= 1.0 else format_timecode(t)
                ext = cr.text_extents(lbl)
                lx = max(4.0, min(vw - ext.width - 4.0, x - ext.width / 2.0))
                if lx >= last_label_right + 10.0:
                    cr.set_source_rgba(0.84, 0.87, 0.92, 0.96)
                    cr.move_to(lx, ruler_y + 21.0)
                    cr.show_text(lbl)
                    last_label_right = lx + ext.width

            sub_t = t + sub_step
            while sub_t < min(self.duration, t + step) - 1e-4:
                hx = time_to_pixel(sub_t, self.duration, tx, tw) - sx
                if -2.0 <= hx <= vw + 2.0:
                    cr.set_source_rgba(0.44, 0.48, 0.54, 0.72)
                    cr.set_line_width(1.0)
                    cr.move_to(hx, ruler_y)
                    cr.line_to(hx, ruler_y + 4.5)
                    cr.stroke()
                sub_t += sub_step
            t += step

        # Ensure end timestamp is visible when near right edge and spaced cleanly
        end_x = time_to_pixel(self.duration, self.duration, tx, tw) - sx
        if 0.0 <= end_x <= vw + 4.0:
            end_lbl = format_timecode(self.duration)
            ext_e = cr.text_extents(end_lbl)
            elx = min(vw - ext_e.width - 4.0, max(4.0, end_x - ext_e.width / 2.0))
            if elx >= last_label_right + 10.0:
                cr.set_source_rgba(0.84, 0.87, 0.92, 0.96)
                cr.move_to(elx, ruler_y + 21.0)
                cr.show_text(end_lbl)

        # Selected IN -> OUT span highlight on upper video track
        in_x = time_to_pixel(self.in_sec, self.duration, tx, tw) - sx
        out_x = time_to_pixel(self.out_sec, self.duration, tx, tw) - sx
        pos_x = time_to_pixel(self.position, self.duration, tx, tw) - sx

        sel_l = max(0.0, in_x)
        sel_r = min(vw, max(in_x + 2.0, out_x))
        if sel_r > sel_l:
            cr.set_source_rgba(0.20, 0.52, 0.89, 0.58)
            cr.rectangle(sel_l, bar_y - 1.5, sel_r - sel_l, bar_h + 3.0)
            cr.fill()

        # Played progress fill
        prog_l = max(0.0, tx - sx)
        prog_r = min(vw, pos_x)
        if prog_r > prog_l:
            cr.set_source_rgba(1.0, 0.65, 0.0, 0.90)
            cr.rectangle(prog_l, bar_y + 4.0, prog_r - prog_l, bar_h - 8.0)
            cr.fill()

        # Interactive annotation/effect pills + vector icons in the lower band
        for aid, rx, ry, rw, rh in span_rects:
            sp = span_by_id.get(aid)
            if sp is None:
                continue
            is_sel = aid == self._selected_ann_id
            is_hover = aid == self._hovered_ann_id
            r_col, g_col, b_col = annotation_kind_color_rgba(sp.kind, sp.color_hex)

            fill_alpha = 0.42 if is_sel else (0.34 if is_hover else 0.24)
            _tl_rounded_rect(cr, rx, ry, rw, rh, 4.0)
            cr.set_source_rgba(r_col, g_col, b_col, fill_alpha)
            cr.fill_preserve()

            if is_sel:
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.95)
                cr.set_line_width(1.6)
            elif is_hover:
                cr.set_source_rgba(r_col, g_col, b_col, 0.95)
                cr.set_line_width(1.4)
            else:
                cr.set_source_rgba(r_col, g_col, b_col, 0.72)
                cr.set_line_width(1.0)
            cr.stroke()

            if rw >= 20.0 and (is_sel or is_hover):
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.78)
                cr.set_line_width(1.6)
                grip_top = ry + 4.0
                grip_bot = ry + rh - 4.0
                if grip_bot > grip_top:
                    cr.move_to(rx + 3.5, grip_top)
                    cr.line_to(rx + 3.5, grip_bot)
                    cr.move_to(rx + rw - 3.5, grip_top)
                    cr.line_to(rx + rw - 3.5, grip_bot)
                    cr.stroke()

            icon_sz = max(9.0, min(14.0, rh - 6.0))
            icon_cx = (rx + rw / 2.0) if rw < 28.0 else (rx + 8.0 + icon_sz * 0.5)
            icon_cy = ry + rh * 0.5
            cr.set_source_rgba(0.97, 0.98, 1.0, 0.98)
            draw_annotation_kind_icon(cr, sp.kind, icon_cx, icon_cy, icon_sz)

            if rw >= 84.0 and sp.label:
                text_x = icon_cx + icon_sz * 0.5 + 6.0
                avail_w = (rx + rw - 8.0) - text_x
                if avail_w > 18.0:
                    cr.save()
                    cr.rectangle(text_x, ry, avail_w, rh)
                    cr.clip()
                    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
                    cr.set_font_size(10.0)
                    cr.set_source_rgba(0.95, 0.97, 1.0, 0.94)
                    ext_l = cr.text_extents(sp.label)
                    cr.move_to(text_x, ry + rh * 0.5 + ext_l.height * 0.36)
                    cr.show_text(sp.label)
                    cr.restore()

        # Green IN handle in dedicated upper lane + subtle vertical guide down to track
        if -64.0 <= in_x <= vw + 64.0:
            cr.set_source_rgba(0.18, 0.76, 0.49, 0.72)
            cr.set_line_width(1.8)
            cr.move_to(in_x, 27.0)
            cr.line_to(in_x, ann_y + ann_h)
            cr.stroke()
            cr.set_source_rgba(0.18, 0.76, 0.49, 1.0)
            cr.move_to(in_x - 6.0, 20.0)
            cr.line_to(in_x + 6.0, 20.0)
            cr.line_to(in_x, 28.0)
            cr.close_path()
            cr.fill()
            self._draw_pill(
                cr, in_x, 4.0, f"IN {format_timecode(self.in_sec)}",
                (0.12, 0.50, 0.31, 0.96), (1.0, 1.0, 1.0, 1.0), width
            )

        # Red OUT handle in dedicated upper lane + subtle vertical guide down to track
        if -64.0 <= out_x <= vw + 64.0:
            cr.set_source_rgba(0.92, 0.22, 0.22, 0.72)
            cr.set_line_width(1.8)
            cr.move_to(out_x, 27.0)
            cr.line_to(out_x, ann_y + ann_h)
            cr.stroke()
            cr.set_source_rgba(0.92, 0.22, 0.22, 1.0)
            cr.move_to(out_x - 6.0, 20.0)
            cr.line_to(out_x + 6.0, 20.0)
            cr.line_to(out_x, 28.0)
            cr.close_path()
            cr.fill()
            self._draw_pill(
                cr, out_x, 4.0, f"OUT {format_timecode(self.out_sec)}",
                (0.68, 0.14, 0.14, 0.96), (1.0, 1.0, 1.0, 1.0), width
            )

        # Crisp white/amber playhead needle + live timestamp pill in its own lane (never colliding with IN/OUT)
        if -64.0 <= pos_x <= vw + 64.0:
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.98)
            cr.set_line_width(2.4)
            cr.move_to(pos_x, bar_y - 6.0)
            cr.line_to(pos_x, ann_y + ann_h + 2.0)
            cr.stroke()
            cr.set_source_rgba(1.0, 0.82, 0.0, 1.0)
            cr.arc(pos_x, bar_y + bar_h / 2.0, 7.0, 0, 6.283185)
            cr.fill_preserve()
            cr.set_source_rgba(0.08, 0.08, 0.1, 1.0)
            cr.set_line_width(1.6)
            cr.stroke()
            self._draw_pill(
                cr, pos_x, layout.playhead_pill_y, format_timecode(self.position),
                (0.96, 0.72, 0.04, 0.96), (0.08, 0.08, 0.10, 1.0), width
            )


class VideoAnnotationOverlay(Gtk.DrawingArea):
    """Transparent Cairo vector annotation overlay rendered over the video stage."""

    def __init__(
        self,
        *,
        on_scene_changed: Callable[[], None],
        on_selection_changed: Callable[[Optional[int]], None],
        on_request_text: Callable[[Annotation], None],
        default_span_getter: Callable[[], tuple[float, float]],
        current_frame_pil_getter: Callable[[], Optional[Image.Image]],
    ) -> None:
        super().__init__()
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_focusable(True)
        self.set_can_target(False)
        self.set_draw_func(self._on_draw)

        self._on_scene_changed = on_scene_changed
        self._on_selection_changed = on_selection_changed
        self._on_request_text = on_request_text
        self._default_span_getter = default_span_getter
        self._current_frame_pil_getter = current_frame_pil_getter

        self.scene: Scene = Scene()
        self.undo_stack: UndoStack = UndoStack()
        self.style: ToolStyle = ToolStyle()
        self.selected_id: Optional[int] = None
        self.active: bool = False
        self._video_w: int = 1280
        self._video_h: int = 720
        self._current_time: float = 0.0

        self._dragging = False
        self._drag_start_video = (0.0, 0.0)
        self._drag_last_video = (0.0, 0.0)
        self._move_accum = (0.0, 0.0)
        self._preview_ann: Optional[Annotation] = None

        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.add_controller(drag)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key)

    def set_active(self, active: bool) -> None:
        self.active = bool(active)
        self.set_can_target(self.active)
        if not self.active:
            self._preview_ann = None
            self._dragging = False
        self.queue_draw()

    def set_time(self, t: float) -> None:
        self._current_time = max(0.0, float(t))
        if self.scene.annotations or self._preview_ann is not None:
            self.queue_draw()

    def load_scene(self, scene: Scene, video_w: int, video_h: int) -> None:
        self.scene = scene
        self.undo_stack.clear()
        self.selected_id = None
        self._preview_ann = None
        self._dragging = False
        self._video_w = max(1, int(video_w) if video_w > 0 else 1280)
        self._video_h = max(1, int(video_h) if video_h > 0 else 720)
        self._on_selection_changed(None)
        self.queue_draw()

    def update_video_dimensions(self, video_w: int, video_h: int) -> None:
        if video_w > 0 and video_h > 0:
            self._video_w = int(video_w)
            self._video_h = int(video_h)
            self.queue_draw()

    def selected_annotation(self) -> Optional[Annotation]:
        if self.selected_id is None:
            return None
        try:
            return self.scene.get(self.selected_id)
        except KeyError:
            return None

    def set_selected_time_range(
        self,
        start_sec: float,
        end_sec: float,
        *,
        max_duration: Optional[float] = None,
    ) -> None:
        ann = self.selected_annotation()
        if ann is None:
            return
        old = ann.clone()
        new = ann.clone()
        s = max(0.0, float(start_sec))
        e = max(s, float(end_sec))
        if max_duration is not None and max_duration > 0.0:
            s = min(s, float(max_duration))
            e = max(s, min(float(max_duration), e))
            if float(max_duration) >= 0.1 and (e - s) < 0.1:
                if s + 0.1 <= float(max_duration):
                    e = s + 0.1
                else:
                    s = max(0.0, float(max_duration) - 0.1)
                    e = float(max_duration)
        new.start_sec = round(s, 2)
        new.end_sec = round(max(new.start_sec, e), 2)
        self.undo_stack.push(RestyleAnnotationCommand(ann.id, old, new), self.scene)
        self._on_scene_changed()
        self.queue_draw()

    def preview_annotation_time_range(self, ann_id: int, start_sec: float, end_sec: float) -> None:
        try:
            ann = self.scene.get(ann_id)
        except KeyError:
            return
        ann.start_sec = max(0.0, float(start_sec))
        ann.end_sec = max(ann.start_sec, float(end_sec))
        self.queue_draw()

    def commit_annotation_time_range(
        self,
        ann_id: int,
        old_start: float,
        old_end: float,
        new_start: float,
        new_end: float,
    ) -> None:
        try:
            ann = self.scene.get(ann_id)
        except KeyError:
            return
        old = ann.clone()
        old.start_sec = max(0.0, float(old_start))
        old.end_sec = max(old.start_sec, float(old_end))
        new = ann.clone()
        new.start_sec = max(0.0, float(new_start))
        new.end_sec = max(new.start_sec, float(new_end))
        self.undo_stack.push(RestyleAnnotationCommand(ann.id, old, new), self.scene)
        self._on_scene_changed()
        self.queue_draw()

    def delete_selected(self) -> None:
        if self.selected_id is None:
            return
        try:
            self.undo_stack.push(DeleteAnnotationCommand(self.selected_id), self.scene)
            self.selected_id = None
            self._on_selection_changed(None)
            self._on_scene_changed()
            self.queue_draw()
        except KeyError:
            self.selected_id = None

    def _scale_factors(self) -> tuple[float, float]:
        _, _, draw_w, draw_h = compute_fitted_video_rect(
            self.get_width(), self.get_height(), self._video_w, self._video_h
        )
        return (self._video_w / max(1e-6, draw_w), self._video_h / max(1e-6, draw_h))

    def _to_video(self, wx: float, wy: float) -> tuple[float, float]:
        return widget_to_video_coords(
            wx, wy, self.get_width(), self.get_height(), self._video_w, self._video_h
        )

    def _make_annotation(self, kind: str, vx: float, vy: float) -> Annotation:
        st = self.style
        stroke = Stroke(color=st.stroke_color, width=st.stroke_width, dash=st.dash)
        fill = st.fill_color
        variant = st.variant
        text = ""
        if kind == "highlight":
            fill = "#FFF00099"
        elif kind == "blur":
            variant = st.variant if st.variant in ("pixelate", "smooth", "solid") else "pixelate"
            fill = "#111111FF" if variant == "solid" else None
        elif kind == "shape":
            variant = st.variant if st.variant in ("rectangle", "rounded", "ellipse") else "rectangle"
            fill = None
        elif kind == "callout":
            variant = st.variant if st.variant in ("rounded_speech", "oval_speech") else "rounded_speech"
            text = "Anotação"
        elif kind == "text":
            text = "Texto"
            fill = None
        elif kind == "step":
            variant = st.variant if st.variant in ("circle", "square") else "circle"
            text = self.scene.allocate_step_label(st.step_sequence)
        elif kind == "arrow":
            variant = st.variant if st.variant in ("barbed", "equilateral", "line") else "barbed"

        start_s, end_s = self._default_span_getter()
        return Annotation(
            id=self.scene.allocate_id(),
            kind=kind,
            x=vx,
            y=vy,
            x2=vx,
            y2=vy,
            points=[[vx, vy]] if kind == "pen" else [],
            stroke=stroke,
            fill=fill,
            shadow=st.shadow,
            variant=variant,
            text=text,
            font_family=st.font_family,
            font_size=st.font_size,
            text_color=st.text_color if kind != "text" else st.stroke_color,
            block_px=st.block_px,
            asset_id=st.stamp_id,
            start_sec=start_s,
            end_sec=end_s,
        )

    def _on_drag_begin(self, _gesture, x: float, y: float) -> None:
        if not self.active:
            return
        self.grab_focus()
        vx, vy = self._to_video(x, y)
        self._dragging = True
        self._drag_start_video = (vx, vy)
        self._drag_last_video = (vx, vy)
        self._move_accum = (0.0, 0.0)

        tool = self.style.tool
        if tool == "select" or tool == "crop":
            sx_fac, _ = self._scale_factors()
            hit = self.scene.hit_test_at(vx, vy, self._current_time, tolerance=12.0 * sx_fac)
            self.selected_id = hit
            self._on_selection_changed(hit)
            self.queue_draw()
        elif tool in ("step", "stamp"):
            ann = self._make_annotation(tool, vx, vy)
            self.undo_stack.push(AddAnnotationCommand(ann), self.scene)
            self.selected_id = ann.id
            self._dragging = False
            self._on_selection_changed(ann.id)
            self._on_scene_changed()
            self.queue_draw()
        else:
            self._preview_ann = self._make_annotation(tool, vx, vy)
            self.queue_draw()

    def _on_drag_update(self, _gesture, ox: float, oy: float) -> None:
        if not self.active or not self._dragging:
            return
        sx_fac, sy_fac = self._scale_factors()
        vx = self._drag_start_video[0] + ox * sx_fac
        vy = self._drag_start_video[1] + oy * sy_fac
        dx = vx - self._drag_last_video[0]
        dy = vy - self._drag_last_video[1]
        self._drag_last_video = (vx, vy)

        tool = self.style.tool
        if tool == "select" and self.selected_id is not None:
            try:
                self.scene.get(self.selected_id).translate(dx, dy)
                self._move_accum = (self._move_accum[0] + dx, self._move_accum[1] + dy)
                self.queue_draw()
            except KeyError:
                pass
        elif self._preview_ann is not None:
            if self._preview_ann.kind == "pen":
                self._preview_ann.points.append([vx, vy])
            else:
                self._preview_ann.x2 = vx
                self._preview_ann.y2 = vy
                if self._preview_ann.kind == "callout":
                    self._preview_ann.tail_x = min(self._preview_ann.x, vx) + 18.0
                    self._preview_ann.tail_y = max(self._preview_ann.y, vy) + 28.0
            self.queue_draw()

    def _on_drag_end(self, _gesture, _ox: float, _oy: float) -> None:
        if not self.active or not self._dragging:
            return
        self._dragging = False
        tool = self.style.tool

        if tool == "select" and self.selected_id is not None:
            mdx, mdy = self._move_accum
            if abs(mdx) > 0.5 or abs(mdy) > 0.5:
                try:
                    self.scene.get(self.selected_id).translate(-mdx, -mdy)
                    self.undo_stack.push(MoveAnnotationCommand(self.selected_id, mdx, mdy), self.scene)
                    self._on_scene_changed()
                except KeyError:
                    pass
        elif self._preview_ann is not None:
            ann = self._preview_ann
            self._preview_ann = None
            drag_dist = ((ann.x2 - ann.x) ** 2 + (ann.y2 - ann.y) ** 2) ** 0.5
            if ann.kind in ("arrow", "line", "shape", "highlight", "blur", "magnify") and drag_dist < 4.0:
                self.queue_draw()
                return
            if ann.kind == "pen" and len(ann.points) < 2:
                self.queue_draw()
                return
            if ann.kind == "text":
                if abs(ann.x2 - ann.x) < 40:
                    ann.x2 = ann.x + 180
                if abs(ann.y2 - ann.y) < 24:
                    ann.y2 = ann.y + 42
            elif ann.kind == "callout":
                if abs(ann.x2 - ann.x) < 60:
                    ann.x2 = ann.x + 170
                if abs(ann.y2 - ann.y) < 40:
                    ann.y2 = ann.y + 72
                ann.tail_x = min(ann.x, ann.x2) + 24.0
                ann.tail_y = max(ann.y, ann.y2) + 28.0
            self.undo_stack.push(AddAnnotationCommand(ann), self.scene)
            self.selected_id = ann.id
            self._on_selection_changed(ann.id)
            self._on_scene_changed()
            if ann.kind in ("text", "callout"):
                self._on_request_text(self.scene.get(ann.id))
        self.queue_draw()

    def _on_key_pressed(self, _ctrl, keyval: int, _kc: int, state) -> bool:
        if not self.active:
            return False
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and keyval in (Gdk.KEY_z, Gdk.KEY_Z):
            if self.undo_stack.undo(self.scene):
                self._on_scene_changed()
                self.queue_draw()
            return True
        if ctrl and keyval in (Gdk.KEY_y, Gdk.KEY_Y):
            if self.undo_stack.redo(self.scene):
                self._on_scene_changed()
                self.queue_draw()
            return True
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self.selected_id is not None:
            self.delete_selected()
            return True
        return False

    def _on_draw(self, _area, cr: cairo.Context, width: int, height: int) -> None:
        visible = self.scene.visible_annotations_at(self._current_time)
        if not visible and self._preview_ann is None:
            return
        ox, oy, draw_w, draw_h = compute_fitted_video_rect(width, height, self._video_w, self._video_h)
        base_pil = self._current_frame_pil_getter()
        surf = render_annotations_overlay_to_surface(
            self._video_w,
            self._video_h,
            visible,
            base_pil=base_pil,
            selected_id=(self.selected_id if self.active else None),
            preview_annotation=self._preview_ann,
        )
        cr.save()
        cr.translate(ox, oy)
        cr.scale(draw_w / max(1, self._video_w), draw_h / max(1, self._video_h))
        cr.set_source_surface(surf, 0, 0)
        cr.paint()
        cr.restore()


class VideoEditorWidget(Gtk.Box):
    """Complete embedded video player + timestamped timeline + annotations + MP4 compression export."""

    def __init__(
        self,
        on_toast: Callable[[str], None],
        on_frame_grabbed: Callable[[CaptureFrame, str], None],
        on_new_video_created: Callable[[Path, str], None],
        on_duplicate_video: Optional[Callable[[], None]] = None,
        on_copy_video: Optional[Callable[[], None]] = None,
        get_default_export_dir: Optional[Callable[[], Path]] = None,
        on_export_started: Optional[Callable[[str, Path, str, str, int], int]] = None,
        on_export_finished: Optional[Callable[[int, Path, int], None]] = None,
        on_export_failed: Optional[Callable[[int, str], None]] = None,
        on_annotate_mode_changed: Optional[Callable[[bool], None]] = None,
        on_video_scene_changed: Optional[Callable[[Scene], None]] = None,
        on_video_selection_changed: Optional[Callable[[Optional[int]], None]] = None,
        on_request_video_text: Optional[Callable[[Annotation], None]] = None,
        get_next_copy_title: Optional[Callable[[str], str]] = None,
        initial_timeline_height: int = TIMELINE_DEFAULT_HEIGHT,
        on_timeline_height_changed: Optional[Callable[[int], None]] = None,
        on_before_export_annotations: Optional[Callable[[], None]] = None,
        on_duration_changed: Optional[Callable[[float], None]] = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_margin_top(6)
        self.set_margin_bottom(6)
        self.set_margin_start(10)
        self.set_margin_end(10)

        self._on_toast = on_toast
        self._on_frame_grabbed = on_frame_grabbed
        self._on_new_video_created = on_new_video_created
        self._on_duplicate_video = on_duplicate_video
        self._on_copy_video = on_copy_video
        self._get_default_export_dir = get_default_export_dir
        self._on_export_started = on_export_started
        self._on_export_finished = on_export_finished
        self._on_export_failed = on_export_failed
        self._on_annotate_mode_changed = on_annotate_mode_changed
        self._on_video_scene_changed = on_video_scene_changed
        self._on_video_selection_changed = on_video_selection_changed
        self._on_request_video_text = on_request_video_text
        self._get_next_copy_title = get_next_copy_title
        self._on_timeline_height_changed = on_timeline_height_changed
        self._on_before_export_annotations = on_before_export_annotations
        self._on_duration_changed = on_duration_changed

        self._target_timeline_height: int = max(
            TIMELINE_MIN_HEIGHT, min(TIMELINE_MAX_HEIGHT, int(initial_timeline_height))
        )
        self._tl_paned_initialized: bool = False

        self._video_path: Optional[Path] = None
        self._video_info: Optional[VideoInfo] = None
        self._video_title: str = "Video"
        self._duration: float = 0.0
        self._playing: bool = False
        self._muted: bool = False
        self._playbin = None
        self._appsink = None
        self._poll_id: int = 0
        self._active_chooser = None
        self._last_scrub_ts: float = 0.0
        self._syncing_annotate_btn: bool = False
        self._syncing_tl_adj: bool = False

        self._frame_lock = threading.Lock()
        self._pending_frame: Optional[tuple[int, int, bytes]] = None
        self._last_frame: Optional[tuple[int, int, bytes]] = None
        self._frame_scheduled: bool = False
        self._load_gen: int = 0
        self._appsink_sigs: list[int] = []

        # Resizable vertical split between video stage (top) and timeline + controls dock (bottom)
        self._tl_paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        self._tl_paned.set_wide_handle(True)
        self._tl_paned.set_resize_start_child(True)
        self._tl_paned.set_shrink_start_child(False)
        self._tl_paned.set_resize_end_child(False)
        self._tl_paned.set_shrink_end_child(False)
        self._tl_paned.set_hexpand(True)
        self._tl_paned.set_vexpand(True)

        # Top video preview stage with minimum size and vector annotation overlay
        stage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        stage.set_hexpand(True)
        stage.set_vexpand(True)
        stage.set_size_request(480, 200)
        stage.add_css_class("video-stage")
        self._stage = stage

        overlay = Gtk.Overlay()
        overlay.set_hexpand(True)
        overlay.set_vexpand(True)

        self._picture = Gtk.Picture()
        self._picture.set_hexpand(True)
        self._picture.set_vexpand(True)
        self._picture.set_size_request(480, 200)
        self._picture.set_can_shrink(True)
        if hasattr(self._picture, "set_keep_aspect_ratio"):
            self._picture.set_keep_aspect_ratio(True)
        overlay.set_child(self._picture)

        self.annotation_overlay = VideoAnnotationOverlay(
            on_scene_changed=self._handle_overlay_scene_changed,
            on_selection_changed=self._handle_overlay_selection_changed,
            on_request_text=self._handle_overlay_request_text,
            default_span_getter=self._current_annotation_default_span,
            current_frame_pil_getter=self._current_frame_pil,
        )
        overlay.add_overlay(self.annotation_overlay)
        stage.append(overlay)

        rclick = Gtk.GestureClick()
        rclick.set_button(3)
        rclick.connect("pressed", self._on_stage_right_click)
        stage.add_controller(rclick)

        self._tl_paned.set_start_child(stage)

        # Interactive virtualized timeline with timestamp ruler + horizontal scrollbar when zoomed
        self._timeline = VideoTimelineBar(
            on_seek=self._seek_to,
            on_range_changed=self._on_range_changed,
            on_annotation_selected=self._on_timeline_annotation_selected,
            on_annotation_time_preview=self._on_timeline_annotation_time_preview,
            on_annotation_time_committed=self._on_timeline_annotation_time_committed,
        )
        tl_scroll_ctrl = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.VERTICAL | Gtk.EventControllerScrollFlags.HORIZONTAL
        )
        tl_scroll_ctrl.connect("scroll", self._on_timeline_scroll)
        self._timeline.add_controller(tl_scroll_ctrl)
        self._timeline.connect("resize", self._on_timeline_resized)

        self._timeline_hadj = Gtk.Adjustment(
            value=0.0,
            lower=0.0,
            upper=1.0,
            step_increment=24.0,
            page_increment=120.0,
            page_size=1.0,
        )
        self._timeline_hadj.connect("value-changed", self._on_timeline_hadj_changed)
        self._timeline_scrollbar = Gtk.Scrollbar(
            orientation=Gtk.Orientation.HORIZONTAL,
            adjustment=self._timeline_hadj,
        )
        self._timeline_scrollbar.set_visible(False)

        timeline_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        timeline_box.set_hexpand(True)
        timeline_box.set_vexpand(True)
        timeline_box.append(self._timeline)
        timeline_box.append(self._timeline_scrollbar)

        bottom_dock = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        bottom_dock.set_margin_top(6)
        bottom_dock.set_hexpand(True)
        bottom_dock.set_vexpand(False)
        self._bottom_dock = bottom_dock
        bottom_dock.append(timeline_box)

        # Timecode + transport controls row
        transport = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        self._play_btn = create_action_button(
            tr("vid_play"),
            css_classes=("suggested-action",),
            on_clicked=lambda _b: self.toggle_play(),
        )
        btn_back = create_action_button(
            "◀",
            tooltip=tr("vid_back_tooltip"),
            on_clicked=lambda _b: self._step_by(-0.2),
        )
        btn_fwd = create_action_button(
            "▶",
            tooltip=tr("vid_fwd_tooltip"),
            on_clicked=lambda _b: self._step_by(0.2),
        )
        self._mute_btn = create_action_button(
            "🔊",
            tooltip=tr("vid_mute_tooltip"),
            on_clicked=lambda _b: self._toggle_mute(),
        )
        btn_set_in = create_action_button(
            tr("vid_mark_in"),
            tooltip=tr("vid_mark_in_tooltip"),
            on_clicked=lambda _b: self._timeline.set_in_point(self._timeline.position),
        )
        btn_set_out = create_action_button(
            tr("vid_mark_out"),
            tooltip=tr("vid_mark_out_tooltip"),
            on_clicked=lambda _b: self._timeline.set_out_point(self._timeline.position),
        )

        self._time_lbl = Gtk.Label(
            label=f"00:00.0 / 00:00.0  •  {tr('vid_span_label')} 00:00.0 → 00:00.0",
            xalign=1,
            hexpand=True,
        )
        self._time_lbl.add_css_class("caption")

        self._btn_tl_zoom_out = create_action_button(
            "−",
            tooltip=tr("vid_tl_zoom_out_tooltip"),
            css_classes=("flat",),
            on_clicked=lambda _b: self._step_timeline_zoom(1.0 / 1.5),
        )
        self._btn_tl_zoom_reset = create_action_button(
            "1.0×",
            tooltip=tr("vid_tl_zoom_reset_tooltip"),
            css_classes=("flat",),
            on_clicked=lambda _b: self._set_timeline_zoom(1.0),
        )
        self._btn_tl_zoom_in = create_action_button(
            "+",
            tooltip=tr("vid_tl_zoom_in_tooltip"),
            css_classes=("flat",),
            on_clicked=lambda _b: self._step_timeline_zoom(1.5),
        )
        tl_zoom_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        for zb in (self._btn_tl_zoom_out, self._btn_tl_zoom_reset, self._btn_tl_zoom_in):
            tl_zoom_box.append(zb)

        for w in (
            self._play_btn,
            btn_back,
            btn_fwd,
            self._mute_btn,
            btn_set_in,
            btn_set_out,
            self._time_lbl,
            tl_zoom_box,
        ):
            transport.append(w)
        bottom_dock.append(transport)

        # Editing & export action bar
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.CENTER)

        self._btn_annotate = create_toggle_button(
            tr("vid_annotate"),
            tooltip=tr("vid_annotate_tooltip"),
            css_classes=("tool-btn",),
            on_toggled=self._on_annotate_toggled,
        )
        self._btn_apply_annotations = create_action_button(
            tr("vid_apply_annotations"),
            tooltip=tr("vid_apply_annotations_tooltip"),
            css_classes=("suggested-action",),
            on_clicked=lambda _b: self._run_apply_annotations(),
        )
        self._btn_apply_annotations.set_visible(False)

        self._btn_cut = create_action_button(
            tr("vid_cut"),
            tooltip=tr("vid_cut_tooltip"),
            on_clicked=lambda _b: self._run_cut_segment(),
        )
        self._btn_trim = create_action_button(
            tr("vid_trim"),
            tooltip=tr("vid_trim_tooltip"),
            on_clicked=lambda _b: self._run_trim_segment(),
        )
        self._btn_dup = create_action_button(
            tr("vid_dup"),
            tooltip=tr("vid_dup_tooltip"),
            on_clicked=lambda _b: self._duplicate_current_video(),
        )
        self._btn_grab = create_action_button(
            tr("vid_grab"),
            on_clicked=lambda _b: self._grab_current_frame(),
        )
        self._btn_gif = create_action_button(
            tr("vid_gif"),
            on_clicked=lambda _b: self._export_gif_dialog(),
        )
        self._btn_save_mp4 = create_action_button(
            tr("vid_save_mp4"),
            css_classes=("suggested-action",),
            on_clicked=lambda _b: self._open_save_compress_dialog(),
        )

        for b in (
            self._btn_annotate,
            self._btn_apply_annotations,
            self._btn_cut,
            self._btn_trim,
            self._btn_dup,
            self._btn_grab,
            self._btn_gif,
            self._btn_save_mp4,
        ):
            actions.append(b)
        bottom_dock.append(actions)

        self._tl_paned.set_end_child(bottom_dock)
        self.append(self._tl_paned)
        self._set_timeline_paned_tooltip()
        GLib.idle_add(self._apply_initial_timeline_paned_position)

    def _set_timeline_paned_tooltip(self) -> None:
        ch = self._tl_paned.get_first_child()
        while ch is not None:
            if ch is not self._stage and ch is not self._bottom_dock:
                ch.set_tooltip_text(tr("vid_tl_resize_hint"))
                break
            ch = ch.get_next_sibling()

    def _apply_initial_timeline_paned_position(self) -> bool:
        total_h = self._tl_paned.get_height()
        if total_h <= 260:
            return False
        dock_h = self._bottom_dock.get_height()
        tl_h = self._timeline.get_height()
        controls_h = max(72, dock_h - tl_h) if (dock_h > tl_h > 0) else 84
        desired_dock = self._target_timeline_height + controls_h
        pos = max(200, total_h - desired_dock)
        self._tl_paned.set_position(pos)
        self._tl_paned_initialized = True
        return False

    def _current_annotation_default_span(self) -> tuple[float, float]:
        return compute_default_annotation_span(
            self._timeline.position,
            self._timeline.in_sec,
            self._timeline.out_sec,
            self._duration,
        )

    def _annotation_short_label(self, ann: Annotation) -> str:
        if ann.kind in ("text", "callout") and ann.text.strip():
            first_line = ann.text.strip().splitlines()[0].strip()
            return (first_line[:22] + "…") if len(first_line) > 22 else first_line
        raw = tr(f"tool_{ann.kind}")
        if " " in raw:
            prefix, rest = raw.split(" ", 1)
            if not prefix.isalnum():
                return rest
        return raw

    def _current_frame_pil(self) -> Optional[Image.Image]:
        with self._frame_lock:
            snap = self._last_frame
        if snap is None:
            return None
        w, h, raw = snap
        expected = w * h * 4
        if len(raw) < expected or w <= 0 or h <= 0:
            return None
        return Image.frombuffer("RGBA", (w, h), raw[:expected], "raw", "RGBA", 0, 1).copy()

    def _sync_annotation_ui(self) -> None:
        has_anns = bool(self.annotation_overlay.scene.annotations)
        self._btn_apply_annotations.set_visible(has_anns)
        self._timeline.set_annotation_spans(
            [
                TimelineAnnotationSpan(
                    ann_id=a.id,
                    kind=a.kind,
                    start_sec=float(a.start_sec if a.start_sec is not None else 0.0),
                    end_sec=float(a.end_sec if a.end_sec is not None else self._duration),
                    color_hex=a.stroke.color,
                    label=self._annotation_short_label(a),
                    variant=a.variant,
                )
                for a in self.annotation_overlay.scene.annotations
            ],
            selected_id=self.annotation_overlay.selected_id,
        )

    def _on_timeline_annotation_selected(self, ann_id: int) -> None:
        self.annotation_overlay.selected_id = ann_id
        self.annotation_overlay.queue_draw()
        self._sync_annotation_ui()
        if self._on_video_selection_changed is not None:
            self._on_video_selection_changed(ann_id)

    def _on_timeline_annotation_time_preview(self, ann_id: int, start_sec: float, end_sec: float) -> None:
        self.annotation_overlay.preview_annotation_time_range(ann_id, start_sec, end_sec)
        if self._on_video_selection_changed is not None:
            self._on_video_selection_changed(ann_id)

    def _on_timeline_annotation_time_committed(
        self,
        ann_id: int,
        old_start: float,
        old_end: float,
        new_start: float,
        new_end: float,
    ) -> None:
        self.annotation_overlay.commit_annotation_time_range(
            ann_id, old_start, old_end, new_start, new_end
        )
        if self._on_video_selection_changed is not None:
            self._on_video_selection_changed(ann_id)

    def _on_annotate_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._syncing_annotate_btn:
            return
        active = btn.get_active()
        if active:
            btn.add_css_class("video-annotate-active")
        else:
            btn.remove_css_class("video-annotate-active")
        self.annotation_overlay.set_active(active)
        if self._on_annotate_mode_changed is not None:
            self._on_annotate_mode_changed(active)

    def _handle_overlay_scene_changed(self) -> None:
        self._sync_annotation_ui()
        if self._on_video_scene_changed is not None:
            self._on_video_scene_changed(self.annotation_overlay.scene)

    def _handle_overlay_selection_changed(self, ann_id: Optional[int]) -> None:
        self._sync_annotation_ui()
        if self._on_video_selection_changed is not None:
            self._on_video_selection_changed(ann_id)

    def _handle_overlay_request_text(self, ann: Annotation) -> None:
        if self._on_request_video_text is not None:
            self._on_request_video_text(ann)

    def _next_copy_title(self, base_title: str) -> str:
        if self._get_next_copy_title is not None:
            return self._get_next_copy_title(base_title)
        return next_copy_name(base_title)

    def load_video(self, video_path: Path, title: str, *, scene: Optional[Scene] = None) -> None:
        self.unload()
        self._load_gen += 1
        self._video_path = video_path
        self._video_title = title
        if not video_path.exists() or video_path.stat().st_size == 0:
            self._on_toast(tr("vid_missing_file"))
            return

        info = probe_video_info(video_path)
        self._video_info = info
        self._duration = info.duration_sec
        if self._on_duration_changed is not None:
            self._on_duration_changed(self._duration)
        self._timeline.configure(self._duration)
        self._set_timeline_zoom(1.0)
        self.annotation_overlay.load_scene(scene or Scene(), info.width, info.height)
        self.annotation_overlay.set_time(0.0)
        self._sync_annotation_ui()
        self._update_time_label()
        if not self._tl_paned_initialized:
            GLib.idle_add(self._apply_initial_timeline_paned_position)

        Gst.init(None)
        disable_unstable_vaapi_plugins()
        playbin = Gst.ElementFactory.make("playbin", "snaplin-player")
        if playbin is None:
            self._on_toast(tr("vid_no_playbin"))
            return

        n_threads = max(1, min(4, os.cpu_count() or 1))
        vsink_bin = Gst.parse_bin_from_description(
            build_video_sink_pipeline_description(n_threads),
            True,
        )
        appsink = vsink_bin.get_by_name("vsink")
        self._appsink_sigs = [
            appsink.connect("new-sample", self._on_new_sample),
            appsink.connect("new-preroll", self._on_new_preroll),
        ]
        self._appsink = appsink
        playbin.set_property("video-sink", vsink_bin)

        asink = _create_low_latency_audio_sink(info.has_audio)
        if asink is not None:
            playbin.set_property("audio-sink", asink)

        playbin.set_property("uri", video_path.resolve().as_uri())
        self._playbin = playbin
        self._playing = False
        self._play_btn.set_label(tr("vid_play"))

        playbin.set_state(Gst.State.PAUSED)
        self._poll_id = GLib.timeout_add(40, self._poll_position)

    def unload(self) -> None:
        self._load_gen += 1
        if self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        if self._appsink is not None:
            for sig_id in self._appsink_sigs:
                try:
                    self._appsink.disconnect(sig_id)
                except Exception:
                    pass
            self._appsink_sigs.clear()
            try:
                self._appsink.set_property("emit-signals", False)
            except Exception:
                pass
            self._appsink = None
        if self._playbin is not None:
            self._playbin.set_state(Gst.State.NULL)
            self._playbin.get_state(Gst.SECOND)
            self._playbin = None
        self._playing = False
        self._video_path = None
        self._video_info = None
        self._syncing_annotate_btn = True
        try:
            self._btn_annotate.set_active(False)
            self._btn_annotate.remove_css_class("video-annotate-active")
        finally:
            self._syncing_annotate_btn = False
        self.annotation_overlay.set_active(False)
        self.annotation_overlay.load_scene(Scene(), 1280, 720)
        self._sync_annotation_ui()
        with self._frame_lock:
            self._pending_frame = None
            self._last_frame = None
            self._frame_scheduled = False
        self._picture.set_paintable(None)

    def _consume_sample(self, sample) -> None:
        if sample is None:
            return
        gen = self._load_gen
        caps = sample.get_caps().get_structure(0)
        w = caps.get_value("width")
        h = caps.get_value("height")
        buf = sample.get_buffer()

        stride = 0
        offset = 0
        try:
            gi.require_version("GstVideo", "1.0")
            from gi.repository import GstVideo

            meta = GstVideo.buffer_get_video_meta(buf)
            if meta is not None:
                stride = int(meta.stride[0])
                offset = int(meta.offset[0])
        except Exception:
            pass

        ok, map_info = buf.map(Gst.MapFlags.READ)
        if ok:
            try:
                raw = unpack_rgba_buffer(bytes(map_info.data), w, h, stride=stride, offset=offset)
            finally:
                buf.unmap(map_info)
            if raw is None:
                return
            schedule = False
            with self._frame_lock:
                if gen != self._load_gen:
                    return
                self._pending_frame = (w, h, raw)
                self._last_frame = (w, h, raw)
                if not self._frame_scheduled:
                    self._frame_scheduled = True
                    schedule = True
            if schedule:
                GLib.idle_add(self._present_latest_frame, gen)

    def _on_new_sample(self, sink):
        self._consume_sample(sink.emit("pull-sample"))
        return Gst.FlowReturn.OK

    def _on_new_preroll(self, sink):
        # Critical for PAUSED preview: GStreamer emits new-preroll (not new-sample) on initial pause & paused seeks.
        self._consume_sample(sink.emit("pull-preroll"))
        return Gst.FlowReturn.OK

    def _present_latest_frame(self, gen: int) -> bool:
        with self._frame_lock:
            item = self._pending_frame
            self._pending_frame = None
            self._frame_scheduled = False
        if gen != self._load_gen:
            return False
        if item is not None:
            w, h, raw = item
            expected = w * h * 4
            if len(raw) >= expected:
                payload = raw if len(raw) == expected else raw[:expected]
                tex = Gdk.MemoryTexture.new(
                    w, h, Gdk.MemoryFormat.R8G8B8A8, GLib.Bytes.new(payload), w * 4
                )
                self._picture.set_paintable(tex)
                self.annotation_overlay.update_video_dimensions(w, h)
        return False

    def _poll_position(self) -> bool:
        if self._playbin is None:
            return False
        bus = self._playbin.get_bus()
        while True:
            msg = bus.pop_filtered(Gst.MessageType.EOS | Gst.MessageType.ERROR)
            if msg is None:
                break
            if msg.type == Gst.MessageType.EOS:
                self._playing = False
                self._play_btn.set_label(tr("vid_play"))
                self._playbin.set_state(Gst.State.PAUSED)
                self._seek_to(0.0, accurate=False)
            elif msg.type == Gst.MessageType.ERROR:
                err, _dbg = msg.parse_error()
                self._on_toast(tr("vid_player_error", error=err.message))
                self._playing = False
                self._play_btn.set_label(tr("vid_play"))

        ok_d, dur_ns = self._playbin.query_duration(Gst.Format.TIME)
        if ok_d and dur_ns > 0 and self._duration <= 0.0:
            self._duration = dur_ns / Gst.SECOND
            if self._on_duration_changed is not None:
                self._on_duration_changed(self._duration)
            self._timeline.configure(self._duration)
            self._sync_annotation_ui()

        ok_p, pos_ns = self._playbin.query_position(Gst.Format.TIME)
        if ok_p and pos_ns >= 0:
            pos_sec = pos_ns / Gst.SECOND
            self._timeline.set_position(pos_sec)
            self.annotation_overlay.set_time(pos_sec)
            self._update_time_label()
            if self._playing and self._timeline.zoom > 1.0:
                self._ensure_playhead_visible(pos_sec)
        return True

    def _timeline_viewport_width(self) -> float:
        tw = float(self._timeline.get_width())
        if tw > 1.0:
            return tw
        sw = float(self.get_width())
        return max(0.0, sw - 20.0) if sw > 20.0 else 0.0

    def _sync_timeline_adjustment(self) -> None:
        vw = self._timeline_viewport_width()
        zoomed = self._timeline.zoom > 1.0 + 1e-6
        self._timeline_scrollbar.set_visible(zoomed)
        if vw <= 1.0:
            return
        cw = float(self._timeline.virtual_content_width(vw))
        max_scroll = max(0.0, cw - vw)
        sx = 0.0 if not zoomed else max(0.0, min(max_scroll, self._timeline.scroll_x))
        self._timeline.scroll_x = sx
        self._syncing_tl_adj = True
        try:
            self._timeline_hadj.configure(
                sx,
                0.0,
                max(vw, cw),
                max(16.0, vw * 0.05),
                max(64.0, vw * 0.25),
                vw,
            )
        finally:
            self._syncing_tl_adj = False

    def _on_timeline_resized(self, _area, _width: int, height: int) -> None:
        self._sync_timeline_adjustment()
        if self._tl_paned_initialized and height >= TIMELINE_MIN_HEIGHT:
            clamped = max(TIMELINE_MIN_HEIGHT, min(TIMELINE_MAX_HEIGHT, int(height)))
            if clamped != self._target_timeline_height:
                self._target_timeline_height = clamped
                if self._on_timeline_height_changed is not None:
                    self._on_timeline_height_changed(clamped)

    def _on_timeline_hadj_changed(self, hadj: Gtk.Adjustment) -> None:
        if self._syncing_tl_adj:
            return
        self._timeline.set_scroll_x(float(hadj.get_value()), self._timeline_viewport_width())

    def _step_timeline_zoom(self, factor: float) -> None:
        self._set_timeline_zoom(self._timeline.zoom * factor)

    def _set_timeline_zoom(self, zoom: float) -> None:
        viewport_w = self._timeline_viewport_width()
        old_zoom = self._timeline.zoom
        old_scroll_x = self._timeline.scroll_x

        self._timeline.set_zoom(zoom, viewport_w)
        self._btn_tl_zoom_reset.set_label(f"{self._timeline.zoom:.1f}×")

        target_scroll = compute_zoom_scroll_x(
            pos_sec=self._timeline.position,
            duration=self._duration,
            old_zoom=old_zoom,
            new_zoom=self._timeline.zoom,
            old_scroll_x=old_scroll_x,
            viewport_w=viewport_w,
            pad_x=VideoTimelineBar.PAD_X,
        )
        self._timeline.set_scroll_x(target_scroll, viewport_w)
        self._sync_timeline_adjustment()

    def _on_timeline_scroll(self, ctrl: Gtk.EventControllerScroll, dx: float, dy: float) -> bool:
        state = ctrl.get_current_event_state()
        if state & Gdk.ModifierType.CONTROL_MASK:
            delta = dy if abs(dy) >= abs(dx) else dx
            if delta == 0.0:
                return False
            factor = max(0.5, min(2.0, 1.25 ** (-delta)))
            self._set_timeline_zoom(self._timeline.zoom * factor)
            return True
        if self._timeline.zoom > 1.0 + 1e-6:
            pan_delta = dx if abs(dx) > 1e-6 else dy
            if pan_delta != 0.0:
                vw = self._timeline_viewport_width()
                step_px = max(36.0, vw * 0.12)
                self._timeline.set_scroll_x(self._timeline.scroll_x + pan_delta * step_px, vw)
                self._sync_timeline_adjustment()
                return True
        return False

    def _ensure_playhead_visible(self, pos_sec: float) -> None:
        if self._duration <= 0.0 or self._timeline.zoom <= 1.0 + 1e-6:
            return
        viewport_w = self._timeline_viewport_width()
        if viewport_w <= 1.0:
            return
        content_w = float(self._timeline.virtual_content_width(viewport_w))
        tx = VideoTimelineBar.PAD_X
        tw = max(10.0, content_w - tx * 2.0)
        pos_x = time_to_pixel(pos_sec, self._duration, tx, tw)
        target = compute_auto_scroll_x(pos_x, self._timeline.scroll_x, viewport_w, content_w)
        if target is not None:
            self._timeline.set_scroll_x(target, viewport_w)
            self._sync_timeline_adjustment()

    def toggle_play(self) -> None:
        if self._playbin is None:
            return
        if self._playing:
            self._playing = False
            self._play_btn.set_label(tr("vid_play"))
            self._playbin.set_state(Gst.State.PAUSED)
        else:
            if self._duration > 0.0 and self._timeline.position >= self._duration - 0.05:
                self._seek_to(0.0, accurate=False)
            self._playing = True
            self._play_btn.set_label(tr("vid_pause"))
            self._playbin.set_state(Gst.State.PLAYING)

    def _toggle_mute(self) -> None:
        if self._playbin is None:
            return
        self._muted = not self._muted
        self._playbin.set_property("mute", self._muted)
        self._mute_btn.set_label("🔇" if self._muted else "🔊")

    def _seek_to(self, sec: float, accurate: bool = True) -> None:
        if self._playbin is None:
            return
        clamped = max(0.0, min(self._duration if self._duration > 0 else sec, sec))
        now = time.monotonic()
        if not accurate and (now - self._last_scrub_ts) < 0.06:
            self._timeline.position = clamped
            self.annotation_overlay.set_time(clamped)
            self._update_time_label()
            return
        self._last_scrub_ts = now
        flags = Gst.SeekFlags.FLUSH | (Gst.SeekFlags.ACCURATE if accurate else Gst.SeekFlags.KEY_UNIT)
        self._playbin.seek_simple(
            Gst.Format.TIME,
            flags,
            int(clamped * Gst.SECOND),
        )
        self._timeline.position = clamped
        self.annotation_overlay.set_time(clamped)
        self._update_time_label()

    def _step_by(self, delta_sec: float) -> None:
        if self._playing:
            self.toggle_play()
        self._seek_to(self._timeline.position + delta_sec)

    def _on_range_changed(self, _in_s: float, _out_s: float) -> None:
        self._update_time_label()

    def _update_time_label(self) -> None:
        sel_dur = max(0.0, self._timeline.out_sec - self._timeline.in_sec)
        size_txt = ""
        if self._video_path and self._video_path.exists():
            size_txt = f"  •  {format_file_size(self._video_path.stat().st_size)}"
        self._time_lbl.set_text(
            f"{format_timecode(self._timeline.position)} / {format_timecode(self._duration)}"
            f"  •  {tr('vid_span_label')} {format_timecode(self._timeline.in_sec)} → {format_timecode(self._timeline.out_sec)}"
            f" ({format_timecode(sel_dur)}){size_txt}"
        )

    def _on_stage_right_click(self, _gesture, _n_press: int, x: float, y: float) -> None:
        if self._video_path is None:
            return
        items: list[tuple[str, Callable[[], None], bool]] = []
        if self._on_copy_video is not None:
            items.append((tr("vid_ctx_copy_video"), self._on_copy_video, False))
        items.append((tr("vid_ctx_copy_frame"), self.copy_current_frame_to_clipboard, False))
        if self._on_duplicate_video is not None:
            items.append((tr("vid_ctx_dup_video"), self._duplicate_current_video, False))
        items.append((tr("vid_ctx_save_mp4"), self._open_save_compress_dialog, False))
        show_popover_menu(self._stage, items, pointing_to=(x, y))

    def copy_current_frame_to_clipboard(self) -> None:
        if self._video_path is None:
            return
        with self._frame_lock:
            snap = self._last_frame
        try:
            if snap is not None:
                w, h, raw = snap
                frame = CaptureFrame(width=w, height=h, rgba=raw[: w * h * 4], source_kind="video-frame")
            else:
                frame = extract_video_frame(self._video_path, timestamp_sec=self._timeline.position)
            if copy_png_to_clipboard(frame.to_png_bytes()):
                self._on_toast(tr("vid_frame_copied"))
            else:
                self._on_toast(tr("vid_clipboard_unavailable"))
        except Exception as exc:
            self._on_toast(tr("vid_frame_copy_error", error=exc))

    def _duplicate_current_video(self) -> None:
        if self._on_duplicate_video is not None:
            self._on_duplicate_video()

    def _grab_current_frame(self) -> None:
        if self._video_path is None:
            return
        with self._frame_lock:
            snap = self._last_frame
        if snap is not None:
            w, h, raw = snap
            frame = CaptureFrame(width=w, height=h, rgba=raw[: w * h * 4], source_kind="video-frame")
            self._on_frame_grabbed(frame, f"Frame {format_timecode(self._timeline.position)} — {self._video_title}")
            return
        try:
            frame = extract_video_frame(self._video_path, timestamp_sec=self._timeline.position)
            self._on_frame_grabbed(frame, f"Frame {format_timecode(self._timeline.position)} — {self._video_title}")
        except Exception as exc:
            self._on_toast(tr("vid_frame_grab_error", error=exc))

    def _set_busy(self, busy: bool) -> None:
        for b in (
            self._btn_annotate,
            self._btn_apply_annotations,
            self._btn_cut,
            self._btn_trim,
            self._btn_dup,
            self._btn_gif,
            self._btn_save_mp4,
        ):
            b.set_sensitive(not busy)

    def _run_apply_annotations(self) -> None:
        if self._on_before_export_annotations is not None:
            self._on_before_export_annotations()
        if self._video_path is None or not self.annotation_overlay.scene.annotations:
            return
        src = self._video_path
        scene_snapshot = Scene.from_dict(self.annotation_overlay.scene.to_dict())
        title = self._next_copy_title(self._video_title)
        safe_stem = sanitize_ascii_filename(title, "video")
        tmp_dir = Path(tempfile.mkdtemp(prefix="snaplin_ann_vid_"))
        out = tmp_dir / f"{safe_stem}.mp4"
        self._set_busy(True)
        self._on_toast(tr("vid_applying_annotations"))

        def worker():
            try:
                render_annotated_video(src, out, scene_snapshot, preset_id="original")
                GLib.idle_add(self._finish_video_edit, out, title)
            except Exception as exc:
                import shutil

                shutil.rmtree(tmp_dir, ignore_errors=True)
                GLib.idle_add(self._fail_video_edit, tr("vid_apply_annotations_error", error=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _run_trim_segment(self) -> None:
        if self._video_path is None:
            return
        in_s, out_s = self._timeline.in_sec, self._timeline.out_sec
        src = self._video_path
        title = self._next_copy_title(self._video_title)
        safe_stem = sanitize_ascii_filename(title, "video")
        tmp_dir = Path(tempfile.mkdtemp(prefix="snaplin_trim_"))
        out = tmp_dir / f"{safe_stem}.mp4"
        self._set_busy(True)
        self._on_toast(tr("vid_trimming"))

        def worker():
            try:
                trim_video(src, out, in_s, out_s)
                GLib.idle_add(self._finish_video_edit, out, title)
            except Exception as exc:
                import shutil

                shutil.rmtree(tmp_dir, ignore_errors=True)
                GLib.idle_add(self._fail_video_edit, tr("vid_trim_error", error=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _run_cut_segment(self) -> None:
        if self._video_path is None:
            return
        in_s, out_s = self._timeline.in_sec, self._timeline.out_sec
        src = self._video_path
        title = self._next_copy_title(self._video_title)
        safe_stem = sanitize_ascii_filename(title, "video")
        tmp_dir = Path(tempfile.mkdtemp(prefix="snaplin_cut_"))
        out = tmp_dir / f"{safe_stem}.mp4"
        self._set_busy(True)
        self._on_toast(tr("vid_cutting"))

        def worker():
            try:
                cut_video_segment(src, out, in_s, out_s)
                GLib.idle_add(self._finish_video_edit, out, title)
            except Exception as exc:
                import shutil

                shutil.rmtree(tmp_dir, ignore_errors=True)
                GLib.idle_add(self._fail_video_edit, tr("vid_cut_error", error=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_video_edit(self, out_path: Path, title: str) -> bool:
        self._set_busy(False)
        self._on_new_video_created(out_path, title)
        return False

    def _fail_video_edit(self, msg: str) -> bool:
        self._set_busy(False)
        self._on_toast(msg)
        return False

    def _finish_export_job(self, job_id: Optional[int], out_path: Path, final_bytes: int, msg: str) -> bool:
        self._set_busy(False)
        if job_id is not None and self._on_export_finished is not None:
            self._on_export_finished(job_id, out_path, final_bytes)
        self._on_toast(msg)
        return False

    def _fail_export_job(self, job_id: Optional[int], err_msg: str, toast_msg: str) -> bool:
        self._set_busy(False)
        if job_id is not None and self._on_export_failed is not None:
            self._on_export_failed(job_id, err_msg)
        self._on_toast(toast_msg)
        return False

    def _default_export_dir(self) -> Path:
        if self._get_default_export_dir is not None:
            try:
                d = self._get_default_export_dir()
                d.mkdir(parents=True, exist_ok=True)
                return d
            except Exception:
                pass
        for cand in (Path.home() / "Vídeos", Path.home() / "Videos", Path.home()):
            if cand.exists() and cand.is_dir():
                return cand
        return Path.home()

    def _export_gif_dialog(self) -> None:
        if self._on_before_export_annotations is not None:
            self._on_before_export_annotations()
        if self._video_path is None:
            return
        src = self._video_path
        in_s, out_s = self._timeline.in_sec, self._timeline.out_sec
        chooser = Gtk.FileChooserNative.new(
            tr("vid_dlg_gif_title"), self.get_root(), Gtk.FileChooserAction.SAVE, tr("vid_dlg_gif_btn"), tr("btn_cancel")
        )
        chooser.set_current_folder(Gio.File.new_for_path(str(self._default_export_dir())))
        safe = sanitize_ascii_filename(self._video_title, "video")
        chooser.set_current_name(f"{safe}.gif")
        self._active_chooser = chooser  # Keep strong Python ref until response!
        scene_snapshot = (
            Scene.from_dict(self.annotation_overlay.scene.to_dict())
            if self.annotation_overlay.scene.annotations
            else None
        )

        def on_resp(dlg, resp):
            self._active_chooser = None
            if resp == Gtk.ResponseType.ACCEPT:
                gf = dlg.get_file()
                if gf and gf.get_path():
                    target = Path(gf.get_path())
                    if target.suffix.lower() != ".gif":
                        target = target.with_suffix(".gif")
                    self._set_busy(True)
                    self._on_toast(tr("vid_gif_generating"))
                    orig_bytes = src.stat().st_size if src.exists() else 0
                    job_id = (
                        self._on_export_started(self._video_title, target, "gif", "GIF", orig_bytes)
                        if self._on_export_started is not None
                        else None
                    )

                    def worker():
                        try:
                            export_video_to_gif(
                                src,
                                target,
                                fps=12,
                                width=800,
                                start_sec=in_s,
                                end_sec=out_s,
                                scene=scene_snapshot,
                            )
                            final_b = target.stat().st_size if target.exists() else 0
                            GLib.idle_add(
                                self._finish_export_job,
                                job_id,
                                target,
                                final_b,
                                tr("vid_gif_saved", name=target.name),
                            )
                        except Exception as exc:
                            GLib.idle_add(
                                self._fail_export_job,
                                job_id,
                                str(exc),
                                tr("vid_gif_error", error=exc),
                            )

                    threading.Thread(target=worker, daemon=True).start()
            dlg.destroy()

        chooser.connect("response", on_resp)
        chooser.show()

    def _open_save_compress_dialog(self) -> None:
        """Show compression options with live current size and estimated final size before saving."""
        if self._on_before_export_annotations is not None:
            self._on_before_export_annotations()
        if self._video_path is None or not self._video_path.exists():
            return
        src = self._video_path
        info = self._video_info or probe_video_info(src)
        orig_bytes = src.stat().st_size

        dlg = Gtk.Dialog(title=tr("vid_dlg_mp4_title"), transient_for=self.get_root(), modal=True)
        dlg.set_default_size(480, 320)
        dlg.add_button(tr("btn_cancel"), Gtk.ResponseType.CANCEL)
        dlg.add_button(tr("vid_dlg_mp4_choose"), Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)

        area = dlg.get_content_area()
        area.set_spacing(10)
        area.set_margin_top(14)
        area.set_margin_bottom(14)
        area.set_margin_start(16)
        area.set_margin_end(16)

        res_txt = f"{info.width}×{info.height}" if info.width else "—"
        cur_lbl = Gtk.Label(
            label=tr(
                "vid_cur_size",
                size=format_file_size(orig_bytes),
                res=res_txt,
                dur=format_timecode(info.duration_sec),
            ),
            xalign=0,
        )
        cur_lbl.add_css_class("heading")
        area.append(cur_lbl)

        area.append(Gtk.Label(label=tr("vid_compression_level"), xalign=0))

        preset_labels = [p.label for p in VIDEO_COMPRESSION_PRESETS]
        drop = Gtk.DropDown(model=Gtk.StringList.new(preset_labels))
        drop.set_selected(2)  # Default to "Equilibrado / Web" so user immediately sees savings
        area.append(drop)

        desc_lbl = Gtk.Label(label="", xalign=0, wrap=True)
        desc_lbl.add_css_class("dim-label")
        area.append(desc_lbl)

        est_lbl = Gtk.Label(label="", xalign=0)
        est_lbl.add_css_class("title-4")
        area.append(est_lbl)

        def refresh_estimate(*_args) -> None:
            idx = int(drop.get_selected())
            preset = VIDEO_COMPRESSION_PRESETS[idx]
            cur_b, est_b = estimate_compressed_size_bytes(src, preset.id, info=info)
            desc_lbl.set_text(preset.description)
            if preset.id == "original":
                est_lbl.set_text(tr("vid_est_exact", size=format_file_size(est_b)))
            else:
                pct = max(0, int(round((1.0 - (est_b / max(1, cur_b))) * 100)))
                est_lbl.set_text(tr("vid_est_approx", size=format_file_size(est_b), pct=pct))

        drop.connect("notify::selected", refresh_estimate)
        refresh_estimate()

        def on_dialog_resp(d, resp):
            chosen_preset = VIDEO_COMPRESSION_PRESETS[int(drop.get_selected())]
            d.destroy()
            if resp == Gtk.ResponseType.OK:
                GLib.idle_add(self._choose_mp4_destination_and_export, src, chosen_preset.id)

        dlg.connect("response", on_dialog_resp)
        dlg.present()

    def _choose_mp4_destination_and_export(self, src: Path, preset_id: str) -> None:
        if self._on_before_export_annotations is not None:
            self._on_before_export_annotations()
        chooser = Gtk.FileChooserNative.new(
            tr("vid_dlg_mp4_save_title"), self.get_root(), Gtk.FileChooserAction.SAVE, tr("btn_save"), tr("btn_cancel")
        )
        chooser.set_current_folder(Gio.File.new_for_path(str(self._default_export_dir())))
        safe = sanitize_ascii_filename(self._video_title, "video")
        suffix = "" if preset_id == "original" else f"_{preset_id}"
        chooser.set_current_name(f"{safe}{suffix}.mp4")
        self._active_chooser = chooser  # Keep strong Python ref until response!
        scene_snapshot = (
            Scene.from_dict(self.annotation_overlay.scene.to_dict())
            if self.annotation_overlay.scene.annotations
            else None
        )

        def on_resp(dlg, resp):
            self._active_chooser = None
            if resp == Gtk.ResponseType.ACCEPT:
                gf = dlg.get_file()
                if gf and gf.get_path():
                    target = Path(gf.get_path())
                    if target.suffix.lower() != ".mp4":
                        target = target.with_suffix(".mp4")
                    self._set_busy(True)
                    if preset_id == "original":
                        self._on_toast(tr("vid_mp4_saving"))
                    else:
                        self._on_toast(tr("vid_mp4_compressing"))

                    preset = get_compression_preset(preset_id)
                    orig_bytes = src.stat().st_size if src.exists() else 0
                    job_id = (
                        self._on_export_started(self._video_title, target, "mp4", preset.label, orig_bytes)
                        if self._on_export_started is not None
                        else None
                    )

                    def worker():
                        try:
                            if scene_snapshot is not None:
                                out_p, orig_b, final_b = render_annotated_video(
                                    src, target, scene_snapshot, preset_id=preset_id
                                )
                            else:
                                out_p, orig_b, final_b = compress_video(src, target, preset_id)
                            pct = int(round((1.0 - (final_b / max(1, orig_b))) * 100))
                            pct_part = f" (-{pct}%)" if pct > 0 else ""
                            msg = tr(
                                "vid_mp4_saved",
                                name=out_p.name,
                                orig=format_file_size(orig_b),
                                final=format_file_size(final_b),
                                pct_part=pct_part,
                            )
                            GLib.idle_add(self._finish_export_job, job_id, out_p, final_b, msg)
                        except Exception as exc:
                            GLib.idle_add(
                                self._fail_export_job,
                                job_id,
                                str(exc),
                                tr("vid_mp4_error", error=exc),
                            )

                    threading.Thread(target=worker, daemon=True).start()
            dlg.destroy()

        chooser.connect("response", on_resp)
        chooser.show()
