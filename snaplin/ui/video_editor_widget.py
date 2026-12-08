"""Embedded GStreamer video player (playbin + appsink -> Gdk.MemoryTexture) and SnapLin timeline editor."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable, Optional

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, Gio, GLib, Gst, Gtk

from snaplin.export.still import copy_png_to_clipboard
from snaplin.i18n import tr
from snaplin.models.frame import CaptureFrame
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
        return data[: row_bytes * h]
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
    """Choose a clean human-friendly tick interval in seconds so ruler timestamps never overlap."""
    if duration <= 0.0 or track_w <= 0.0:
        return 1.0
    max_labels = max(2, int(track_w // 72))
    raw_step = duration / max_labels
    for cand in (0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 30.0, 60.0, 120.0, 300.0, 600.0):
        if cand >= raw_step:
            return cand
    return 600.0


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
TRACK_BAR_H = 14.0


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


class VideoTimelineBar(Gtk.DrawingArea):
    """Interactive Cairo timeline with separate upper IN/OUT trim lane, Playhead, and timestamp ruler."""

    PAD_X = 28.0

    def __init__(
        self,
        on_seek: Callable[..., None],
        on_range_changed: Callable[[float, float], None],
    ) -> None:
        super().__init__()
        self.set_content_height(104)
        self.set_hexpand(True)
        self.set_draw_func(self._on_draw)

        self._on_seek = on_seek
        self._on_range_changed = on_range_changed

        self.duration: float = 0.0
        self.position: float = 0.0
        self.in_sec: float = 0.0
        self.out_sec: float = 0.0
        self._drag_target: Optional[str] = None  # "in" | "out" | "playhead"
        self._drag_start_x: float = 0.0

        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.add_controller(drag)

    def configure(self, duration: float) -> None:
        self.duration = max(0.0, float(duration))
        self.position = 0.0
        self.in_sec = 0.0
        self.out_sec = self.duration
        self.queue_draw()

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

    def _track_geom(self) -> tuple[float, float]:
        w = max(60.0, float(self.get_width()))
        return (self.PAD_X, max(10.0, w - self.PAD_X * 2.0))

    def _on_drag_begin(self, _g, x: float, y: float) -> None:
        if self.duration <= 0.0:
            return
        tx, tw = self._track_geom()
        in_x = time_to_pixel(self.in_sec, self.duration, tx, tw)
        out_x = time_to_pixel(self.out_sec, self.duration, tx, tw)
        pos_x = time_to_pixel(self.position, self.duration, tx, tw)
        self._drag_start_x = x

        self._drag_target = pick_timeline_drag_target(x, y, in_x, out_x, pos_x)
        if self._drag_target == "playhead":
            t = pixel_to_time(x, self.duration, tx, tw)
            self.position = t
            self._on_seek(t, True)
            self.queue_draw()

    def _on_drag_update(self, _g, offset_x: float, _oy: float) -> None:
        if self._drag_target is None or self.duration <= 0.0:
            return
        tx, tw = self._track_geom()
        x = self._drag_start_x + offset_x
        t = pixel_to_time(x, self.duration, tx, tw)
        if self._drag_target == "in":
            # Move ONLY the green IN marker; keep video playhead / timestamp completely independent!
            self.in_sec, self.out_sec = clamp_trim_range(t, self.out_sec, self.duration)
            self._on_range_changed(self.in_sec, self.out_sec)
        elif self._drag_target == "out":
            # Move ONLY the red OUT marker; keep video playhead / timestamp completely independent!
            self.in_sec, self.out_sec = clamp_trim_range(self.in_sec, t, self.duration)
            self._on_range_changed(self.in_sec, self.out_sec)
        else:
            self.position = t
            self._on_seek(t, False)
        self.queue_draw()

    def _on_drag_end(self, _g, _ox: float, _oy: float) -> None:
        was_playhead = self._drag_target == "playhead"
        self._drag_target = None
        if was_playhead and self.duration > 0.0:
            self._on_seek(self.position, True)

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
        tx, tw = self.PAD_X, max(10.0, width - self.PAD_X * 2.0)
        bar_y = TRACK_BAR_Y
        bar_h = TRACK_BAR_H
        ruler_y = bar_y + bar_h + 6.0

        # Background
        cr.set_source_rgba(0.11, 0.12, 0.14, 1.0)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        # Subtle upper lane separator for IN/OUT trim handles
        cr.set_source_rgba(0.15, 0.16, 0.19, 1.0)
        cr.rectangle(0, 0, width, TRIM_LANE_BOTTOM)
        cr.fill()
        cr.set_source_rgba(0.24, 0.26, 0.30, 0.65)
        cr.set_line_width(1.0)
        cr.move_to(0, TRIM_LANE_BOTTOM)
        cr.line_to(width, TRIM_LANE_BOTTOM)
        cr.stroke()

        # Full track groove
        cr.set_source_rgba(0.24, 0.26, 0.30, 1.0)
        cr.rectangle(tx, bar_y, tw, bar_h)
        cr.fill()

        if self.duration <= 0.0:
            return

        # Timestamp ruler ticks & labels along bottom of track
        step = choose_ruler_step(self.duration, tw)
        cr.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(10.0)
        t = 0.0
        last_label_right = -100.0
        while t <= self.duration + 1e-6:
            x = time_to_pixel(t, self.duration, tx, tw)
            # Major tick
            cr.set_source_rgba(0.58, 0.62, 0.68, 0.9)
            cr.set_line_width(1.2)
            cr.move_to(x, ruler_y)
            cr.line_to(x, ruler_y + 7.0)
            cr.stroke()

            lbl = format_ruler_tick(t) if step >= 1.0 else format_timecode(t)
            ext = cr.text_extents(lbl)
            lx = max(4.0, min(width - ext.width - 4.0, x - ext.width / 2.0))
            if lx >= last_label_right + 8.0:
                cr.set_source_rgba(0.80, 0.83, 0.88, 0.95)
                cr.move_to(lx, ruler_y + 18.0)
                cr.show_text(lbl)
                last_label_right = lx + ext.width

            # Minor half-step tick
            half = t + step / 2.0
            if half < self.duration:
                hx = time_to_pixel(half, self.duration, tx, tw)
                cr.set_source_rgba(0.42, 0.45, 0.50, 0.7)
                cr.set_line_width(1.0)
                cr.move_to(hx, ruler_y)
                cr.line_to(hx, ruler_y + 4.0)
                cr.stroke()
            t += step

        # Ensure end timestamp is visible if spaced cleanly
        end_x = time_to_pixel(self.duration, self.duration, tx, tw)
        end_lbl = format_timecode(self.duration)
        ext_e = cr.text_extents(end_lbl)
        elx = width - ext_e.width - 4.0
        if elx >= last_label_right + 8.0:
            cr.set_source_rgba(0.80, 0.83, 0.88, 0.95)
            cr.move_to(elx, ruler_y + 18.0)
            cr.show_text(end_lbl)

        # Selected IN -> OUT span highlight
        in_x = time_to_pixel(self.in_sec, self.duration, tx, tw)
        out_x = time_to_pixel(self.out_sec, self.duration, tx, tw)
        pos_x = time_to_pixel(self.position, self.duration, tx, tw)

        cr.set_source_rgba(0.20, 0.52, 0.89, 0.55)
        cr.rectangle(in_x, bar_y - 2.0, max(2.0, out_x - in_x), bar_h + 4.0)
        cr.fill()

        # Played progress fill
        cr.set_source_rgba(1.0, 0.65, 0.0, 0.88)
        cr.rectangle(tx, bar_y + 3.0, max(0.0, pos_x - tx), bar_h - 6.0)
        cr.fill()

        # Green IN handle in dedicated upper lane + subtle vertical guide down to track
        cr.set_source_rgba(0.18, 0.76, 0.49, 0.72)
        cr.set_line_width(1.8)
        cr.move_to(in_x, 27.0)
        cr.line_to(in_x, bar_y + bar_h + 3.0)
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
        cr.set_source_rgba(0.92, 0.22, 0.22, 0.72)
        cr.set_line_width(1.8)
        cr.move_to(out_x, 27.0)
        cr.line_to(out_x, bar_y + bar_h + 3.0)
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
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.98)
        cr.set_line_width(2.4)
        cr.move_to(pos_x, bar_y - 6.0)
        cr.line_to(pos_x, bar_y + bar_h + 6.0)
        cr.stroke()
        cr.set_source_rgba(1.0, 0.82, 0.0, 1.0)
        cr.arc(pos_x, bar_y + bar_h / 2.0, 6.5, 0, 6.283185)
        cr.fill_preserve()
        cr.set_source_rgba(0.08, 0.08, 0.1, 1.0)
        cr.set_line_width(1.6)
        cr.stroke()
        self._draw_pill(
            cr, pos_x, 32.0, format_timecode(self.position),
            (0.96, 0.72, 0.04, 0.96), (0.08, 0.08, 0.10, 1.0), width
        )


class VideoEditorWidget(Gtk.Box):
    """Complete embedded video player + timestamped timeline + duplicate + MP4 compression export."""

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
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_margin_top(8)
        self.set_margin_bottom(8)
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

        self._video_path: Optional[Path] = None
        self._video_info: Optional[VideoInfo] = None
        self._video_title: str = "Vídeo"
        self._duration: float = 0.0
        self._playing: bool = False
        self._muted: bool = False
        self._playbin = None
        self._appsink = None
        self._poll_id: int = 0
        self._active_chooser = None
        self._last_scrub_ts: float = 0.0

        self._frame_lock = threading.Lock()
        self._pending_frame: Optional[tuple[int, int, bytes]] = None
        self._last_frame: Optional[tuple[int, int, bytes]] = None
        self._frame_scheduled: bool = False
        self._load_gen: int = 0
        self._appsink_sigs: list[int] = []

        # Top video preview stage
        stage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        stage.set_hexpand(True)
        stage.set_vexpand(True)
        stage.add_css_class("video-stage")
        self._stage = stage

        self._picture = Gtk.Picture()
        self._picture.set_hexpand(True)
        self._picture.set_vexpand(True)
        self._picture.set_can_shrink(True)
        if hasattr(self._picture, "set_keep_aspect_ratio"):
            self._picture.set_keep_aspect_ratio(True)
        stage.append(self._picture)

        rclick = Gtk.GestureClick()
        rclick.set_button(3)
        rclick.connect("pressed", self._on_stage_right_click)
        stage.add_controller(rclick)

        self.append(stage)

        # Interactive timeline with timestamp ruler
        self._timeline = VideoTimelineBar(
            on_seek=self._seek_to,
            on_range_changed=self._on_range_changed,
        )
        self.append(self._timeline)

        # Timecode + transport controls row
        transport = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        self._play_btn = Gtk.Button(label=tr("vid_play"))
        self._play_btn.add_css_class("suggested-action")
        self._play_btn.connect("clicked", lambda _b: self.toggle_play())

        btn_back = Gtk.Button(label="◀")
        btn_back.set_tooltip_text(tr("vid_back_tooltip"))
        btn_back.connect("clicked", lambda _b: self._step_by(-0.2))

        btn_fwd = Gtk.Button(label="▶")
        btn_fwd.set_tooltip_text(tr("vid_fwd_tooltip"))
        btn_fwd.connect("clicked", lambda _b: self._step_by(0.2))

        self._mute_btn = Gtk.Button(label="🔊")
        self._mute_btn.set_tooltip_text(tr("vid_mute_tooltip"))
        self._mute_btn.connect("clicked", lambda _b: self._toggle_mute())

        btn_set_in = Gtk.Button(label=tr("vid_mark_in"))
        btn_set_in.set_tooltip_text(tr("vid_mark_in_tooltip"))
        btn_set_in.connect("clicked", lambda _b: self._timeline.set_in_point(self._timeline.position))

        btn_set_out = Gtk.Button(label=tr("vid_mark_out"))
        btn_set_out.set_tooltip_text(tr("vid_mark_out_tooltip"))
        btn_set_out.connect("clicked", lambda _b: self._timeline.set_out_point(self._timeline.position))

        self._time_lbl = Gtk.Label(
            label=f"00:00.0 / 00:00.0  •  {tr('vid_span_label')} 00:00.0 → 00:00.0",
            xalign=1,
            hexpand=True,
        )
        self._time_lbl.add_css_class("caption")

        for w in (self._play_btn, btn_back, btn_fwd, self._mute_btn, btn_set_in, btn_set_out, self._time_lbl):
            transport.append(w)
        self.append(transport)

        # Editing & export action bar
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.CENTER)

        self._btn_cut = Gtk.Button(label=tr("vid_cut"))
        self._btn_cut.set_tooltip_text(tr("vid_cut_tooltip"))
        self._btn_cut.connect("clicked", lambda _b: self._run_cut_segment())

        self._btn_trim = Gtk.Button(label=tr("vid_trim"))
        self._btn_trim.set_tooltip_text(tr("vid_trim_tooltip"))
        self._btn_trim.connect("clicked", lambda _b: self._run_trim_segment())

        self._btn_dup = Gtk.Button(label=tr("vid_dup"))
        self._btn_dup.set_tooltip_text(tr("vid_dup_tooltip"))
        self._btn_dup.connect("clicked", lambda _b: self._duplicate_current_video())

        self._btn_grab = Gtk.Button(label=tr("vid_grab"))
        self._btn_grab.connect("clicked", lambda _b: self._grab_current_frame())

        self._btn_gif = Gtk.Button(label=tr("vid_gif"))
        self._btn_gif.connect("clicked", lambda _b: self._export_gif_dialog())

        self._btn_save_mp4 = Gtk.Button(label=tr("vid_save_mp4"))
        self._btn_save_mp4.add_css_class("suggested-action")
        self._btn_save_mp4.connect("clicked", lambda _b: self._open_save_compress_dialog())

        for b in (
            self._btn_cut,
            self._btn_trim,
            self._btn_dup,
            self._btn_grab,
            self._btn_gif,
            self._btn_save_mp4,
        ):
            actions.append(b)
        self.append(actions)

    def load_video(self, video_path: Path, title: str) -> None:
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
        self._timeline.configure(self._duration)
        self._update_time_label()

        Gst.init(None)
        disable_unstable_vaapi_plugins()
        playbin = Gst.ElementFactory.make("playbin", "snaplin-player")
        if playbin is None:
            self._on_toast(tr("vid_no_playbin"))
            return

        vsink_bin = Gst.parse_bin_from_description(
            "videoconvert ! video/x-raw,format=RGBA ! appsink name=vsink emit-signals=true max-buffers=1 drop=true sync=true",
            True,
        )
        appsink = vsink_bin.get_by_name("vsink")
        self._appsink_sigs = [
            appsink.connect("new-sample", self._on_new_sample),
            appsink.connect("new-preroll", self._on_new_preroll),
        ]
        self._appsink = appsink
        playbin.set_property("video-sink", vsink_bin)

        asink = Gst.ElementFactory.make("autoaudiosink", None) or Gst.ElementFactory.make("fakesink", None)
        if asink is not None:
            playbin.set_property("audio-sink", asink)

        playbin.set_property("uri", video_path.resolve().as_uri())
        self._playbin = playbin
        self._playing = False
        self._play_btn.set_label(tr("vid_play"))

        playbin.set_state(Gst.State.PAUSED)
        self._poll_id = GLib.timeout_add(80, self._poll_position)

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
                tex = Gdk.MemoryTexture.new(
                    w, h, Gdk.MemoryFormat.R8G8B8A8, GLib.Bytes.new(raw[:expected]), w * 4
                )
                self._picture.set_paintable(tex)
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
                self._seek_to(0.0)
            elif msg.type == Gst.MessageType.ERROR:
                err, _dbg = msg.parse_error()
                self._on_toast(tr("vid_player_error", error=err.message))
                self._playing = False
                self._play_btn.set_label(tr("vid_play"))

        ok_d, dur_ns = self._playbin.query_duration(Gst.Format.TIME)
        if ok_d and dur_ns > 0 and self._duration <= 0.0:
            self._duration = dur_ns / Gst.SECOND
            self._timeline.configure(self._duration)

        ok_p, pos_ns = self._playbin.query_position(Gst.Format.TIME)
        if ok_p and pos_ns >= 0:
            self._timeline.set_position(pos_ns / Gst.SECOND)
            self._update_time_label()
        return True

    def toggle_play(self) -> None:
        if self._playbin is None:
            return
        if self._playing:
            self._playbin.set_state(Gst.State.PAUSED)
            self._playing = False
            self._play_btn.set_label(tr("vid_play"))
        else:
            self._playbin.set_state(Gst.State.PLAYING)
            self._playing = True
            self._play_btn.set_label(tr("vid_pause"))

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
        pop = Gtk.Popover()
        pop.set_parent(self._stage)
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        pop.set_pointing_to(rect)

        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        menu.set_margin_top(6)
        menu.set_margin_bottom(6)
        menu.set_margin_start(6)
        menu.set_margin_end(6)

        def add_item(label: str, cb: Callable[[], None]) -> None:
            b = Gtk.Button(label=label)
            b.add_css_class("flat")

            def run(_btn):
                pop.popdown()
                cb()

            b.connect("clicked", run)
            menu.append(b)

        if self._on_copy_video is not None:
            add_item(tr("vid_ctx_copy_video"), self._on_copy_video)
        add_item(tr("vid_ctx_copy_frame"), self.copy_current_frame_to_clipboard)
        if self._on_duplicate_video is not None:
            add_item(tr("vid_ctx_dup_video"), self._duplicate_current_video)
        add_item(tr("vid_ctx_save_mp4"), self._open_save_compress_dialog)

        pop.set_child(menu)
        pop.connect("closed", lambda p: p.unparent())
        pop.popup()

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
        for b in (self._btn_cut, self._btn_trim, self._btn_dup, self._btn_gif, self._btn_save_mp4):
            b.set_sensitive(not busy)

    def _run_trim_segment(self) -> None:
        if self._video_path is None:
            return
        in_s, out_s = self._timeline.in_sec, self._timeline.out_sec
        src = self._video_path
        title = f"{self._video_title} (trecho {format_timecode(in_s)}-{format_timecode(out_s)})"
        out = src.with_name(f"trimmed_{src.name}")
        self._set_busy(True)
        self._on_toast(tr("vid_trimming"))

        def worker():
            try:
                trim_video(src, out, in_s, out_s)
                GLib.idle_add(self._finish_video_edit, out, title)
            except Exception as exc:
                GLib.idle_add(self._fail_video_edit, tr("vid_trim_error", error=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _run_cut_segment(self) -> None:
        if self._video_path is None:
            return
        in_s, out_s = self._timeline.in_sec, self._timeline.out_sec
        src = self._video_path
        title = f"{self._video_title} (corte {format_timecode(in_s)}-{format_timecode(out_s)})"
        out = src.with_name(f"cut_{src.name}")
        self._set_busy(True)
        self._on_toast(tr("vid_cutting"))

        def worker():
            try:
                cut_video_segment(src, out, in_s, out_s)
                GLib.idle_add(self._finish_video_edit, out, title)
            except Exception as exc:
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
        if self._video_path is None:
            return
        src = self._video_path
        in_s, out_s = self._timeline.in_sec, self._timeline.out_sec
        chooser = Gtk.FileChooserNative.new(
            tr("vid_dlg_gif_title"), self.get_root(), Gtk.FileChooserAction.SAVE, tr("vid_dlg_gif_btn"), tr("btn_cancel")
        )
        chooser.set_current_folder(Gio.File.new_for_path(str(self._default_export_dir())))
        safe = self._video_title.replace("/", "-").replace(" ", "_")
        chooser.set_current_name(f"{safe}.gif")
        self._active_chooser = chooser  # Keep strong Python ref until response!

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
                            export_video_to_gif(src, target, fps=12, width=800, start_sec=in_s, end_sec=out_s)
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
        chooser = Gtk.FileChooserNative.new(
            tr("vid_dlg_mp4_save_title"), self.get_root(), Gtk.FileChooserAction.SAVE, tr("btn_save"), tr("btn_cancel")
        )
        chooser.set_current_folder(Gio.File.new_for_path(str(self._default_export_dir())))
        safe = self._video_title.replace("/", "-").replace(" ", "_")
        suffix = "" if preset_id == "original" else f"_{preset_id}"
        chooser.set_current_name(f"{safe}{suffix}.mp4")
        self._active_chooser = chooser  # Keep strong Python ref until response!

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
