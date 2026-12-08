"""SnapLin multi-monitor 1:1 interactive selection overlay with high-visibility crosshair & loupe."""

from __future__ import annotations

import math
from typing import Callable, Optional

import cairo
import gi
from PIL import Image

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk

from snaplin.capture.base import WindowInfo
from snaplin.i18n import tr
from snaplin.models.frame import CaptureFrame, Rect


def build_crosshair_cursor_rgba(size: int = 56) -> tuple[int, int, bytes]:
    """Render a large, high-visibility neon crosshair cursor as straight RGBA8 bytes.

    Used by Gdk.Cursor.new_from_texture so the compositor/X11 guarantees the cursor
    always renders ABOVE selection square lines, corner brackets, guides, and loupe.
    """
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    cr = cairo.Context(surf)
    cx = cy = size / 2.0
    arm_outer = size * 0.45
    arm_inner = size * 0.13
    ring_r = size * 0.25

    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    arms = (
        (cx - arm_outer, cy, cx - arm_inner, cy),
        (cx + arm_inner, cy, cx + arm_outer, cy),
        (cx, cy - arm_outer, cx, cy - arm_inner),
        (cx, cy + arm_inner, cx, cy + arm_outer),
    )

    # Outer dark outline for white backgrounds
    cr.set_source_rgba(0.0, 0.0, 0.0, 0.92)
    cr.set_line_width(7.0)
    for x1, y1, x2, y2 in arms:
        cr.move_to(x1, y1)
        cr.line_to(x2, y2)
        cr.stroke()
    cr.set_line_width(5.2)
    cr.arc(cx, cy, ring_r, 0, math.tau)
    cr.stroke()

    # Crisp white halo for dark terminals
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.98)
    cr.set_line_width(4.8)
    for x1, y1, x2, y2 in arms:
        cr.move_to(x1, y1)
        cr.line_to(x2, y2)
        cr.stroke()

    # Vivid neon orange-red core arms
    cr.set_source_rgba(1.0, 0.18, 0.0, 1.0)
    cr.set_line_width(3.2)
    for x1, y1, x2, y2 in arms:
        cr.move_to(x1, y1)
        cr.line_to(x2, y2)
        cr.stroke()

    # Bright yellow inner ring + pinpoint center dot
    cr.set_source_rgba(1.0, 0.88, 0.0, 1.0)
    cr.set_line_width(2.5)
    cr.arc(cx, cy, ring_r, 0, math.tau)
    cr.stroke()

    cr.set_source_rgba(0.0, 0.0, 0.0, 0.95)
    cr.arc(cx, cy, 3.2, 0, math.tau)
    cr.fill()
    cr.set_source_rgba(1.0, 0.22, 0.0, 1.0)
    cr.arc(cx, cy, 2.0, 0, math.tau)
    cr.fill()

    surf.flush()
    raw = bytes(surf.get_data())
    pil = Image.frombuffer("RGBA", (size, size), raw, "raw", "BGRa", surf.get_stride(), 1).copy()
    return (size, size, pil.tobytes())


def create_crosshair_gdk_cursor() -> Optional[Gdk.Cursor]:
    fallback = Gdk.Cursor.new_from_name("crosshair", None)
    try:
        w, h, rgba = build_crosshair_cursor_rgba(56)
        tex = Gdk.MemoryTexture.new(
            w, h, Gdk.MemoryFormat.R8G8B8A8, GLib.Bytes.new(rgba), w * 4
        )
        return Gdk.Cursor.new_from_texture(tex, w // 2, h // 2, fallback)
    except Exception:
        return fallback


def compute_monitor_crop(monitor_rect: Rect, frame_w: int, frame_h: int) -> Rect:
    """Clamp a monitor's virtual desktop geometry safely inside the captured root frame."""
    clamped = monitor_rect.clamped(frame_w, frame_h)
    if clamped.is_empty():
        return Rect(0, 0, frame_w, frame_h)
    return clamped


def local_to_global_rect(local_rect: Rect, monitor_origin: Rect) -> Rect:
    """Translate a monitor-local selection rectangle into global X11 virtual desktop coordinates."""
    r = local_rect.normalized()
    return Rect(monitor_origin.x + r.x, monitor_origin.y + r.y, r.width, r.height)


def compute_cursor_popover_point(
    cursor_x: int,
    cursor_y: int,
    frame_w: int,
    frame_h: int,
    area_w: int,
    area_h: int,
) -> tuple[int, int]:
    """Map frame-space cursor coordinates to clamped widget coordinates for popover anchoring."""
    fw = max(1, int(frame_w))
    fh = max(1, int(frame_h))
    aw = max(1, int(area_w))
    ah = max(1, int(area_h))
    wx = int(round((cursor_x / fw) * aw))
    wy = int(round((cursor_y / fh) * ah))
    return (max(0, min(aw - 1, wx)), max(0, min(ah - 1, wy)))


class _MonitorOverlayWindow(Gtk.Window):
    """One 1:1 fullscreen overlay bound to a single physical monitor."""

    def __init__(
        self,
        controller: "MultiMonitorSelectionController",
        monitor: Optional[Gdk.Monitor],
        monitor_rect: Rect,
        monitor_frame: CaptureFrame,
        windows: list[WindowInfo],
        *,
        allow_window_hover: bool = True,
        default_action: str = "image",
    ) -> None:
        super().__init__(title=tr("window_title_selection"))
        self.set_decorated(False)

        self._controller = controller
        self._monitor = monitor
        self._monitor_rect = monitor_rect
        self._frame = monitor_frame
        self._surface = monitor_frame.to_cairo_surface()
        self._pil = monitor_frame.to_pil()
        # Filter & localize windows intersecting this monitor
        self._windows: list[WindowInfo] = []
        for win in windows:
            ix1 = max(monitor_rect.x, win.rect.x)
            iy1 = max(monitor_rect.y, win.rect.y)
            ix2 = min(monitor_rect.x + monitor_rect.width, win.rect.x + win.rect.width)
            iy2 = min(monitor_rect.y + monitor_rect.height, win.rect.y + win.rect.height)
            if ix2 - ix1 > 8 and iy2 - iy1 > 8:
                self._windows.append(
                    WindowInfo(
                        window_id=win.window_id,
                        title=win.title,
                        rect=Rect(ix1 - monitor_rect.x, iy1 - monitor_rect.y, ix2 - ix1, iy2 - iy1),
                    )
                )

        self._allow_window_hover = allow_window_hover
        self._default_action = default_action

        self._pointer_inside = False
        self._cursor_x = monitor_frame.width // 2
        self._cursor_y = monitor_frame.height // 2
        self._dragging = False
        self._drag_start = (0, 0)
        self._drag_end = (0, 0)
        self._hovered_window: Optional[WindowInfo] = None
        self._final_rect: Optional[Rect] = None
        self._action_popover: Optional[Gtk.Popover] = None

        self._overlay = Gtk.Overlay()
        self.set_child(self._overlay)

        self._area = Gtk.DrawingArea()
        self._area.set_hexpand(True)
        self._area.set_vexpand(True)
        self._area.set_draw_func(self._on_draw)
        self._overlay.set_child(self._area)

        # Input controllers
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", self._on_enter)
        motion.connect("leave", self._on_leave)
        motion.connect("motion", self._on_motion)
        self._area.add_controller(motion)

        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self._area.add_controller(drag)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key)

        # Hardware/compositor custom crosshair cursor — ALWAYS Z-order #1 above square borders & guides
        self._crosshair_cursor = create_crosshair_gdk_cursor()
        self.set_cursor(self._crosshair_cursor)
        self._area.set_cursor(self._crosshair_cursor)

    def show_fullscreen(self) -> None:
        if self._monitor is not None and hasattr(self, "fullscreen_on_monitor"):
            self.fullscreen_on_monitor(self._monitor)
        else:
            self.fullscreen()
        self.present()

    def dismiss_popover(self) -> None:
        if self._action_popover is not None:
            pop = self._action_popover
            self._action_popover = None
            try:
                pop.popdown()
                pop.unparent()
            except Exception:
                pass

    def clear_selection(self) -> None:
        self._final_rect = None
        self._dragging = False
        self.dismiss_popover()
        self._area.queue_draw()

    def _to_frame_coords(self, wx: float, wy: float) -> tuple[int, int]:
        aw = max(1, self._area.get_width())
        ah = max(1, self._area.get_height())
        fx = int(round(wx * (self._frame.width / aw)))
        fy = int(round(wy * (self._frame.height / ah)))
        return (
            max(0, min(self._frame.width - 1, fx)),
            max(0, min(self._frame.height - 1, fy)),
        )

    def _find_window_at(self, fx: int, fy: int) -> Optional[WindowInfo]:
        if not self._allow_window_hover:
            return None
        for win in self._windows:
            if win.rect.contains(fx, fy):
                return win
        return None

    def _on_enter(self, _ctrl, x: float, y: float) -> None:
        self._pointer_inside = True
        self._cursor_x, self._cursor_y = self._to_frame_coords(x, y)
        self._hovered_window = self._find_window_at(self._cursor_x, self._cursor_y)
        self._area.queue_draw()

    def _on_leave(self, _ctrl) -> None:
        if not self._dragging:
            self._pointer_inside = False
            self._hovered_window = None
            self._area.queue_draw()

    def _on_motion(self, _ctrl, x: float, y: float) -> None:
        if self._final_rect is not None:
            return
        self._pointer_inside = True
        self._cursor_x, self._cursor_y = self._to_frame_coords(x, y)
        self._hovered_window = self._find_window_at(self._cursor_x, self._cursor_y)
        self._area.queue_draw()

    def _on_drag_begin(self, _gesture, x: float, y: float) -> None:
        self._controller.clear_other_selections(self)
        self._final_rect = None
        self.dismiss_popover()
        self.set_cursor(self._crosshair_cursor)
        self._area.set_cursor(self._crosshair_cursor)
        self._pointer_inside = True
        self._dragging = True
        self._drag_start = self._to_frame_coords(x, y)
        self._drag_end = self._drag_start
        self._area.queue_draw()

    def _on_drag_update(self, _gesture, offset_x: float, offset_y: float) -> None:
        if not self._dragging:
            return
        aw = max(1, self._area.get_width())
        ah = max(1, self._area.get_height())
        dx = int(round(offset_x * (self._frame.width / aw)))
        dy = int(round(offset_y * (self._frame.height / ah)))
        ex = max(0, min(self._frame.width, self._drag_start[0] + dx))
        ey = max(0, min(self._frame.height, self._drag_start[1] + dy))
        self._drag_end = (ex, ey)
        self._cursor_x, self._cursor_y = ex, ey
        self._area.queue_draw()

    def _on_drag_end(self, _gesture, _ox: float, _oy: float) -> None:
        if not self._dragging:
            return
        self._dragging = False
        rect = Rect(
            self._drag_start[0],
            self._drag_start[1],
            self._drag_end[0] - self._drag_start[0],
            self._drag_end[1] - self._drag_start[1],
        ).normalized()
        if rect.width < 6 and rect.height < 6:
            if self._hovered_window is not None:
                rect = self._hovered_window.rect.clamped(self._frame.width, self._frame.height)
            else:
                rect = Rect(0, 0, self._frame.width, self._frame.height)

        if self._default_action in ("all_in_one", "image"):
            self._final_rect = rect
            self.set_cursor(None)
            self._area.set_cursor(None)  # restore normal arrow cursor for clicking popover actions
            self._area.queue_draw()
            self._show_action_popover(rect)
        else:
            self._final_rect = rect
            self._commit(self._default_action)

    def _show_action_popover(self, rect: Rect) -> None:
        self.dismiss_popover()
        wx, wy = compute_cursor_popover_point(
            self._cursor_x,
            self._cursor_y,
            self._frame.width,
            self._frame.height,
            self._area.get_width() or self._frame.width,
            self._area.get_height() or self._frame.height,
        )

        pop = Gtk.Popover()
        pop.set_parent(self._area)
        pop.set_autohide(False)
        pop.add_css_class("overlay-cursor-popover")
        pt = Gdk.Rectangle()
        pt.x = wx
        pt.y = wy
        pt.width = 1
        pt.height = 1
        pop.set_pointing_to(pt)

        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        menu.set_margin_top(8)
        menu.set_margin_bottom(8)
        menu.set_margin_start(8)
        menu.set_margin_end(8)

        header = Gtk.Label(
            label=f"{tr('overlay_prompt_hint')}  ({rect.width} × {rect.height})",
            xalign=0,
        )
        header.add_css_class("caption")
        header.add_css_class("dim-label")
        menu.append(header)

        btn_editor = Gtk.Button(label=tr("overlay_open_editor"))
        btn_editor.add_css_class("suggested-action")
        btn_editor.connect("clicked", lambda _b: self._commit("image_editor"))
        menu.append(btn_editor)

        btn_copy = Gtk.Button(label=tr("overlay_copy_clipboard"))
        btn_copy.connect("clicked", lambda _b: self._commit("image_copy"))
        menu.append(btn_copy)

        if self._default_action == "all_in_one":
            menu.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
            btn_vid = Gtk.Button(label=tr("overlay_record_video"))
            btn_vid.add_css_class("flat")
            btn_vid.connect("clicked", lambda _b: self._commit("video"))
            btn_scroll = Gtk.Button(label=tr("overlay_scrolling_page"))
            btn_scroll.add_css_class("flat")
            btn_scroll.connect("clicked", lambda _b: self._commit("scrolling"))
            menu.append(btn_vid)
            menu.append(btn_scroll)

        btn_cancel = Gtk.Button(label=tr("btn_cancel_esc"))
        btn_cancel.add_css_class("destructive-action")
        btn_cancel.connect("clicked", lambda _b: self._controller.cancel())
        menu.append(btn_cancel)

        pop.set_child(menu)
        self._action_popover = pop
        pop.popup()

    def _on_key_pressed(self, _ctrl, keyval: int, _keycode: int, state) -> bool:
        if keyval == Gdk.KEY_Escape:
            self._controller.cancel()
            return True
        if self._final_rect is not None:
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                self._commit("image_editor")
                return True
            if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_c, Gdk.KEY_C):
                self._commit("image_copy")
                return True
        return False

    def _commit(self, action: str) -> None:
        if self._final_rect is None:
            return
        self.dismiss_popover()
        global_rect = local_to_global_rect(self._final_rect, self._monitor_rect)
        self._controller.commit(global_rect, action)

    def _active_rect(self) -> Optional[Rect]:
        if self._final_rect is not None:
            return self._final_rect
        if self._dragging:
            r = Rect(
                self._drag_start[0],
                self._drag_start[1],
                self._drag_end[0] - self._drag_start[0],
                self._drag_end[1] - self._drag_start[1],
            ).normalized()
            return r if not r.is_empty() else None
        if self._pointer_inside and self._hovered_window is not None:
            return self._hovered_window.rect.clamped(self._frame.width, self._frame.height)
        return None

    def _on_draw(self, _area, cr: cairo.Context, width: int, height: int) -> None:
        sx = width / self._frame.width
        sy = height / self._frame.height

        # 1. Draw frozen 1:1 image for THIS monitor only
        cr.save()
        cr.scale(sx, sy)
        cr.set_source_surface(self._surface, 0, 0)
        cr.paint()
        cr.restore()

        # 2. Dim outside selection
        sel = self._active_rect()
        cr.set_source_rgba(0, 0, 0, 0.40)
        if sel is not None:
            rx, ry, rw, rh = sel.x * sx, sel.y * sy, sel.width * sx, sel.height * sy
            cr.rectangle(0, 0, width, ry)
            cr.rectangle(0, ry + rh, width, height - (ry + rh))
            cr.rectangle(0, ry, rx, rh)
            cr.rectangle(rx + rw, ry, width - (rx + rw), rh)
            cr.fill()

            # High-contrast double-stroke selection border (dark outer + vivid neon orange inner)
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.75)
            cr.set_line_width(5.0)
            cr.rectangle(rx + 1.5, ry + 1.5, max(2, rw - 3), max(2, rh - 3))
            cr.stroke()

            cr.set_source_rgba(1.0, 0.34, 0.0, 1.0)  # Vivid SnapLin coral-orange
            cr.set_line_width(3.0)
            cr.rectangle(rx + 1.5, ry + 1.5, max(2, rw - 3), max(2, rh - 3))
            cr.stroke()

            # Bright corner brackets for instant visual clarity
            corner = min(14.0, rw / 3.0, rh / 3.0)
            cr.set_source_rgba(1.0, 0.90, 0.0, 1.0)
            cr.set_line_width(3.5)
            for cx0, cy0, dx0, dy0 in (
                (rx, ry, 1, 1),
                (rx + rw, ry, -1, 1),
                (rx, ry + rh, 1, -1),
                (rx + rw, ry + rh, -1, -1),
            ):
                cr.move_to(cx0, cy0 + dy0 * corner)
                cr.line_to(cx0, cy0)
                cr.line_to(cx0 + dx0 * corner, cy0)
                cr.stroke()

            # Crisp dimension badge
            label = f"{sel.width} × {sel.height} px"
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_font_size(14)
            ext = cr.text_extents(label)
            bx = max(10, min(width - ext.width - 24, rx))
            by = ry - 32 if ry > 38 else ry + 10
            cr.set_source_rgba(0.07, 0.07, 0.09, 0.92)
            cr.rectangle(bx, by, ext.width + 18, 26)
            cr.fill()
            cr.set_source_rgba(1.0, 0.34, 0.0, 1.0)
            cr.set_line_width(1.6)
            cr.rectangle(bx, by, ext.width + 18, 26)
            cr.stroke()
            cr.set_source_rgba(1.0, 1.0, 1.0, 1.0)
            cr.move_to(bx + 9, by + 18)
            cr.show_text(label)
        else:
            cr.rectangle(0, 0, width, height)
            cr.fill()

        # 3. High-visibility crosshair guides (broken cleanly around cursor reticle) + loupe
        if self._pointer_inside and self._final_rect is None:
            cx = self._cursor_x * sx
            cy = self._cursor_y * sy
            gap = 28.0

            def stroke_guides():
                if cy - gap > 0:
                    cr.move_to(cx, 0)
                    cr.line_to(cx, cy - gap)
                if cy + gap < height:
                    cr.move_to(cx, cy + gap)
                    cr.line_to(cx, height)
                if cx - gap > 0:
                    cr.move_to(0, cy)
                    cr.line_to(cx - gap, cy)
                if cx + gap < width:
                    cr.move_to(cx + gap, cy)
                    cr.line_to(width, cy)
                cr.stroke()

            cr.set_line_width(4.0)
            cr.set_source_rgba(0.0, 0.0, 0.0, 0.55)
            stroke_guides()

            cr.set_line_width(2.0)
            cr.set_source_rgba(1.0, 0.78, 0.0, 0.96)
            cr.set_dash([8, 5])
            stroke_guides()
            cr.set_dash([])

            self._draw_loupe(cr, width, height, cx, cy)

    def _draw_large_reticle(self, cr: cairo.Context, cx: float, cy: float) -> None:
        arm_outer = 26.0
        arm_inner = 7.0
        ring_r = 14.0

        cr.save()
        cr.set_line_cap(cairo.LINE_CAP_ROUND)

        # Dark outer shadow stroke for visibility on pure white backgrounds
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.85)
        cr.set_line_width(7.0)
        for x1, y1, x2, y2 in (
            (cx - arm_outer, cy, cx - arm_inner, cy),
            (cx + arm_inner, cy, cx + arm_outer, cy),
            (cx, cy - arm_outer, cx, cy - arm_inner),
            (cx, cy + arm_inner, cx, cy + arm_outer),
        ):
            cr.move_to(x1, y1)
            cr.line_to(x2, y2)
            cr.stroke()
        cr.set_line_width(5.0)
        cr.arc(cx, cy, ring_r, 0, math.tau)
        cr.stroke()

        # White contrast middle stroke
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.95)
        cr.set_line_width(4.8)
        for x1, y1, x2, y2 in (
            (cx - arm_outer, cy, cx - arm_inner, cy),
            (cx + arm_inner, cy, cx + arm_outer, cy),
            (cx, cy - arm_outer, cx, cy - arm_inner),
            (cx, cy + arm_inner, cx, cy + arm_outer),
        ):
            cr.move_to(x1, y1)
            cr.line_to(x2, y2)
            cr.stroke()

        # Vivid neon orange-red core arms + glowing yellow ring
        cr.set_source_rgba(1.0, 0.18, 0.0, 1.0)
        cr.set_line_width(3.2)
        for x1, y1, x2, y2 in (
            (cx - arm_outer, cy, cx - arm_inner, cy),
            (cx + arm_inner, cy, cx + arm_outer, cy),
            (cx, cy - arm_outer, cx, cy - arm_inner),
            (cx, cy + arm_inner, cx, cy + arm_outer),
        ):
            cr.move_to(x1, y1)
            cr.line_to(x2, y2)
            cr.stroke()

        cr.set_source_rgba(1.0, 0.85, 0.0, 1.0)
        cr.set_line_width(2.4)
        cr.arc(cx, cy, ring_r, 0, math.tau)
        cr.stroke()

        # Exact center pinpoint
        cr.set_source_rgba(1.0, 0.15, 0.0, 1.0)
        cr.arc(cx, cy, 2.5, 0, math.tau)
        cr.fill()
        cr.restore()

    def _draw_loupe(self, cr: cairo.Context, width: int, height: int, cx: float, cy: float) -> None:
        loupe_size = 144
        zoom = 4

        lx = cx + 32
        ly = cy + 32
        if lx + loupe_size + 16 > width:
            lx = cx - loupe_size - 32
        if ly + loupe_size + 48 > height:
            ly = cy - loupe_size - 52

        cr.save()
        # Dark card backdrop
        cr.set_source_rgba(0.06, 0.07, 0.09, 0.95)
        cr.rectangle(lx - 5, ly - 5, loupe_size + 10, loupe_size + 40)
        cr.fill()

        # Magnified pixels
        cr.rectangle(lx, ly, loupe_size, loupe_size)
        cr.clip()
        cr.save()
        cr.translate(lx + loupe_size / 2, ly + loupe_size / 2)
        cr.scale(zoom, zoom)
        cr.translate(-self._cursor_x - 0.5, -self._cursor_y - 0.5)
        pat = cairo.SurfacePattern(self._surface)
        pat.set_filter(cairo.FILTER_NEAREST)
        cr.set_source(pat)
        cr.paint()
        cr.restore()

        # Center pixel reticle inside loupe
        cr.set_source_rgba(1.0, 0.2, 0.0, 0.95)
        cr.set_line_width(1.6)
        cr.rectangle(
            lx + loupe_size / 2 - zoom / 2,
            ly + loupe_size / 2 - zoom / 2,
            zoom,
            zoom,
        )
        cr.stroke()
        cr.restore()

        # Vivid neon border
        cr.set_source_rgba(1.0, 0.34, 0.0, 1.0)
        cr.set_line_width(2.2)
        cr.rectangle(lx, ly, loupe_size, loupe_size)
        cr.stroke()

        px = max(0, min(self._frame.width - 1, self._cursor_x))
        py = max(0, min(self._frame.height - 1, self._cursor_y))
        r, g, b, _ = self._pil.getpixel((px, py))
        gx = self._monitor_rect.x + px
        gy = self._monitor_rect.y + py
        info = f"{gx},{gy}  #{r:02X}{g:02X}{b:02X}"
        cr.select_font_face("Monospace", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(12.0)
        cr.set_source_rgba(1.0, 1.0, 1.0, 1.0)
        cr.move_to(lx + 4, ly + loupe_size + 22)
        cr.show_text(info)


class MultiMonitorSelectionController:
    """Spawns one 1:1 fullscreen overlay per physical monitor so dual/multi-monitor never squashes."""

    def __init__(
        self,
        frozen_frame: CaptureFrame,
        windows: list[WindowInfo],
        on_selected: Callable[[Rect, str], None],
        on_cancelled: Callable[[], None],
        *,
        allow_window_hover: bool = True,
        default_action: str = "image",
    ) -> None:
        self._on_selected = on_selected
        self._on_cancelled = on_cancelled
        self._finished = False
        self._overlays: list[_MonitorOverlayWindow] = []

        display = Gdk.Display.get_default()
        monitors: list[Gdk.Monitor] = []
        if display is not None:
            mlist = display.get_monitors()
            for i in range(mlist.get_n_items()):
                mon = mlist.get_item(i)
                if mon is not None:
                    monitors.append(mon)

        if not monitors:
            full_rect = Rect(0, 0, frozen_frame.width, frozen_frame.height)
            self._overlays.append(
                _MonitorOverlayWindow(
                    self,
                    None,
                    full_rect,
                    frozen_frame,
                    windows,
                    allow_window_hover=allow_window_hover,
                    default_action=default_action,
                )
            )
        else:
            for mon in monitors:
                geom = mon.get_geometry()
                scale = max(1, int(mon.get_scale_factor()))
                raw_rect = Rect(
                    int(geom.x * scale),
                    int(geom.y * scale),
                    int(geom.width * scale),
                    int(geom.height * scale),
                )
                # Fallback if X11 root size matches logical geometry rather than scaled geometry
                if raw_rect.x + raw_rect.width > frozen_frame.width or raw_rect.y + raw_rect.height > frozen_frame.height:
                    raw_rect = Rect(int(geom.x), int(geom.y), int(geom.width), int(geom.height))
                m_rect = compute_monitor_crop(raw_rect, frozen_frame.width, frozen_frame.height)
                m_frame = frozen_frame.crop(m_rect)
                self._overlays.append(
                    _MonitorOverlayWindow(
                        self,
                        mon,
                        m_rect,
                        m_frame,
                        windows,
                        allow_window_hover=allow_window_hover,
                        default_action=default_action,
                    )
                )

    def present(self) -> None:
        for ov in self._overlays:
            ov.show_fullscreen()

    def clear_other_selections(self, active: _MonitorOverlayWindow) -> None:
        for ov in self._overlays:
            if ov is not active:
                ov.clear_selection()

    def _close_all(self) -> None:
        for ov in self._overlays:
            ov.dismiss_popover()
            ov.close()
        self._overlays.clear()

    def commit(self, global_rect: Rect, action: str) -> None:
        if self._finished:
            return
        self._finished = True
        self._close_all()
        self._on_selected(global_rect, action)

    def cancel(self) -> None:
        if self._finished:
            return
        self._finished = True
        self._close_all()
        self._on_cancelled()


# Backwards-compatible alias
RegionSelectionOverlay = MultiMonitorSelectionController
