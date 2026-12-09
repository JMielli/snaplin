"""Unified Cairo + PangoCairo renderer shared identically by live canvas and 1:1 export."""

from __future__ import annotations

import math
from typing import Optional

import cairo
import gi
from PIL import Image, ImageFilter

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo

from snaplin.editor.effects import apply_image_effects
from snaplin.editor.stamps import draw_stamp
from snaplin.models.frame import CaptureFrame
from snaplin.models.scene import Annotation, Scene, hex_to_rgba_floats


def _set_dash(cr: cairo.Context, dash: str, width: float) -> None:
    if dash == "dash":
        cr.set_dash([width * 3.0, width * 2.0])
    elif dash == "dot":
        cr.set_dash([width * 0.8, width * 2.0])
    else:
        cr.set_dash([])


def _rounded_rect_path(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    r = max(0.0, min(r, min(w, h) / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _pil_to_cairo_surface(img: Image.Image) -> cairo.ImageSurface:
    rgba = img.convert("RGBA")
    premul = bytearray(rgba.tobytes("raw", "BGRa"))
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, rgba.width)
    if stride != rgba.width * 4:
        padded = bytearray(stride * rgba.height)
        rb = rgba.width * 4
        for y in range(rgba.height):
            padded[y * stride : y * stride + rb] = premul[y * rb : (y + 1) * rb]
        premul = padded
    return cairo.ImageSurface.create_for_data(premul, cairo.FORMAT_ARGB32, rgba.width, rgba.height, stride)


def _cairo_surface_to_pil(surface: cairo.ImageSurface) -> Image.Image:
    surface.flush()
    w, h = surface.get_width(), surface.get_height()
    stride = surface.get_stride()
    raw = bytes(surface.get_data())
    # Cairo ARGB32 on little-endian is premultiplied BGRA ('BGRa' in Pillow)
    return Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRa", stride, 1).copy()


def _draw_pango_text(
    cr: cairo.Context,
    text: str,
    x: float,
    y: float,
    max_width: Optional[float],
    font_family: str,
    font_size: float,
    color_hex: str,
    halign: str = "left",
    bold: bool = False,
) -> tuple[float, float]:
    layout = PangoCairo.create_layout(cr)
    weight = "Bold" if bold else ""
    desc = Pango.FontDescription.from_string(f"{font_family} {weight} {int(round(font_size))}px")
    layout.set_font_description(desc)
    layout.set_text(text, -1)
    if max_width is not None and max_width > 10:
        layout.set_width(int(max_width * Pango.SCALE))
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
    align_map = {
        "left": Pango.Alignment.LEFT,
        "center": Pango.Alignment.CENTER,
        "right": Pango.Alignment.RIGHT,
    }
    layout.set_alignment(align_map.get(halign, Pango.Alignment.LEFT))
    r, g, b, a = hex_to_rgba_floats(color_hex)
    cr.save()
    cr.set_source_rgba(r, g, b, a)
    cr.move_to(x, y)
    PangoCairo.show_layout(cr, layout)
    cr.restore()
    pw, ph = layout.get_pixel_size()
    return float(pw), float(ph)


def _draw_arrow(cr: cairo.Context, ann: Annotation) -> None:
    x1, y1, x2, y2 = ann.x, ann.y, ann.x2, ann.y2
    angle = math.atan2(y2 - y1, x2 - x1)
    head_len = max(12.0, ann.stroke.width * 3.8)
    head_ang = math.radians(28)

    r, g, b, a = hex_to_rgba_floats(ann.stroke.color)
    cr.save()
    if ann.shadow:
        cr.save()
        cr.translate(2.0, 3.0)
        cr.set_source_rgba(0, 0, 0, 0.30 * a)
        cr.set_line_width(ann.stroke.width)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.move_to(x1, y1)
        cr.line_to(x2, y2)
        cr.stroke()
        cr.restore()

    cr.set_source_rgba(r, g, b, a)
    cr.set_line_width(ann.stroke.width)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    _set_dash(cr, ann.stroke.dash, ann.stroke.width)

    # Shorten shaft slightly so it meets arrowhead cleanly
    shaft_end_x = x2 - math.cos(angle) * (head_len * 0.55)
    shaft_end_y = y2 - math.sin(angle) * (head_len * 0.55)
    cr.move_to(x1, y1)
    cr.line_to(shaft_end_x if ann.variant != "line" else x2, shaft_end_y if ann.variant != "line" else y2)
    cr.stroke()
    cr.set_dash([])

    p1x = x2 - head_len * math.cos(angle - head_ang)
    p1y = y2 - head_len * math.sin(angle - head_ang)
    p2x = x2 - head_len * math.cos(angle + head_ang)
    p2y = y2 - head_len * math.sin(angle + head_ang)

    if ann.variant == "line":
        cr.move_to(p1x, p1y)
        cr.line_to(x2, y2)
        cr.line_to(p2x, p2y)
        cr.stroke()
    else:
        cr.move_to(x2, y2)
        cr.line_to(p1x, p1y)
        if ann.variant != "equilateral":
            # Barbed notch
            nx = x2 - head_len * 0.65 * math.cos(angle)
            ny = y2 - head_len * 0.65 * math.sin(angle)
            cr.line_to(nx, ny)
        cr.line_to(p2x, p2y)
        cr.close_path()
        cr.fill()
    cr.restore()


def _draw_callout(cr: cairo.Context, ann: Annotation) -> None:
    x = min(ann.x, ann.x2)
    y = min(ann.y, ann.y2)
    w = max(40.0, abs(ann.x2 - ann.x))
    h = max(32.0, abs(ann.y2 - ann.y))
    tx = ann.tail_x if ann.tail_x is not None else x + w * 0.25
    ty = ann.tail_y if ann.tail_y is not None else y + h + 28.0

    fill_col = ann.fill or "#E01B24FF"
    fr, fg, fb, fa = hex_to_rgba_floats(fill_col)
    sr, sg, sb, sa = hex_to_rgba_floats(ann.stroke.color)

    cx, cy = x + w / 2.0, y + h / 2.0
    ang = math.atan2(ty - cy, tx - cx)
    perp = ang + math.pi / 2.0
    base_half = min(16.0, min(w, h) * 0.22)
    bx1 = cx + math.cos(perp) * base_half
    by1 = cy + math.sin(perp) * base_half
    bx2 = cx - math.cos(perp) * base_half
    by2 = cy - math.sin(perp) * base_half

    cr.save()
    if ann.shadow:
        cr.save()
        cr.translate(3.0, 4.0)
        cr.set_source_rgba(0, 0, 0, 0.30)
        _rounded_rect_path(cr, x, y, w, h, 10.0)
        cr.fill()
        cr.move_to(bx1, by1)
        cr.line_to(tx, ty)
        cr.line_to(bx2, by2)
        cr.close_path()
        cr.fill()
        cr.restore()

    # Tail + rounded body
    cr.set_source_rgba(fr, fg, fb, fa)
    cr.move_to(bx1, by1)
    cr.line_to(tx, ty)
    cr.line_to(bx2, by2)
    cr.close_path()
    cr.fill()

    if ann.variant == "oval_speech":
        cr.save()
        cr.translate(cx, cy)
        cr.scale(w / 2.0, h / 2.0)
        cr.arc(0, 0, 1.0, 0, math.tau)
        cr.restore()
    else:
        _rounded_rect_path(cr, x, y, w, h, 10.0)
    cr.set_source_rgba(fr, fg, fb, fa)
    cr.fill_preserve()
    if ann.stroke.width > 0:
        cr.set_source_rgba(sr, sg, sb, sa)
        cr.set_line_width(ann.stroke.width)
        cr.stroke()
    else:
        cr.new_path()

    if ann.text:
        pad = 10.0
        _draw_pango_text(
            cr,
            ann.text,
            x + pad,
            y + pad,
            max(16.0, w - pad * 2),
            ann.font_family,
            ann.font_size,
            ann.text_color,
            halign=ann.halign,
            bold=True,
        )
    cr.restore()


def _draw_blur(cr: cairo.Context, ann: Annotation, base_pil: Image.Image) -> None:
    x = int(round(min(ann.x, ann.x2)))
    y = int(round(min(ann.y, ann.y2)))
    w = int(round(abs(ann.x2 - ann.x)))
    h = int(round(abs(ann.y2 - ann.y)))
    if w <= 1 or h <= 1:
        return

    if ann.variant == "solid":
        r, g, b, a = hex_to_rgba_floats(ann.fill or "#111111FF")
        cr.save()
        cr.set_source_rgba(r, g, b, a)
        cr.rectangle(x, y, w, h)
        cr.fill()
        cr.restore()
        return

    # Clip to base image bounds
    x1 = max(0, min(base_pil.width, x))
    y1 = max(0, min(base_pil.height, y))
    x2 = max(x1, min(base_pil.width, x + w))
    y2 = max(y1, min(base_pil.height, y + h))
    if x2 - x1 <= 0 or y2 - y1 <= 0:
        return

    patch = base_pil.crop((x1, y1, x2, y2))
    if ann.variant == "smooth":
        radius = max(2, ann.block_px // 2)
        processed = patch.filter(ImageFilter.GaussianBlur(radius=radius))
    else:
        blk = max(3, int(ann.block_px))
        sw = max(1, (x2 - x1) // blk)
        sh = max(1, (y2 - y1) // blk)
        processed = patch.resize((sw, sh), Image.Resampling.BOX).resize(
            (x2 - x1, y2 - y1), Image.Resampling.NEAREST
        )

    surf = _pil_to_cairo_surface(processed)
    cr.save()
    cr.set_source_surface(surf, x1, y1)
    cr.rectangle(x1, y1, x2 - x1, y2 - y1)
    cr.fill()
    cr.restore()


def _draw_magnify(cr: cairo.Context, ann: Annotation, base_pil: Image.Image) -> None:
    x = min(ann.x, ann.x2)
    y = min(ann.y, ann.y2)
    w = max(24.0, abs(ann.x2 - ann.x))
    h = max(24.0, abs(ann.y2 - ann.y))
    zoom = max(1.2, ann.zoom_factor)
    cx, cy = x + w / 2.0, y + h / 2.0
    sw = max(4, int(round(w / zoom)))
    sh = max(4, int(round(h / zoom)))
    sx1 = max(0, min(base_pil.width - 1, int(round(cx - sw / 2.0))))
    sy1 = max(0, min(base_pil.height - 1, int(round(cy - sh / 2.0))))
    sx2 = max(sx1 + 1, min(base_pil.width, sx1 + sw))
    sy2 = max(sy1 + 1, min(base_pil.height, sy1 + sh))

    patch = base_pil.crop((sx1, sy1, sx2, sy2)).resize(
        (int(round(w)), int(round(h))), Image.Resampling.BICUBIC
    )
    surf = _pil_to_cairo_surface(patch)
    cr.save()
    _rounded_rect_path(cr, x, y, w, h, 8.0)
    cr.clip_preserve()
    cr.set_source_surface(surf, x, y)
    cr.paint()
    sr, sg, sb, sa = hex_to_rgba_floats(ann.stroke.color)
    cr.set_source_rgba(sr, sg, sb, sa)
    cr.set_line_width(max(2.0, ann.stroke.width))
    cr.stroke()
    cr.restore()


def draw_annotation(cr: cairo.Context, ann: Annotation, base_pil: Image.Image) -> None:
    kind = ann.kind
    if kind == "arrow":
        _draw_arrow(cr, ann)
    elif kind == "line":
        r, g, b, a = hex_to_rgba_floats(ann.stroke.color)
        cr.save()
        cr.set_source_rgba(r, g, b, a)
        cr.set_line_width(ann.stroke.width)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        _set_dash(cr, ann.stroke.dash, ann.stroke.width)
        cr.move_to(ann.x, ann.y)
        cr.line_to(ann.x2, ann.y2)
        cr.stroke()
        cr.restore()
    elif kind == "shape":
        x, y = min(ann.x, ann.x2), min(ann.y, ann.y2)
        w, h = max(4.0, abs(ann.x2 - ann.x)), max(4.0, abs(ann.y2 - ann.y))
        cr.save()
        if ann.variant == "ellipse":
            cr.save()
            cr.translate(x + w / 2.0, y + h / 2.0)
            cr.scale(w / 2.0, h / 2.0)
            cr.arc(0, 0, 1.0, 0, math.tau)
            cr.restore()
        elif ann.variant == "rounded":
            _rounded_rect_path(cr, x, y, w, h, 12.0)
        else:
            cr.rectangle(x, y, w, h)
        if ann.fill:
            fr, fg, fb, fa = hex_to_rgba_floats(ann.fill)
            cr.set_source_rgba(fr, fg, fb, fa)
            cr.fill_preserve()
        sr, sg, sb, sa = hex_to_rgba_floats(ann.stroke.color)
        cr.set_source_rgba(sr, sg, sb, sa)
        cr.set_line_width(ann.stroke.width)
        _set_dash(cr, ann.stroke.dash, ann.stroke.width)
        cr.stroke()
        cr.restore()
    elif kind == "callout":
        _draw_callout(cr, ann)
    elif kind == "text":
        if ann.fill:
            x1, y1, x2, y2 = ann.bounding_box()
            fr, fg, fb, fa = hex_to_rgba_floats(ann.fill)
            cr.save()
            cr.set_source_rgba(fr, fg, fb, fa)
            _rounded_rect_path(cr, x1, y1, x2 - x1, y2 - y1, 6.0)
            cr.fill()
            cr.restore()
        max_w = (ann.x2 - ann.x) if ann.x2 > ann.x + 20 else None
        _draw_pango_text(
            cr,
            ann.text or "Texto",
            ann.x + 4,
            ann.y + 4,
            max_w,
            ann.font_family,
            ann.font_size,
            ann.text_color,
            halign=ann.halign,
            bold=True,
        )
    elif kind == "highlight":
        x, y = min(ann.x, ann.x2), min(ann.y, ann.y2)
        w, h = max(4.0, abs(ann.x2 - ann.x)), max(4.0, abs(ann.y2 - ann.y))
        r, g, b, a = hex_to_rgba_floats(ann.fill or "#FFF00099")
        cr.save()
        cr.set_operator(cairo.OPERATOR_MULTIPLY)
        cr.set_source_rgba(r, g, b, a)
        cr.rectangle(x, y, w, h)
        cr.fill()
        cr.restore()
    elif kind == "blur":
        _draw_blur(cr, ann, base_pil)
    elif kind == "pen":
        if len(ann.points) >= 2:
            r, g, b, a = hex_to_rgba_floats(ann.stroke.color)
            cr.save()
            cr.set_source_rgba(r, g, b, a)
            cr.set_line_width(ann.stroke.width)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.move_to(ann.points[0][0], ann.points[0][1])
            for pt in ann.points[1:]:
                cr.line_to(pt[0], pt[1])
            cr.stroke()
            cr.restore()
    elif kind == "step":
        rad = max(14.0, ann.font_size * 0.95)
        fr, fg, fb, fa = hex_to_rgba_floats(ann.fill or "#E01B24FF")
        cr.save()
        if ann.shadow:
            cr.set_source_rgba(0, 0, 0, 0.32)
            if ann.variant == "square":
                _rounded_rect_path(cr, ann.x - rad + 2, ann.y - rad + 3, rad * 2, rad * 2, 6.0)
            else:
                cr.arc(ann.x + 2, ann.y + 3, rad, 0, math.tau)
            cr.fill()
        cr.set_source_rgba(fr, fg, fb, fa)
        if ann.variant == "square":
            _rounded_rect_path(cr, ann.x - rad, ann.y - rad, rad * 2, rad * 2, 6.0)
        else:
            cr.arc(ann.x, ann.y, rad, 0, math.tau)
        cr.fill_preserve()
        sr, sg, sb, sa = hex_to_rgba_floats(ann.stroke.color)
        cr.set_source_rgba(sr, sg, sb, sa)
        cr.set_line_width(2.0)
        cr.stroke()

        label = ann.text or "1"
        layout = PangoCairo.create_layout(cr)
        desc = Pango.FontDescription.from_string(f"{ann.font_family} Bold {int(round(ann.font_size))}px")
        layout.set_font_description(desc)
        layout.set_text(label, -1)
        pw, ph = layout.get_pixel_size()
        tr, tg, tb, ta = hex_to_rgba_floats(ann.text_color)
        cr.set_source_rgba(tr, tg, tb, ta)
        cr.move_to(ann.x - pw / 2.0, ann.y - ph / 2.0)
        PangoCairo.show_layout(cr, layout)
        cr.restore()
    elif kind == "stamp":
        draw_stamp(cr, ann.asset_id or "check", ann.x, ann.y, scale=ann.scale)
    elif kind == "magnify":
        _draw_magnify(cr, ann, base_pil)


def prepare_base_image(frame: CaptureFrame, scene: Scene) -> Image.Image:
    """Apply crop (if any) and image effects to produce the base PIL RGBA image."""
    pil = frame.to_pil()
    if scene.crop is not None:
        c = scene.crop.clamped(pil.width, pil.height)
        if not c.is_empty():
            pil = pil.crop((c.x, c.y, c.x + c.width, c.y + c.height))
    return apply_image_effects(pil, scene.effects)


def _draw_selection_handles(cr: cairo.Context, ann: Annotation) -> None:
    x1, y1, x2, y2 = ann.bounding_box()
    cr.save()
    cr.set_source_rgba(0.16, 0.56, 1.0, 0.95)
    cr.set_line_width(1.8)
    cr.set_dash([5, 3])
    cr.rectangle(x1, y1, max(4.0, x2 - x1), max(4.0, y2 - y1))
    cr.stroke()
    cr.set_dash([])
    for hx, hy in ((x1, y1), (x2, y1), (x1, y2), (x2, y2)):
        cr.set_source_rgba(1, 1, 1, 1)
        cr.rectangle(hx - 4, hy - 4, 8, 8)
        cr.fill_preserve()
        cr.set_source_rgba(0.16, 0.56, 1.0, 1)
        cr.set_line_width(1.4)
        cr.stroke()
    cr.restore()


def render_annotations_overlay_to_surface(
    width: int,
    height: int,
    annotations: list[Annotation],
    *,
    base_pil: Optional[Image.Image] = None,
    selected_id: Optional[int] = None,
    preview_annotation: Optional[Annotation] = None,
) -> cairo.ImageSurface:
    """Render annotations onto a transparent ARGB32 surface at native (width, height) resolution."""
    w = max(1, int(width))
    h = max(1, int(height))
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    cr = cairo.Context(surface)
    effective_base = base_pil if base_pil is not None else Image.new("RGBA", (w, h), (0, 0, 0, 0))

    selected_ann: Optional[Annotation] = None
    for ann in annotations:
        draw_annotation(cr, ann, effective_base)
        if selected_id is not None and ann.id == selected_id:
            selected_ann = ann
    if preview_annotation is not None:
        draw_annotation(cr, preview_annotation, effective_base)
    if selected_ann is not None:
        _draw_selection_handles(cr, selected_ann)
    return surface


def render_annotations_overlay_to_pil(
    width: int,
    height: int,
    annotations: list[Annotation],
    *,
    base_pil: Optional[Image.Image] = None,
    selected_id: Optional[int] = None,
    preview_annotation: Optional[Annotation] = None,
) -> Image.Image:
    """Render annotations onto a transparent PIL RGBA image at native (width, height) resolution."""
    surface = render_annotations_overlay_to_surface(
        width,
        height,
        annotations,
        base_pil=base_pil,
        selected_id=selected_id,
        preview_annotation=preview_annotation,
    )
    return _cairo_surface_to_pil(surface)


def render_scene_to_surface(
    frame: CaptureFrame,
    scene: Scene,
    *,
    selected_id: Optional[int] = None,
    preview_annotation: Optional[Annotation] = None,
) -> tuple[cairo.ImageSurface, tuple[int, int, int, int]]:
    """Render base image + all annotations to a Cairo ImageSurface at 1:1 source resolution."""
    base_pil = prepare_base_image(frame, scene)
    ox, oy, tw, th = scene.compute_canvas_bounds(base_pil.width, base_pil.height)

    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, tw, th)
    cr = cairo.Context(surface)
    cr.translate(-ox, -oy)

    base_surf = _pil_to_cairo_surface(base_pil)
    cr.set_source_surface(base_surf, 0, 0)
    cr.paint()

    for ann in scene.annotations:
        draw_annotation(cr, ann, base_pil)
    if preview_annotation is not None:
        draw_annotation(cr, preview_annotation, base_pil)

    if selected_id is not None:
        try:
            sel = scene.get(selected_id)
            _draw_selection_handles(cr, sel)
        except KeyError:
            pass

    return surface, (ox, oy, tw, th)


def render_scene_to_pil(frame: CaptureFrame, scene: Scene) -> Image.Image:
    surface, _ = render_scene_to_surface(frame, scene)
    return _cairo_surface_to_pil(surface)


def render_scene_to_pdf_bytes(frame: CaptureFrame, scene: Scene) -> bytes:
    """Render the scene directly into a single-page vector PDF (1 px = 0.75 pt at 96 DPI)."""
    import io

    base_pil = prepare_base_image(frame, scene)
    ox, oy, tw, th = scene.compute_canvas_bounds(base_pil.width, base_pil.height)
    scale = 0.75  # 72 pt / 96 px

    buf = io.BytesIO()
    pdf_surf = cairo.PDFSurface(buf, tw * scale, th * scale)
    cr = cairo.Context(pdf_surf)
    cr.scale(scale, scale)
    cr.translate(-ox, -oy)

    base_surf = _pil_to_cairo_surface(base_pil)
    cr.set_source_surface(base_surf, 0, 0)
    cr.paint()

    for ann in scene.annotations:
        draw_annotation(cr, ann, base_pil)

    pdf_surf.show_page()
    pdf_surf.finish()
    return buf.getvalue()
