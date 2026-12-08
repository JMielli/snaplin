"""Clean-room image effects (Border, Drop Shadow, Edge styles, Filters, Trim, Rotate)."""

from __future__ import annotations

import math
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from snaplin.models.scene import ImageEffects, hex_to_rgba_floats


def _auto_trim(img: Image.Image) -> Image.Image:
    if img.width <= 2 or img.height <= 2:
        return img
    bg = Image.new(img.mode, img.size, img.getpixel((0, 0)))
    diff = ImageChops.difference(img, bg)
    bbox = diff.getbbox()
    return img.crop(bbox) if bbox else img


def _apply_edge(img: Image.Image, style: str) -> Image.Image:
    if style == "none":
        return img
    w, h = img.size
    mask = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(mask)

    if style == "fade":
        margin = max(8, min(w, h) // 16)
        for i in range(margin):
            val = int(255 * (i / margin))
            draw.rectangle([i, i, w - 1 - i, h - 1 - i], outline=val)
    elif style in ("torn", "wave", "saw"):
        amp = max(4, min(12, min(w, h) // 30))
        period = max(10, amp * 2)
        # Carve deterministic decorative edge along bottom & right
        pts_bottom = [(0, h)]
        for x in range(0, w + 1, 2):
            if style == "wave":
                dy = int((math.sin(x * 2 * math.pi / period) * 0.5 + 0.5) * amp)
            elif style == "saw":
                dy = int(((x % period) / period) * amp)
            else:  # torn
                dy = int(((math.sin(x * 0.37) + math.cos(x * 0.79)) * 0.25 + 0.5) * amp)
            pts_bottom.append((x, h - dy))
        pts_bottom.append((w, h))
        draw.polygon(pts_bottom, fill=0)

    out = img.copy()
    alpha = out.getchannel("A")
    combined = ImageChops.darker(alpha, mask)
    out.putalpha(combined)
    return out


def apply_image_effects(img: Image.Image, effects: ImageEffects) -> Image.Image:
    """Apply configured non-destructive image effects to a copy of the base RGBA image."""
    out = img.convert("RGBA")

    if effects.rotate_deg:
        out = out.rotate(-effects.rotate_deg, expand=True)

    if effects.auto_trim:
        out = _auto_trim(out)

    if effects.filter_style == "grayscale":
        alpha = out.getchannel("A")
        out = ImageOps.grayscale(out.convert("RGB")).convert("RGBA")
        out.putalpha(alpha)
    elif effects.filter_style == "invert":
        alpha = out.getchannel("A")
        out = ImageOps.invert(out.convert("RGB")).convert("RGBA")
        out.putalpha(alpha)
    elif effects.filter_style == "soften":
        out = out.filter(ImageFilter.SMOOTH_MORE)
    elif effects.filter_style == "sharpen":
        out = out.filter(ImageFilter.SHARPEN)

    if effects.edge_style != "none":
        out = _apply_edge(out, effects.edge_style)

    if effects.border_width > 0:
        r, g, b, a = hex_to_rgba_floats(effects.border_color)
        rgba_col = (int(r * 255), int(g * 255), int(b * 255), int(a * 255))
        bw = int(effects.border_width)
        canvas = Image.new("RGBA", (out.width + bw * 2, out.height + bw * 2), rgba_col)
        canvas.alpha_composite(out, (bw, bw))
        out = canvas

    if effects.shadow_enabled:
        blur = max(1, int(effects.shadow_blur))
        ox = int(effects.shadow_offset_x)
        oy = int(effects.shadow_offset_y)
        pad = blur * 2 + max(abs(ox), abs(oy))
        cw = out.width + pad * 2
        ch = out.height + pad * 2
        alpha = out.getchannel("A")
        sh_alpha = alpha.point(lambda p: int(p * max(0.0, min(1.0, effects.shadow_opacity))))
        shadow = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        shadow_fg = Image.new("RGBA", out.size, (0, 0, 0, 255))
        shadow_fg.putalpha(sh_alpha)
        shadow.paste(shadow_fg, (pad + ox, pad + oy))
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=blur))
        shadow.alpha_composite(out, (pad, pad))
        out = shadow

    return out
