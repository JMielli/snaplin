"""SnapLin visual identity helpers and SVG icon loading."""

from __future__ import annotations

from pathlib import Path

from snaplin import APP_ID

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
ICON_THEME_DIR = ASSETS_DIR / "icons"
APP_ICON_SVG = ICON_THEME_DIR / "hicolor" / "scalable" / "apps" / f"{APP_ID}.svg"
BRAND_MARK_SVG = ASSETS_DIR / "snaplin-mark.svg"


def create_brand_icon_widget(size: int = 24):
    """Return a crisp Gtk.Image widget displaying the SnapLin SVG mark."""
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import Gdk, GdkPixbuf, Gtk

    svg_path = BRAND_MARK_SVG if BRAND_MARK_SVG.exists() else APP_ICON_SVG
    try:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(svg_path), size, size, True)
        tex = Gdk.Texture.new_for_pixbuf(pixbuf)
        img = Gtk.Image.new_from_paintable(tex)
    except Exception:
        img = Gtk.Image.new_from_icon_name(APP_ID)
    img.set_pixel_size(size)
    return img
