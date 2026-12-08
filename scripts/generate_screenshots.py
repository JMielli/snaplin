#!/usr/bin/env python3
"""Generate crisp, deterministic SnapLin product screenshots for README.md."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import cairo
import gi
from PIL import Image

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Pango, PangoCairo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from snaplin import __version__  # noqa: E402
from snaplin.branding import APP_ICON_SVG  # noqa: E402
from snaplin.editor.renderer import render_scene_to_pil  # noqa: E402
from snaplin.models.frame import CaptureFrame, Rect  # noqa: E402
from snaplin.models.scene import Annotation, ImageEffects, Scene, Stroke  # noqa: E402

OUT_DIR = ROOT / "docs" / "screenshots"


def rounded_rect(cr: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    r = min(r, w / 2.0, h / 2.0)
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def draw_text(
    cr: cairo.Context,
    text: str,
    x: float,
    y: float,
    *,
    size: float = 13.0,
    weight: str = "Normal",
    color: tuple[float, float, float, float] = (0.94, 0.96, 0.98, 1.0),
    family: str = "Sans",
    max_width: float | None = None,
    align: str = "left",
) -> tuple[float, float]:
    layout = PangoCairo.create_layout(cr)
    font = Pango.FontDescription(f"{family} {weight} {size}")
    layout.set_font_description(font)
    if max_width is not None:
        layout.set_width(int(max_width * Pango.SCALE))
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
    if align == "center":
        layout.set_alignment(Pango.Alignment.CENTER)
    elif align == "right":
        layout.set_alignment(Pango.Alignment.RIGHT)
    layout.set_text(text, -1)
    cr.save()
    cr.set_source_rgba(*color)
    cr.move_to(x, y)
    PangoCairo.show_layout(cr, layout)
    cr.restore()
    pw, ph = layout.get_pixel_size()
    return float(pw), float(ph)


def svg_to_cairo_surface(svg_path: Path, size: int) -> cairo.ImageSurface:
    pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(svg_path), size, size, True)
    if not pb.get_has_alpha():
        pb = pb.add_alpha(False, 0, 0, 0)
    w, h = pb.get_width(), pb.get_height()
    stride = pb.get_rowstride()
    raw = pb.get_pixels()
    rows = bytearray()
    for r in range(h):
        rows.extend(raw[r * stride : r * stride + w * 4])
    pil = Image.frombytes("RGBA", (w, h), bytes(rows))
    r_ch, g_ch, b_ch, a_ch = pil.split()
    bgra = Image.merge("RGBA", (b_ch, g_ch, r_ch, a_ch)).tobytes()
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    buf = surf.get_data()
    # Premultiply alpha for Cairo ARGB32
    pre = bytearray(len(bgra))
    for i in range(0, len(bgra), 4):
        a = bgra[i + 3] / 255.0
        pre[i] = int(bgra[i] * a)
        pre[i + 1] = int(bgra[i + 1] * a)
        pre[i + 2] = int(bgra[i + 2] * a)
        pre[i + 3] = bgra[i + 3]
    buf[: len(pre)] = pre
    surf.mark_dirty()
    return surf


def pil_to_cairo_surface(img: Image.Image) -> cairo.ImageSurface:
    rgba = img.convert("RGBA")
    r_ch, g_ch, b_ch, a_ch = rgba.split()
    bgra = Image.merge("RGBA", (b_ch, g_ch, r_ch, a_ch)).tobytes()
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, rgba.width, rgba.height)
    pre = bytearray(len(bgra))
    for i in range(0, len(bgra), 4):
        a = bgra[i + 3] / 255.0
        pre[i] = int(bgra[i] * a)
        pre[i + 1] = int(bgra[i + 1] * a)
        pre[i + 2] = int(bgra[i + 2] * a)
        pre[i + 3] = bgra[i + 3]
    buf = surf.get_data()
    buf[: len(pre)] = pre
    surf.mark_dirty()
    return surf


def draw_backdrop(cr: cairo.Context, w: int, h: int) -> None:
    pat = cairo.LinearGradient(0, 0, w, h)
    pat.add_color_stop_rgba(0, 0.04, 0.07, 0.13, 1.0)
    pat.add_color_stop_rgba(0.55, 0.07, 0.11, 0.19, 1.0)
    pat.add_color_stop_rgba(1, 0.05, 0.09, 0.16, 1.0)
    cr.set_source(pat)
    cr.rectangle(0, 0, w, h)
    cr.fill()

    # Subtle ambient glow accents matching SnapLin palette
    g1 = cairo.RadialGradient(w * 0.15, h * 0.18, 10, w * 0.15, h * 0.18, w * 0.45)
    g1.add_color_stop_rgba(0, 0.94, 0.27, 0.22, 0.16)
    g1.add_color_stop_rgba(1, 0.94, 0.27, 0.22, 0.0)
    cr.set_source(g1)
    cr.rectangle(0, 0, w, h)
    cr.fill()

    g2 = cairo.RadialGradient(w * 0.85, h * 0.82, 10, w * 0.85, h * 0.82, w * 0.48)
    g2.add_color_stop_rgba(0, 0.02, 0.71, 0.83, 0.16)
    g2.add_color_stop_rgba(1, 0.02, 0.71, 0.83, 0.0)
    cr.set_source(g2)
    cr.rectangle(0, 0, w, h)
    cr.fill()


def draw_window_shell(cr: cairo.Context, x: float, y: float, w: float, h: float, radius: float = 14.0) -> None:
    # Soft drop shadow
    for i in range(6, 0, -1):
        rounded_rect(cr, x - i * 1.4, y - i * 0.8 + 6, w + i * 2.8, h + i * 2.2, radius + i)
        cr.set_source_rgba(0, 0, 0, 0.09)
        cr.fill()

    rounded_rect(cr, x, y, w, h, radius)
    cr.set_source_rgba(0.14, 0.14, 0.16, 1.0)
    cr.fill_preserve()
    cr.set_source_rgba(0.27, 0.29, 0.34, 0.9)
    cr.set_line_width(1.4)
    cr.stroke()


def draw_window_controls(cr: cairo.Context, right_x: float, cy: float) -> None:
    for idx, col in enumerate(((0.35, 0.37, 0.41, 0.9), (0.35, 0.37, 0.41, 0.9), (0.85, 0.25, 0.25, 0.9))):
        cx = right_x - (2 - idx) * 20
        cr.set_source_rgba(*col)
        cr.arc(cx, cy, 6.2, 0, math.tau)
        cr.fill()


def draw_gear_icon(cr: cairo.Context, cx: float, cy: float, r: float = 7.0) -> None:
    cr.save()
    cr.translate(cx, cy)
    cr.set_source_rgba(0.92, 0.94, 0.97, 0.95)
    for i in range(8):
        ang = i * math.pi / 4
        cr.save()
        cr.rotate(ang)
        rounded_rect(cr, -1.6, -r - 2.2, 3.2, 3.8, 0.8)
        cr.fill()
        cr.restore()
    cr.set_line_width(2.4)
    cr.arc(0, 0, r - 1.2, 0, math.tau)
    cr.stroke()
    cr.restore()


def draw_button(
    cr: cairo.Context,
    x: float,
    y: float,
    w: float,
    h: float,
    label: str,
    *,
    bg: tuple[float, float, float, float] = (0.22, 0.23, 0.27, 1.0),
    border: tuple[float, float, float, float] | None = (0.32, 0.34, 0.39, 0.9),
    fg: tuple[float, float, float, float] = (0.95, 0.96, 0.98, 1.0),
    font_size: float = 12.0,
    weight: str = "SemiBold",
    radius: float = 8.0,
    gradient: tuple[tuple[float, float, float, float], tuple[float, float, float, float]] | None = None,
) -> None:
    rounded_rect(cr, x, y, w, h, radius)
    if gradient is not None:
        pat = cairo.LinearGradient(x, y, x + w, y + h)
        pat.add_color_stop_rgba(0, *gradient[0])
        pat.add_color_stop_rgba(1, *gradient[1])
        cr.set_source(pat)
    else:
        cr.set_source_rgba(*bg)
    cr.fill()
    if border is not None:
        rounded_rect(cr, x, y, w, h, radius)
        cr.set_source_rgba(*border)
        cr.set_line_width(1.1)
        cr.stroke()
    pw, ph = draw_text(cr, label, x, y + (h - font_size * 1.4) / 2, size=font_size, weight=weight, color=(0, 0, 0, 0))
    draw_text(
        cr,
        label,
        x + (w - pw) / 2,
        y + (h - ph) / 2,
        size=font_size,
        weight=weight,
        color=fg,
    )


def draw_checkbox(cr: cairo.Context, x: float, y: float, label: str, checked: bool = True) -> None:
    rounded_rect(cr, x, y + 2, 18, 18, 4.5)
    if checked:
        cr.set_source_rgba(0.21, 0.52, 0.89, 1.0)
        cr.fill()
        cr.set_source_rgba(1, 1, 1, 1)
        cr.set_line_width(2.2)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.move_to(x + 4.5, y + 11.5)
        cr.line_to(x + 8.0, y + 15.0)
        cr.line_to(x + 13.8, y + 7.2)
        cr.stroke()
    else:
        cr.set_source_rgba(0.20, 0.22, 0.26, 1.0)
        cr.fill_preserve()
        cr.set_source_rgba(0.38, 0.41, 0.47, 1.0)
        cr.set_line_width(1.2)
        cr.stroke()
    draw_text(cr, label, x + 28, y + 1, size=12.5, color=(0.91, 0.93, 0.96, 1.0))


def draw_switch(cr: cairo.Context, x: float, y: float, active: bool = True) -> None:
    w, h = 44, 24
    rounded_rect(cr, x, y, w, h, h / 2)
    if active:
        cr.set_source_rgba(0.21, 0.52, 0.89, 1.0)
    else:
        cr.set_source_rgba(0.30, 0.32, 0.37, 1.0)
    cr.fill()
    kx = x + w - 12 if active else x + 12
    cr.set_source_rgba(1, 1, 1, 1)
    cr.arc(kx, y + h / 2, 9.0, 0, math.tau)
    cr.fill()


# ---------------------------------------------------------------------------
# 1. Capture Window Screenshot
# ---------------------------------------------------------------------------
def render_capture_window(path: Path) -> None:
    W, H = 1080, 680
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    cr = cairo.Context(surf)
    draw_backdrop(cr, W, H)

    wx, wy, ww, wh = 100, 62, 880, 556
    draw_window_shell(cr, wx, wy, ww, wh, 14)

    # HeaderBar
    rounded_rect(cr, wx, wy, ww, 56, 14)
    cr.set_source_rgba(0.18, 0.19, 0.22, 1.0)
    cr.fill()
    cr.rectangle(wx, wy + 40, ww, 16)
    cr.fill()
    cr.set_source_rgba(0.27, 0.29, 0.34, 0.9)
    cr.set_line_width(1.0)
    cr.move_to(wx, wy + 56)
    cr.line_to(wx + ww, wy + 56)
    cr.stroke()

    # Left Brand Mark + SnapLin + X11 pill (leaving generous space before Abrir Editor)
    icon = svg_to_cairo_surface(APP_ICON_SVG, 28)
    brand_x = wx + 18
    cr.set_source_surface(icon, brand_x, wy + 14)
    cr.paint()
    nw, _ = draw_text(cr, "SnapLin", brand_x + 36, wy + 16, size=15.0, weight="Bold")
    pill_x = brand_x + 36 + nw + 12
    rounded_rect(cr, pill_x, wy + 16, 40, 22, 11)
    cr.set_source_rgba(0.21, 0.52, 0.89, 0.22)
    cr.fill_preserve()
    cr.set_source_rgba(0.21, 0.52, 0.89, 0.55)
    cr.set_line_width(1.0)
    cr.stroke()
    draw_text(cr, "X11", pill_x + 8, wy + 19, size=10.5, weight="Bold", color=(0.86, 0.93, 1.0, 1.0))

    # Header right: Colored Abrir Editor + Gear Button + window controls
    draw_button(
        cr,
        wx + ww - 242,
        wy + 12,
        120,
        32,
        "Abrir Editor",
        gradient=((0.01, 0.52, 0.78, 1.0), (0.03, 0.57, 0.70, 1.0)),
        border=(0.13, 0.83, 0.93, 0.55),
        fg=(1.0, 1.0, 1.0, 1.0),
        font_size=11.5,
        weight="Bold",
    )
    draw_button(cr, wx + ww - 114, wy + 12, 34, 32, "", font_size=11.5)
    draw_gear_icon(cr, wx + ww - 97, wy + 28, 6.8)
    draw_window_controls(cr, wx + ww - 22, wy + 28)

    # Left panel: Mode buttons + Quick Profiles
    lx, ly, lw = wx + 22, wy + 76, 232
    modes = [
        ("✦ All-in-One", True),
        ("📷 Imagem", False),
        ("🎥 Vídeo", False),
    ]
    for i, (mlbl, active) in enumerate(modes):
        by = ly + i * 48
        if active:
            draw_button(
                cr, lx, by, lw, 40, mlbl,
                gradient=((0.94, 0.27, 0.22, 0.18), (0.02, 0.71, 0.83, 0.20)),
                border=(0.02, 0.71, 0.83, 0.75),
                font_size=13.0,
            )
        else:
            draw_button(cr, lx, by, lw, 40, mlbl, bg=(0.19, 0.20, 0.23, 1.0), border=(0.28, 0.30, 0.35, 0.6), font_size=13.0)

    cr.set_source_rgba(0.28, 0.30, 0.35, 0.8)
    cr.set_line_width(1.0)
    cr.move_to(lx, ly + 158)
    cr.line_to(lx + lw, ly + 158)
    cr.stroke()

    draw_text(cr, "Perfis rápidos", lx + 4, ly + 170, size=11.0, weight="SemiBold", color=(0.64, 0.68, 0.74, 1.0))
    profiles = [
        ("Região Inteligente", True),
        ("Janela Inteligente", False),
        ("Região com Atraso (3s)", False),
        ("Tela Cheia Rápida", False),
    ]
    for i, (p, active) in enumerate(profiles):
        py = ly + 196 + i * 42
        if active:
            draw_button(
                cr, lx, py, lw, 34, p,
                gradient=((0.01, 0.52, 0.78, 0.22), (0.02, 0.71, 0.83, 0.22)),
                border=(0.02, 0.71, 0.83, 0.60),
                font_size=12.0,
                weight="Bold",
                fg=(0.98, 0.99, 1.0, 1.0),
            )
        else:
            draw_button(
                cr, lx, py, lw, 34, p,
                bg=(0.17, 0.18, 0.20, 0.6),
                border=None,
                font_size=12.0,
                weight="Normal",
                fg=(0.86, 0.89, 0.93, 1.0),
            )

    # Splitter
    sx = lx + lw + 18
    cr.set_source_rgba(0.26, 0.28, 0.32, 0.9)
    cr.rectangle(sx, wy + 70, 4, wh - 92)
    cr.fill()

    # Right panel: Options & Capture CTA
    rx = sx + 24
    rw = wx + ww - rx - 28
    ry = wy + 82

    draw_text(cr, "Seleção:", rx, ry + 6, size=13.0, weight="SemiBold")
    draw_button(cr, rx + 210, ry, rw - 210, 36, "Região (Mira + Lupa)   ▾", font_size=12.0)

    draw_text(cr, "Atraso (segundos):", rx, ry + 60, size=13.0, weight="SemiBold")
    draw_button(cr, rx + rw - 130, ry + 54, 130, 34, "  −     0     +  ", font_size=12.5)

    draw_checkbox(cr, rx, ry + 114, "Incluir cursor do mouse", checked=True)
    draw_checkbox(cr, rx, ry + 150, "Abrir no Editor após captura", checked=True)
    draw_checkbox(cr, rx, ry + 186, "Copiar automaticamente para o Clipboard", checked=False)
    draw_checkbox(cr, rx, ry + 222, "Gravar microfone (modo Vídeo)", checked=True)

    # Big Coral-Orange SnapLin Capture Button
    draw_button(
        cr, rx, ry + 286, rw, 56, "●  Capturar",
        gradient=((0.94, 0.27, 0.22, 1.0), (1.0, 0.42, 0.17, 1.0)),
        border=None,
        font_size=16.5,
        weight="Bold",
        radius=10.0,
    )

    hint = "Atalho principal: Ctrl+Shift+S  •  CLI: snaplin --capture"
    hw, _ = draw_text(cr, hint, rx, ry + 358, size=11.0, color=(0, 0, 0, 0))
    draw_text(cr, hint, rx + (rw - hw) / 2, ry + 358, size=11.0, color=(0.64, 0.68, 0.75, 1.0))

    surf.write_to_png(str(path))


# ---------------------------------------------------------------------------
# 2. Editor Window Screenshot (uses REAL snaplin.editor.renderer!)
# ---------------------------------------------------------------------------
def _make_sample_capture_frame() -> CaptureFrame:
    w, h = 760, 440
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    cr = cairo.Context(surf)

    # Clean mock web/app card being annotated
    cr.set_source_rgba(0.96, 0.97, 0.99, 1.0)
    cr.rectangle(0, 0, w, h)
    cr.fill()

    # App header bar
    cr.set_source_rgba(0.09, 0.13, 0.22, 1.0)
    cr.rectangle(0, 0, w, 54)
    cr.fill()
    draw_text(cr, "Painel de Monitoramento — Produção", 22, 15, size=14.0, weight="Bold", color=(1, 1, 1, 1))
    draw_button(cr, w - 150, 12, 126, 30, "Exportar Relatório", bg=(0.02, 0.71, 0.83, 1.0), border=None, font_size=11.0, radius=6.0)

    # Metrics cards
    cards = [
        ("Usuários Ativos", "12.480", "+18,4%"),
        ("Latência Média", "34 ms", "-6 ms"),
        ("Token API (Ocultar)", "sk_live_984a22ff109c", "Ativo"),
    ]
    for i, (t, v, sub) in enumerate(cards):
        cx = 22 + i * 242
        rounded_rect(cr, cx, 78, 226, 108, 10)
        cr.set_source_rgba(1, 1, 1, 1)
        cr.fill_preserve()
        cr.set_source_rgba(0.84, 0.87, 0.92, 1.0)
        cr.set_line_width(1.2)
        cr.stroke()
        draw_text(cr, t, cx + 16, 92, size=11.5, color=(0.38, 0.42, 0.50, 1.0))
        draw_text(cr, v, cx + 16, 118, size=16.0 if i < 2 else 12.0, weight="Bold", color=(0.09, 0.13, 0.22, 1.0))
        draw_text(cr, sub, cx + 16, 152, size=11.0, weight="SemiBold", color=(0.08, 0.60, 0.38, 1.0))

    # Chart / Logs card
    rounded_rect(cr, 22, 208, w - 44, 206, 10)
    cr.set_source_rgba(1, 1, 1, 1)
    cr.fill_preserve()
    cr.set_source_rgba(0.84, 0.87, 0.92, 1.0)
    cr.stroke()
    draw_text(cr, "Tráfego por Região (Últimas 24h)", 38, 224, size=13.0, weight="Bold", color=(0.12, 0.16, 0.24, 1.0))
    bars = [0.45, 0.68, 0.85, 0.62, 0.92, 0.74, 0.81, 0.58]
    for i, frac in enumerate(bars):
        bx = 46 + i * 84
        bh = frac * 110
        rounded_rect(cr, bx, 384 - bh, 52, bh, 6)
        cr.set_source_rgba(0.11, 0.44, 0.85, 0.85 if i != 4 else 1.0)
        cr.fill()

    surf.flush()
    raw = bytes(surf.get_data())
    pil = Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRa", surf.get_stride(), 1).copy()
    return CaptureFrame.from_pil(pil, source_kind="demo")


def render_editor_window(path: Path) -> None:
    W, H = 1360, 860
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    cr = cairo.Context(surf)
    draw_backdrop(cr, W, H)

    wx, wy, ww, wh = 36, 28, W - 72, H - 56
    draw_window_shell(cr, wx, wy, ww, wh, 14)

    # HeaderBar
    rounded_rect(cr, wx, wy, ww, 54, 14)
    cr.set_source_rgba(0.18, 0.19, 0.22, 1.0)
    cr.fill()
    cr.rectangle(wx, wy + 38, ww, 16)
    cr.fill()
    cr.set_source_rgba(0.27, 0.29, 0.34, 0.9)
    cr.move_to(wx, wy + 54)
    cr.line_to(wx + ww, wy + 54)
    cr.stroke()

    draw_button(cr, wx + 14, wy + 11, 112, 32, "● Capturar", bg=(0.82, 0.16, 0.16, 1.0), border=None, font_size=12.0)

    # StackSwitcher (Editor | Biblioteca)
    sw_x = wx + ww / 2 - 110
    draw_button(cr, sw_x, wy + 11, 108, 32, "Editor", bg=(0.27, 0.29, 0.34, 1.0), font_size=12.0)
    draw_button(cr, sw_x + 112, wy + 11, 108, 32, "Biblioteca", bg=(0.18, 0.19, 0.22, 1.0), font_size=12.0)

    # Header right controls
    draw_button(cr, wx + ww - 472, wy + 11, 34, 32, "↶", font_size=13.0)
    draw_button(cr, wx + ww - 432, wy + 11, 34, 32, "↷", font_size=13.0)
    draw_button(cr, wx + ww - 392, wy + 11, 90, 32, "🗑 Excluir", bg=(0.45, 0.16, 0.18, 1.0), font_size=11.5)
    draw_button(cr, wx + ww - 296, wy + 11, 78, 32, "Copiar", bg=(0.21, 0.52, 0.89, 1.0), border=None, font_size=11.5)
    draw_button(cr, wx + ww - 212, wy + 11, 94, 32, "Exportar…", font_size=11.5)
    draw_button(cr, wx + ww - 112, wy + 11, 34, 32, "", font_size=11.5)
    draw_gear_icon(cr, wx + ww - 95, wy + 27, 6.5)
    draw_window_controls(cr, wx + ww - 22, wy + 27)

    # Tool Ribbon
    ry = wy + 62
    tools = [
        ("↖ Mover", False), ("↗ Seta", True), ("💬 Balão", False), ("T Texto", False),
        ("▢ Forma", False), ("╱ Linha", False), ("🖍 Destaque", False), ("▒ Desfoque", False),
        ("✎ Caneta", False), ("① Passo", False), ("★ Carimbo", False), ("🔍 Lupa", False), ("✂ Recortar", False),
    ]
    tx = wx + 12
    for tlbl, active in tools:
        pw, _ = draw_text(cr, tlbl, tx, ry, size=10.5, color=(0, 0, 0, 0))
        tw = pw + 18
        if tx + tw > wx + ww - 12:
            break
        draw_button(
            cr, tx, ry, tw, 32, tlbl,
            bg=(0.21, 0.52, 0.89, 0.25) if active else (0.19, 0.20, 0.23, 1.0),
            border=(0.21, 0.52, 0.89, 0.95) if active else (0.28, 0.30, 0.35, 0.5),
            font_size=10.5,
            radius=6.0,
        )
        tx += tw + 5

    cr.set_source_rgba(0.26, 0.28, 0.33, 0.8)
    cr.move_to(wx, ry + 40)
    cr.line_to(wx + ww, ry + 40)
    cr.stroke()

    # Canvas area + real SnapLin Scene rendering
    sidebar_w = 276
    tray_h = 104
    canvas_x, canvas_y = wx + 12, ry + 48
    canvas_w = ww - sidebar_w - 28
    canvas_h = wh - (ry - wy) - tray_h - 84

    cr.set_source_rgba(0.10, 0.11, 0.13, 1.0)
    cr.rectangle(canvas_x, canvas_y, canvas_w, canvas_h)
    cr.fill()

    frame = _make_sample_capture_frame()
    scene = Scene(effects=ImageEffects(shadow_enabled=True, border_width=2, border_color="#334155FF"))
    scene.annotations.extend([
        Annotation(id=scene.allocate_id(), kind="highlight", x=275, y=114, x2=385, y2=145, fill="#F5C211FF"),
        Annotation(id=scene.allocate_id(), kind="blur", x=516, y=114, x2=706, y2=145, variant="pixelate", block_px=9),
        Annotation(id=scene.allocate_id(), kind="arrow", x=470, y=56, x2=395, y2=114, stroke=Stroke("#E01B24FF", 5.0)),
        Annotation(
            id=scene.allocate_id(), kind="callout",
            x=445, y=195, x2=715, y2=265, tail_x=415, tail_y=282,
            text="Pico de tráfego validado!", fill="#1C71D8FF", text_color="#FFFFFFFF", font_size=16.0,
        ),
        Annotation(id=scene.allocate_id(), kind="step", x=396, y=318, text="1", fill="#E01B24FF"),
        Annotation(id=scene.allocate_id(), kind="step", x=516, y=172, text="2", fill="#FF7800FF"),
        Annotation(id=scene.allocate_id(), kind="stamp", x=686, y=355, asset_id="check"),
    ])
    rendered_pil = render_scene_to_pil(frame, scene)
    rendered_surf = pil_to_cairo_surface(rendered_pil)

    scale = min((canvas_w - 36) / rendered_pil.width, (canvas_h - 24) / rendered_pil.height)
    dw, dh = rendered_pil.width * scale, rendered_pil.height * scale
    dx = canvas_x + (canvas_w - dw) / 2
    dy = canvas_y + (canvas_h - dh) / 2
    cr.save()
    cr.translate(dx, dy)
    cr.scale(scale, scale)
    cr.set_source_surface(rendered_surf, 0, 0)
    cr.paint()
    cr.restore()

    # Right Sidebar (Quick Styles & Image Effects)
    sbx = wx + ww - sidebar_w - 6
    sby = ry + 48
    cr.set_source_rgba(0.16, 0.17, 0.19, 1.0)
    cr.rectangle(sbx, sby, sidebar_w, canvas_h + 26)
    cr.fill()
    cr.set_source_rgba(0.26, 0.28, 0.33, 0.9)
    cr.rectangle(sbx - 5, sby, 5, canvas_h + 26)
    cr.fill()

    draw_text(cr, "Estilos Rápidos (Cor)", sbx + 14, sby + 12, size=12.5, weight="Bold")
    swatches = [
        (0.88, 0.11, 0.14), (0.11, 0.44, 0.85), (0.18, 0.76, 0.49), (0.96, 0.76, 0.07),
        (1.0, 0.47, 0.0), (0.57, 0.25, 0.67), (1.0, 1.0, 1.0), (0.10, 0.10, 0.10),
    ]
    for i, (r, g, b) in enumerate(swatches):
        col = i % 4
        row = i // 4
        cx = sbx + 30 + col * 58
        cy = sby + 58 + row * 42
        cr.set_source_rgba(r, g, b, 1.0)
        cr.arc(cx, cy, 14, 0, math.tau)
        cr.fill_preserve()
        cr.set_source_rgba(0.45, 0.48, 0.55, 0.9)
        cr.set_line_width(1.6)
        cr.stroke()

    props = [("Espessura:", "4"), ("Fonte (px):", "18"), ("Estilo:", "barbed ▾"), ("Carimbo:", "✓ Aprovado ▾")]
    for i, (pl, pv) in enumerate(props):
        py = sby + 142 + i * 38
        draw_text(cr, pl, sbx + 14, py + 6, size=11.5)
        draw_button(cr, sbx + 128, py, 132, 28, pv, font_size=11.0, radius=6.0)

    draw_text(cr, "Efeitos de Imagem", sbx + 14, sby + 306, size=12.5, weight="Bold")
    draw_text(cr, "Borda (px):", sbx + 14, sby + 338, size=11.5)
    draw_button(cr, sbx + 150, sby + 332, 110, 28, "2", font_size=11.0, radius=6.0)
    draw_checkbox(cr, sbx + 14, sby + 370, "Sombra projetada", checked=True)
    draw_checkbox(cr, sbx + 14, sby + 398, "Auto-Trim (borda uniforme)", checked=False)
    draw_button(cr, sbx + 14, sby + 436, 152, 34, "Aplicar Efeitos", bg=(0.21, 0.52, 0.89, 1.0), border=None, font_size=11.5)
    draw_button(cr, sbx + 174, sby + 436, 86, 34, "↻ 90°", font_size=11.5)

    # Status bar
    st_y = canvas_y + canvas_h + 4
    draw_text(cr, "📷 Captura 2026-12-08 12-10-42  •  760 × 440 px", wx + 16, st_y + 4, size=11.0, color=(0.74, 0.78, 0.84, 1.0))
    draw_text(cr, "−   100%   Ajustar   +   94%", wx + ww - 480, st_y + 4, size=11.0, color=(0.74, 0.78, 0.84, 1.0))

    # Bottom Recent Tray
    ty = wx + 0  # unused
    tray_y = wy + wh - tray_h - 6
    cr.set_source_rgba(0.12, 0.13, 0.15, 1.0)
    cr.rectangle(wx + 2, tray_y, ww - 4, tray_h)
    cr.fill()
    cr.set_source_rgba(0.26, 0.28, 0.33, 0.9)
    cr.rectangle(wx + 2, tray_y - 4, ww - 4, 4)
    cr.fill()

    for i in range(5):
        tx0 = wx + 18 + i * 144
        rounded_rect(cr, tx0, tray_y + 12, 128, 80, 7)
        cr.set_source_rgba(0.20, 0.22, 0.26, 1.0)
        cr.fill_preserve()
        if i == 0:
            cr.set_source_rgba(0.21, 0.52, 0.89, 1.0)
            cr.set_line_width(2.2)
            cr.stroke()
            cr.save()
            rounded_rect(cr, tx0 + 4, tray_y + 16, 120, 72, 5)
            cr.clip()
            s2 = 120.0 / rendered_pil.width
            cr.translate(tx0 + 4, tray_y + 16)
            cr.scale(s2, s2)
            cr.set_source_surface(rendered_surf, 0, 0)
            cr.paint()
            cr.restore()
        else:
            cr.set_source_rgba(0.30, 0.32, 0.37, 0.8)
            cr.set_line_width(1.0)
            cr.stroke()
            lbl = "🎥 Vídeo MP4" if i == 2 else f"📷 Captura #{i + 1}"
            draw_text(cr, lbl, tx0 + 16, tray_y + 42, size=11.0, color=(0.75, 0.78, 0.84, 1.0))
        # Quick X button on corner
        cr.set_source_rgba(0.08, 0.09, 0.11, 0.9)
        cr.arc(tx0 + 118, tray_y + 20, 9.5, 0, math.tau)
        cr.fill()
        draw_text(cr, "✕", tx0 + 113, tray_y + 12, size=10.0, weight="Bold", color=(1, 1, 1, 1))

    surf.write_to_png(str(path))


# ---------------------------------------------------------------------------
# 3. Settings Window Screenshot
# ---------------------------------------------------------------------------
def render_settings_window(path: Path) -> None:
    W, H = 1080, 820
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    cr = cairo.Context(surf)
    draw_backdrop(cr, W, H)

    wx, wy, ww, wh = 90, 32, 900, 756
    draw_window_shell(cr, wx, wy, ww, wh, 14)

    # HeaderBar
    rounded_rect(cr, wx, wy, ww, 52, 14)
    cr.set_source_rgba(0.18, 0.19, 0.22, 1.0)
    cr.fill()
    cr.rectangle(wx, wy + 36, ww, 16)
    cr.fill()
    draw_text(cr, "Configurações — SnapLin", wx + ww / 2 - 98, wy + 15, size=14.0, weight="Bold")
    draw_window_controls(cr, wx + ww - 22, wy + 26)

    gx = wx + 48
    gw = ww - 96
    y = wy + 72

    # Brand card
    rounded_rect(cr, gx, y, gw, 78, 12)
    cr.set_source_rgba(0.19, 0.21, 0.26, 0.95)
    cr.fill_preserve()
    cr.set_source_rgba(0.28, 0.31, 0.38, 0.9)
    cr.set_line_width(1.2)
    cr.stroke()
    icon = svg_to_cairo_surface(APP_ICON_SVG, 48)
    cr.set_source_surface(icon, gx + 16, y + 15)
    cr.paint()
    bw_t, _ = draw_text(cr, "SnapLin", gx + 78, y + 15, size=16.0, weight="Bold")
    ver_x = gx + 78 + bw_t + 12
    rounded_rect(cr, ver_x, y + 17, 56, 22, 11)
    cr.set_source_rgba(0.02, 0.71, 0.83, 0.20)
    cr.fill_preserve()
    cr.set_source_rgba(0.02, 0.71, 0.83, 0.55)
    cr.stroke()
    draw_text(cr, f"v{__version__}", ver_x + 10, y + 20, size=10.5, weight="Bold", color=(0.75, 0.95, 1.0, 1.0))
    draw_text(cr, "Captura de Tela, Anotações Vetoriais e Gravação para Linux", gx + 78, y + 44, size=11.5, color=(0.68, 0.72, 0.78, 1.0))

    y += 96

    def draw_group(title: str, rows: list[tuple[str, str, str]], extra_header: str = "") -> float:
        nonlocal y
        draw_text(cr, title, gx + 4, y, size=13.0, weight="Bold")
        if extra_header:
            draw_text(cr, extra_header, gx + gw - 165, y + 1, size=11.0, weight="SemiBold", color=(0.35, 0.65, 0.98, 1.0))
        y += 26
        row_h = 54
        rounded_rect(cr, gx, y, gw, row_h * len(rows), 12)
        cr.set_source_rgba(0.18, 0.19, 0.22, 1.0)
        cr.fill_preserve()
        cr.set_source_rgba(0.28, 0.30, 0.35, 0.8)
        cr.set_line_width(1.0)
        cr.stroke()
        for idx, (rt, rs, kind) in enumerate(rows):
            ry = y + idx * row_h
            if idx > 0:
                cr.set_source_rgba(0.27, 0.29, 0.34, 0.7)
                cr.move_to(gx, ry)
                cr.line_to(gx + gw, ry)
                cr.stroke()
            draw_text(cr, rt, gx + 16, ry + 10, size=12.5, weight="SemiBold")
            draw_text(cr, rs, gx + 16, ry + 30, size=10.5, color=(0.62, 0.66, 0.73, 1.0))
            if kind == "switch_on":
                draw_switch(cr, gx + gw - 62, ry + 15, active=True)
            elif kind == "folder":
                draw_button(cr, gx + gw - 178, ry + 12, 86, 30, "Alterar…", font_size=11.0, radius=7.0)
                draw_button(cr, gx + gw - 84, ry + 12, 32, 30, "📂", font_size=11.0, radius=7.0)
                draw_button(cr, gx + gw - 46, ry + 12, 32, 30, "↺", font_size=12.0, radius=7.0)
            elif kind.startswith("combo:"):
                val = kind.split(":", 1)[1]
                draw_text(cr, f"{val}  ▾", gx + gw - 155, ry + 17, size=12.0, color=(0.82, 0.85, 0.90, 1.0))
            elif kind.startswith("key:"):
                hk = kind.split(":", 1)[1]
                kw = len(hk) * 7.8 + 20
                draw_button(
                    cr, gx + gw - 102 - kw, ry + 13, kw, 28, hk,
                    bg=(0.13, 0.14, 0.17, 1.0),
                    border=(0.35, 0.38, 0.44, 0.9),
                    font_size=11.0, weight="Bold", radius=6.0,
                )
                draw_button(cr, gx + gw - 94, ry + 13, 76, 28, "Definir", font_size=11.0, radius=7.0)
        y += row_h * len(rows) + 18
        return y

    draw_group("Sistema", [
        ("Iniciar junto com o sistema", "Inicia o SnapLin automaticamente ao entrar na sessão (XDG Autostart)", "switch_on"),
        ("Manter ativo em segundo plano", "Mantém o SnapLin em espera para responder aos atalhos ao fechar as janelas", "switch_on"),
    ])
    draw_group("Armazenamento das Capturas", [
        ("Pasta de salvamento das capturas", "/home/usuario/Pictures/snapLin", "folder"),
    ])
    draw_group("Idioma e Tema", [
        ("Idioma da interface", "Escolha entre Português (Brasil) e English (US)", "combo:Português (Brasil)"),
        ("Tema da interface", "Escolha entre tema Escuro e tema Claro", "combo:Escuro"),
    ])
    draw_group("Atalhos de Captura", [
        ("All-in-One (Captura Inteligente)", "Seleciona região ou janela e escolhe Imagem, Vídeo ou Página Longa", "key:Ctrl+Shift+S"),
        ("Imagem — Região", "Captura uma área livre com mira e lupa de precisão", "key:Ctrl+Shift+1"),
        ("Vídeo MP4 — Região", "Grava um vídeo MP4 de uma área selecionada", "key:Ctrl+Shift+5"),
    ], extra_header="Restaurar atalhos padrão")

    surf.write_to_png(str(path))


# ---------------------------------------------------------------------------
# 4. Splash / Loading + System Tray Showcase Screenshot
# ---------------------------------------------------------------------------
def render_tray_and_splash(path: Path) -> None:
    W, H = 1080, 560
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W, H)
    cr = cairo.Context(surf)
    draw_backdrop(cr, W, H)

    # Left: Splash / Loading Screen
    draw_text(cr, "Carregamento Inicial (Splash)", 90, 52, size=14.0, weight="Bold", color=(0.82, 0.87, 0.95, 1.0))

    sx, sy, sw, sh = 66, 92, 410, 276
    for i in range(6, 0, -1):
        rounded_rect(cr, sx - i, sy - i + 6, sw + 2 * i, sh + 2 * i, 16 + i)
        cr.set_source_rgba(0, 0, 0, 0.1)
        cr.fill()

    pat = cairo.LinearGradient(sx, sy, sx + sw, sy + sh)
    pat.add_color_stop_rgba(0, 0.06, 0.09, 0.16, 1.0)
    pat.add_color_stop_rgba(1, 0.12, 0.16, 0.23, 1.0)
    rounded_rect(cr, sx, sy, sw, sh, 16)
    cr.set_source(pat)
    cr.fill_preserve()
    cr.set_source_rgba(0.02, 0.71, 0.83, 1.0)
    cr.set_line_width(2.2)
    cr.stroke()

    icon = svg_to_cairo_surface(APP_ICON_SVG, 80)
    cr.set_source_surface(icon, sx + (sw - 80) / 2, sy + 24)
    cr.paint()
    draw_text(cr, "SnapLin", sx, sy + 112, size=20.0, weight="Bold", color=(1, 1, 1, 1), max_width=sw, align="center")
    draw_text(
        cr, "Captura de Tela, Anotações Vetoriais e Gravação",
        sx + 20, sy + 150, size=11.0, color=(0.58, 0.64, 0.72, 1.0), max_width=sw - 40, align="center",
    )

    # Gradient animated progress bar
    bx, by, bw, bh = sx + 34, sy + 194, sw - 68, 12
    rounded_rect(cr, bx, by, bw, bh, 6)
    cr.set_source_rgba(0.58, 0.64, 0.72, 0.24)
    cr.fill()
    rounded_rect(cr, bx, by, bw * 0.76, bh, 6)
    pgrad = cairo.LinearGradient(bx, by, bx + bw, by)
    pgrad.add_color_stop_rgba(0, 0.94, 0.27, 0.22, 1.0)
    pgrad.add_color_stop_rgba(0.5, 1.0, 0.54, 0.0, 1.0)
    pgrad.add_color_stop_rgba(1, 0.13, 0.83, 0.93, 1.0)
    cr.set_source(pgrad)
    cr.fill()
    draw_text(
        cr, "Ativando ícone na bandeja do sistema…",
        sx + 20, sy + 220, size=11.5, weight="SemiBold", color=(0.13, 0.83, 0.93, 1.0), max_width=sw - 40, align="center",
    )

    # Right: Linux Desktop Top Bar + Tray Menu
    draw_text(cr, "Ícone na Bandeja do Sistema (System Tray)", 540, 52, size=14.0, weight="Bold", color=(0.82, 0.87, 0.95, 1.0))

    tx, ty, tw = 530, 92, 490
    rounded_rect(cr, tx, ty, tw, 40, 10)
    cr.set_source_rgba(0.08, 0.09, 0.11, 0.96)
    cr.fill_preserve()
    cr.set_source_rgba(0.24, 0.26, 0.31, 0.9)
    cr.set_line_width(1.0)
    cr.stroke()

    draw_text(cr, "Atividades", tx + 16, ty + 11, size=11.5, weight="SemiBold")
    draw_text(cr, "12:25", tx + tw / 2 - 20, ty + 11, size=11.5, weight="Bold")

    # Tray icon highlight pill
    tray_icon_x = tx + tw - 118
    rounded_rect(cr, tray_icon_x - 6, ty + 5, 34, 30, 7)
    cr.set_source_rgba(0.21, 0.52, 0.89, 0.30)
    cr.fill()
    small_icon = svg_to_cairo_surface(APP_ICON_SVG, 22)
    cr.set_source_surface(small_icon, tray_icon_x, ty + 9)
    cr.paint()
    draw_text(cr, "🔊   🌐   ▾", tx + tw - 76, ty + 10, size=12.0, color=(0.85, 0.88, 0.92, 1.0))

    # Dropdown menu
    mx, my, mw, mh = tray_icon_x - 165, ty + 48, 336, 252
    for i in range(6, 0, -1):
        rounded_rect(cr, mx - i, my - i + 4, mw + 2 * i, mh + 2 * i, 12 + i)
        cr.set_source_rgba(0, 0, 0, 0.09)
        cr.fill()
    rounded_rect(cr, mx, my, mw, mh, 12)
    cr.set_source_rgba(0.15, 0.16, 0.19, 0.99)
    cr.fill_preserve()
    cr.set_source_rgba(0.30, 0.32, 0.38, 0.9)
    cr.set_line_width(1.2)
    cr.stroke()

    menu_rows = [
        ("📷  ScreenShot (Ctrl+Shift+1)", True),
        ("🎥  Vídeo (Ctrl+Shift+5)", False),
        ("---", False),
        ("✦   Abrir SnapLin", False),
        ("⚙   Configurações", False),
        ("---", False),
        ("✕   Sair", False),
    ]
    cur_y = my + 10
    for lbl, hover in menu_rows:
        if lbl == "---":
            cr.set_source_rgba(0.28, 0.30, 0.35, 0.8)
            cr.move_to(mx + 14, cur_y + 6)
            cr.line_to(mx + mw - 14, cur_y + 6)
            cr.stroke()
            cur_y += 14
            continue
        if hover:
            rounded_rect(cr, mx + 8, cur_y, mw - 16, 36, 7)
            cr.set_source_rgba(0.21, 0.52, 0.89, 0.28)
            cr.fill()
        draw_text(cr, lbl, mx + 18, cur_y + 8, size=12.5, weight="SemiBold" if hover else "Normal")
        cur_y += 40

    surf.write_to_png(str(path))


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    render_capture_window(OUT_DIR / "capture-window.png")
    render_editor_window(OUT_DIR / "editor-window.png")
    render_settings_window(OUT_DIR / "settings-window.png")
    render_tray_and_splash(OUT_DIR / "tray-and-splash.png")
    print(f"Generated 4 screenshots in {OUT_DIR}")


if __name__ == "__main__":
    main()
