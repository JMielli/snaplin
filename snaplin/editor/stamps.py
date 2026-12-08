"""Clean-room procedural Cairo vector stamps (zero proprietary assets)."""

from __future__ import annotations

import math
import cairo

from snaplin.i18n import tr

BUILTIN_STAMPS: list[tuple[str, str]] = [
    ("check", "✓ Aprovado"),
    ("cross", "✕ Erro"),
    ("warning", "⚠ Atenção"),
    ("info", "ℹ Info"),
    ("star", "★ Destaque"),
    ("cursor", "➤ Ponteiro"),
]


def get_builtin_stamps() -> list[tuple[str, str]]:
    return [
        ("check", tr("stamp_check")),
        ("cross", tr("stamp_cross")),
        ("warning", tr("stamp_warning")),
        ("info", tr("stamp_info")),
        ("star", tr("stamp_star")),
        ("cursor", tr("stamp_cursor")),
    ]


def draw_stamp(cr: cairo.Context, asset_id: str, x: float, y: float, scale: float = 1.0) -> None:
    """Render an original clean-room vector stamp centered at (x, y)."""
    cr.save()
    cr.translate(x, y)
    cr.scale(scale, scale)

    r = 26.0
    if asset_id == "check":
        cr.set_source_rgba(0.15, 0.64, 0.41, 1.0)
        cr.arc(0, 0, r, 0, math.tau)
        cr.fill()
        cr.set_source_rgba(1, 1, 1, 1)
        cr.set_line_width(5.0)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.move_to(-11, 1)
        cr.line_to(-3, 9)
        cr.line_to(12, -9)
        cr.stroke()
    elif asset_id == "cross":
        cr.set_source_rgba(0.85, 0.16, 0.19, 1.0)
        cr.arc(0, 0, r, 0, math.tau)
        cr.fill()
        cr.set_source_rgba(1, 1, 1, 1)
        cr.set_line_width(5.0)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.move_to(-10, -10)
        cr.line_to(10, 10)
        cr.move_to(10, -10)
        cr.line_to(-10, 10)
        cr.stroke()
    elif asset_id == "warning":
        cr.set_source_rgba(0.96, 0.68, 0.05, 1.0)
        cr.move_to(0, -r)
        cr.line_to(r, r * 0.85)
        cr.line_to(-r, r * 0.85)
        cr.close_path()
        cr.fill()
        cr.set_source_rgba(0.12, 0.12, 0.12, 1.0)
        cr.set_line_width(4.5)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.move_to(0, -10)
        cr.line_to(0, 5)
        cr.stroke()
        cr.arc(0, 13, 2.8, 0, math.tau)
        cr.fill()
    elif asset_id == "info":
        cr.set_source_rgba(0.11, 0.44, 0.85, 1.0)
        cr.arc(0, 0, r, 0, math.tau)
        cr.fill()
        cr.set_source_rgba(1, 1, 1, 1)
        cr.arc(0, -11, 3.0, 0, math.tau)
        cr.fill()
        cr.set_line_width(4.8)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.move_to(0, -2)
        cr.line_to(0, 13)
        cr.stroke()
    elif asset_id == "star":
        cr.set_source_rgba(0.98, 0.76, 0.12, 1.0)
        for i in range(10):
            ang = -math.pi / 2 + i * math.pi / 5
            rad = r if i % 2 == 0 else r * 0.45
            px, py = math.cos(ang) * rad, math.sin(ang) * rad
            if i == 0:
                cr.move_to(px, py)
            else:
                cr.line_to(px, py)
        cr.close_path()
        cr.fill_preserve()
        cr.set_source_rgba(0.65, 0.45, 0.02, 1.0)
        cr.set_line_width(2.0)
        cr.stroke()
    else:  # cursor
        cr.set_source_rgba(1, 1, 1, 1)
        cr.move_to(-10, -18)
        cr.line_to(-10, 14)
        cr.line_to(-2, 7)
        cr.line_to(4, 18)
        cr.line_to(10, 15)
        cr.line_to(4, 4)
        cr.line_to(14, 4)
        cr.close_path()
        cr.fill_preserve()
        cr.set_source_rgba(0.1, 0.1, 0.1, 1.0)
        cr.set_line_width(2.2)
        cr.stroke()

    cr.restore()
