"""Interactive GTK 4 DrawingArea canvas with zoom, HiDPI coord mapping, and vector tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk

from snaplin.editor.renderer import render_scene_to_surface
from snaplin.models.commands import (
    AddAnnotationCommand,
    DeleteAnnotationCommand,
    MoveAnnotationCommand,
    SetCropCommand,
    UndoStack,
)
from snaplin.models.frame import CaptureFrame, Rect
from snaplin.models.scene import Annotation, Scene, Stroke


@dataclass
class ToolStyle:
    tool: str = "arrow"  # select | arrow | line | shape | callout | text | highlight | blur | pen | step | stamp | magnify | crop
    stroke_color: str = "#E01B24FF"
    fill_color: Optional[str] = "#E01B24FF"
    text_color: str = "#FFFFFFFF"
    stroke_width: float = 4.0
    dash: str = "solid"
    variant: str = "barbed"
    font_family: str = "Sans"
    font_size: float = 18.0
    block_px: int = 12
    stamp_id: str = "check"
    step_sequence: str = "numeric"
    shadow: bool = True


def widget_to_scene_coords(
    wx: float,
    wy: float,
    widget_w: float,
    widget_h: float,
    canvas_ox: int,
    canvas_oy: int,
    canvas_w: int,
    canvas_h: int,
    zoom: float,
) -> tuple[float, float]:
    """Pure coordinate transform from GTK widget pointer coordinates to Scene source pixels."""
    draw_w = canvas_w * zoom
    draw_h = canvas_h * zoom
    pad_x = max(0.0, (widget_w - draw_w) / 2.0)
    pad_y = max(0.0, (widget_h - draw_h) / 2.0)
    sx = (wx - pad_x) / zoom + canvas_ox
    sy = (wy - pad_y) / zoom + canvas_oy
    return (sx, sy)


class EditorCanvas(Gtk.DrawingArea):
    """Interactive vector annotation canvas rendered via Cairo/PangoCairo."""

    def __init__(
        self,
        on_scene_changed: Callable[[], None],
        on_selection_changed: Callable[[Optional[int]], None],
        on_request_text: Callable[[Annotation], None],
        on_context_menu: Optional[Callable[[float, float], None]] = None,
    ) -> None:
        super().__init__()
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_focusable(True)
        self.set_draw_func(self._on_draw)

        self._on_scene_changed = on_scene_changed
        self._on_selection_changed = on_selection_changed
        self._on_request_text = on_request_text
        self._on_context_menu = on_context_menu

        self.frame: Optional[CaptureFrame] = None
        self.scene: Scene = Scene()
        self.undo_stack: UndoStack = UndoStack()
        self.style: ToolStyle = ToolStyle()
        self.zoom: float = 1.0
        self.selected_id: Optional[int] = None

        self._canvas_bounds = (0, 0, 1, 1)
        self._dragging = False
        self._drag_start_scene = (0.0, 0.0)
        self._drag_last_scene = (0.0, 0.0)
        self._preview_ann: Optional[Annotation] = None
        self._crop_preview: Optional[Rect] = None
        self._move_accum = (0.0, 0.0)

        drag = Gtk.GestureDrag()
        drag.set_button(1)
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.add_controller(drag)

        rclick = Gtk.GestureClick()
        rclick.set_button(3)
        rclick.connect("pressed", self._on_right_click)
        self.add_controller(rclick)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key)

    def _on_right_click(self, _gesture, _n_press: int, x: float, y: float) -> None:
        if self.frame is None:
            return
        self.grab_focus()
        if self._on_context_menu is not None:
            self._on_context_menu(x, y)

    def load_document(self, frame: CaptureFrame, scene: Scene) -> None:
        self.frame = frame
        self.scene = scene
        self.undo_stack.clear()
        self.selected_id = None
        self._preview_ann = None
        self._crop_preview = None
        self._update_size_request()
        self.queue_draw()

    def set_zoom(self, zoom: float) -> None:
        self.zoom = max(0.15, min(6.0, zoom))
        self._update_size_request()
        self.queue_draw()

    def fit_to_viewport(self, vp_w: int, vp_h: int) -> None:
        if self.frame is None or vp_w <= 20 or vp_h <= 20:
            return
        _, _, tw, th = self._canvas_bounds
        if tw <= 1 or th <= 1:
            tw, th = self.frame.width, self.frame.height
        scale = min((vp_w - 32) / tw, (vp_h - 32) / th, 1.0)
        self.set_zoom(max(0.15, scale))

    def _update_size_request(self) -> None:
        if self.frame is None:
            self.set_content_width(400)
            self.set_content_height(300)
            return
        _, _, tw, th = self.scene.compute_canvas_bounds(self.frame.width, self.frame.height)
        self.set_content_width(int(tw * self.zoom) + 32)
        self.set_content_height(int(th * self.zoom) + 32)

    def _to_scene(self, wx: float, wy: float) -> tuple[float, float]:
        ox, oy, tw, th = self._canvas_bounds
        return widget_to_scene_coords(
            wx, wy, self.get_width(), self.get_height(), ox, oy, tw, th, self.zoom
        )

    def _make_annotation(self, kind: str, sx: float, sy: float) -> Annotation:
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

        return Annotation(
            id=self.scene.allocate_id(),
            kind=kind,
            x=sx,
            y=sy,
            x2=sx,
            y2=sy,
            points=[[sx, sy]] if kind == "pen" else [],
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
        )

    def _on_drag_begin(self, _gesture, x: float, y: float) -> None:
        if self.frame is None:
            return
        self.grab_focus()
        sx, sy = self._to_scene(x, y)
        self._dragging = True
        self._drag_start_scene = (sx, sy)
        self._drag_last_scene = (sx, sy)
        self._move_accum = (0.0, 0.0)

        tool = self.style.tool
        if tool == "select":
            hit = self.scene.hit_test(sx, sy, tolerance=10.0 / self.zoom)
            self.selected_id = hit
            self._on_selection_changed(hit)
            self.queue_draw()
        elif tool == "crop":
            self._crop_preview = Rect(int(sx), int(sy), 0, 0)
            self.queue_draw()
        elif tool in ("step", "stamp"):
            ann = self._make_annotation(tool, sx, sy)
            self.undo_stack.push(AddAnnotationCommand(ann), self.scene)
            self.selected_id = ann.id
            self._dragging = False
            self._on_selection_changed(ann.id)
            self._on_scene_changed()
            self._update_size_request()
            self.queue_draw()
        else:
            self._preview_ann = self._make_annotation(tool, sx, sy)
            self.queue_draw()

    def _on_drag_update(self, _gesture, ox: float, oy: float) -> None:
        if not self._dragging or self.frame is None:
            return
        sx = self._drag_start_scene[0] + ox / self.zoom
        sy = self._drag_start_scene[1] + oy / self.zoom
        dx = sx - self._drag_last_scene[0]
        dy = sy - self._drag_last_scene[1]
        self._drag_last_scene = (sx, sy)

        tool = self.style.tool
        if tool == "select" and self.selected_id is not None:
            self.scene.get(self.selected_id).translate(dx, dy)
            self._move_accum = (self._move_accum[0] + dx, self._move_accum[1] + dy)
            self.queue_draw()
        elif tool == "crop" and self._crop_preview is not None:
            self._crop_preview = Rect(
                int(round(self._drag_start_scene[0])),
                int(round(self._drag_start_scene[1])),
                int(round(sx - self._drag_start_scene[0])),
                int(round(sy - self._drag_start_scene[1])),
            ).normalized()
            self.queue_draw()
        elif self._preview_ann is not None:
            if self._preview_ann.kind == "pen":
                self._preview_ann.points.append([sx, sy])
            else:
                self._preview_ann.x2 = sx
                self._preview_ann.y2 = sy
                if self._preview_ann.kind == "callout":
                    self._preview_ann.tail_x = min(self._preview_ann.x, sx) + 18.0
                    self._preview_ann.tail_y = max(self._preview_ann.y, sy) + 28.0
            self.queue_draw()

    def _on_drag_end(self, _gesture, _ox: float, _oy: float) -> None:
        if not self._dragging or self.frame is None:
            return
        self._dragging = False
        tool = self.style.tool

        if tool == "select" and self.selected_id is not None:
            mdx, mdy = self._move_accum
            if abs(mdx) > 0.5 or abs(mdy) > 0.5:
                # Revert live drag offset, then apply cleanly via MoveAnnotationCommand for undo!
                self.scene.get(self.selected_id).translate(-mdx, -mdy)
                self.undo_stack.push(MoveAnnotationCommand(self.selected_id, mdx, mdy), self.scene)
                self._on_scene_changed()
                self._update_size_request()
        elif tool == "crop" and self._crop_preview is not None:
            c = self._crop_preview.normalized()
            self._crop_preview = None
            if c.width >= 8 and c.height >= 8:
                self.undo_stack.push(SetCropCommand(self.scene.crop, c), self.scene)
                self._on_scene_changed()
                self._update_size_request()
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
            self._update_size_request()
            if ann.kind in ("text", "callout"):
                self._on_request_text(self.scene.get(ann.id))
        self.queue_draw()

    def _on_key_pressed(self, _ctrl, keyval: int, _keycode: int, state) -> bool:
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and keyval in (Gdk.KEY_z, Gdk.KEY_Z):
            if self.undo_stack.undo(self.scene):
                self._on_scene_changed()
                self._update_size_request()
                self.queue_draw()
            return True
        if ctrl and keyval in (Gdk.KEY_y, Gdk.KEY_Y):
            if self.undo_stack.redo(self.scene):
                self._on_scene_changed()
                self._update_size_request()
                self.queue_draw()
            return True
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self.selected_id is not None:
            self.delete_selected()
            return True
        return False

    def delete_selected(self) -> None:
        if self.selected_id is None:
            return
        try:
            self.undo_stack.push(DeleteAnnotationCommand(self.selected_id), self.scene)
            self.selected_id = None
            self._on_selection_changed(None)
            self._on_scene_changed()
            self._update_size_request()
            self.queue_draw()
        except KeyError:
            self.selected_id = None

    def _on_draw(self, _area, cr: cairo.Context, width: int, height: int) -> None:
        # Subtle dark checkerboard backdrop
        cr.set_source_rgba(0.14, 0.15, 0.17, 1.0)
        cr.paint()

        if self.frame is None:
            return

        surf, bounds = render_scene_to_surface(
            self.frame,
            self.scene,
            selected_id=self.selected_id,
            preview_annotation=self._preview_ann,
        )
        self._canvas_bounds = bounds
        ox, oy, tw, th = bounds
        draw_w = tw * self.zoom
        draw_h = th * self.zoom
        pad_x = max(0.0, (width - draw_w) / 2.0)
        pad_y = max(0.0, (height - draw_h) / 2.0)

        # Draw checkerboard under transparent canvas
        cr.save()
        cr.rectangle(pad_x, pad_y, draw_w, draw_h)
        cr.clip()
        sq = 12
        for y in range(int(pad_y), int(pad_y + draw_h) + sq, sq):
            for x in range(int(pad_x), int(pad_x + draw_w) + sq, sq):
                even = ((x // sq) + (y // sq)) % 2 == 0
                cr.set_source_rgba(0.24, 0.25, 0.28, 1.0) if even else cr.set_source_rgba(0.19, 0.20, 0.22, 1.0)
                cr.rectangle(x, y, sq, sq)
                cr.fill()
        cr.restore()

        # Paint rendered scene
        cr.save()
        cr.translate(pad_x, pad_y)
        cr.scale(self.zoom, self.zoom)
        cr.set_source_surface(surf, 0, 0)
        cr.paint()

        # Crop preview box if active
        if self._crop_preview is not None:
            c = self._crop_preview
            cr.set_source_rgba(1.0, 0.72, 0.0, 0.95)
            cr.set_line_width(2.0 / self.zoom)
            cr.set_dash([6 / self.zoom, 4 / self.zoom])
            cr.rectangle(c.x - ox, c.y - oy, c.width, c.height)
            cr.stroke()
        cr.restore()
