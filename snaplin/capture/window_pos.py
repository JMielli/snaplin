"""X11 window position capture & restore helpers (no-op safely on Wayland/headless)."""

from __future__ import annotations

import ctypes
from ctypes import POINTER, byref, c_char_p, c_int, c_long, c_ubyte, c_uint, c_ulong, c_void_p
from typing import Optional

import gi

gi.require_version("GLib", "2.0")
from gi.repository import GLib


def _get_x11_xid(win) -> Optional[int]:
    if win is None:
        return None
    try:
        surface = win.get_surface()
        if surface is None:
            return None
        gi.require_version("GdkX11", "4.0")
        from gi.repository import GdkX11

        if isinstance(surface, GdkX11.X11Surface):
            xid = int(surface.get_xid())
            return xid if xid > 0 else None
    except Exception:
        return None
    return None


def _load_x11():
    try:
        x11 = ctypes.CDLL("libX11.so.6")
    except OSError:
        return None
    x11.XOpenDisplay.argtypes = [c_char_p]
    x11.XOpenDisplay.restype = c_void_p
    x11.XCloseDisplay.argtypes = [c_void_p]
    x11.XDefaultRootWindow.argtypes = [c_void_p]
    x11.XDefaultRootWindow.restype = c_ulong
    x11.XInternAtom.argtypes = [c_void_p, c_char_p, c_int]
    x11.XInternAtom.restype = c_ulong
    x11.XGetWindowProperty.argtypes = [
        c_void_p,
        c_ulong,
        c_ulong,
        c_long,
        c_long,
        c_int,
        c_ulong,
        POINTER(c_ulong),
        POINTER(c_int),
        POINTER(c_ulong),
        POINTER(c_ulong),
        POINTER(POINTER(c_ubyte)),
    ]
    x11.XGetWindowProperty.restype = c_int
    x11.XFree.argtypes = [c_void_p]
    x11.XTranslateCoordinates.argtypes = [
        c_void_p,
        c_ulong,
        c_ulong,
        c_int,
        c_int,
        POINTER(c_int),
        POINTER(c_int),
        POINTER(c_ulong),
    ]
    x11.XTranslateCoordinates.restype = c_int
    x11.XMoveWindow.argtypes = [c_void_p, c_ulong, c_int, c_int]
    x11.XGetGeometry.argtypes = [
        c_void_p,
        c_ulong,
        POINTER(c_ulong),
        POINTER(c_int),
        POINTER(c_int),
        POINTER(c_uint),
        POINTER(c_uint),
        POINTER(c_uint),
        POINTER(c_uint),
    ]
    x11.XGetGeometry.restype = c_int
    x11.XFlush.argtypes = [c_void_p]
    return x11


def _frame_extents_left_top(x11, dpy, xid: int) -> tuple[int, int]:
    try:
        atom = x11.XInternAtom(dpy, b"_NET_FRAME_EXTENTS", 1)
        if not atom:
            return (0, 0)
        actual_type = c_ulong(0)
        actual_fmt = c_int(0)
        nitems = c_ulong(0)
        bytes_after = c_ulong(0)
        prop = POINTER(c_ubyte)()
        rc = x11.XGetWindowProperty(
            dpy,
            xid,
            atom,
            0,
            4,
            0,
            0,
            byref(actual_type),
            byref(actual_fmt),
            byref(nitems),
            byref(bytes_after),
            byref(prop),
        )
        if rc == 0 and prop:
            try:
                if actual_fmt.value == 32 and nitems.value >= 3:
                    vals = ctypes.cast(prop, POINTER(c_long))
                    return (int(vals[0]), int(vals[2]))
            finally:
                x11.XFree(prop)
    except Exception:
        pass
    return (0, 0)


def get_window_position(win) -> Optional[tuple[int, int]]:
    """Return (x, y) desktop coordinates of win on X11, or None if unavailable."""
    xid = _get_x11_xid(win)
    if xid is None:
        return None
    x11 = _load_x11()
    if x11 is None:
        return None
    dpy = x11.XOpenDisplay(None)
    if not dpy:
        return None
    try:
        root = x11.XDefaultRootWindow(dpy)
        dx = c_int(0)
        dy = c_int(0)
        child = c_ulong(0)
        ok = x11.XTranslateCoordinates(dpy, xid, root, 0, 0, byref(dx), byref(dy), byref(child))
        if not ok:
            return None
        left_ext, top_ext = _frame_extents_left_top(x11, dpy, xid)
        return (int(dx.value) - left_ext, int(dy.value) - top_ext)
    except Exception:
        return None
    finally:
        x11.XCloseDisplay(dpy)


def move_window(win, x: int, y: int) -> bool:
    """Move an X11-backed GTK4 window to (x, y) on the virtual desktop."""
    xid = _get_x11_xid(win)
    if xid is None:
        return False
    x11 = _load_x11()
    if x11 is None:
        return False
    dpy = x11.XOpenDisplay(None)
    if not dpy:
        return False
    try:
        x11.XMoveWindow(dpy, xid, int(x), int(y))
        x11.XFlush(dpy)
        return True
    except Exception:
        return False
    finally:
        x11.XCloseDisplay(dpy)


def get_window_geometry(win) -> Optional[tuple[int, int, int, int]]:
    """Return (x, y, width, height) desktop geometry of win on X11, or None if unavailable."""
    xid = _get_x11_xid(win)
    if xid is None:
        return None
    x11 = _load_x11()
    if x11 is None:
        return None
    dpy = x11.XOpenDisplay(None)
    if not dpy:
        return None
    try:
        root = x11.XDefaultRootWindow(dpy)
        dx = c_int(0)
        dy = c_int(0)
        child = c_ulong(0)
        ok = x11.XTranslateCoordinates(dpy, xid, root, 0, 0, byref(dx), byref(dy), byref(child))
        if not ok:
            return None
        g_root = c_ulong(0)
        gx = c_int(0)
        gy = c_int(0)
        gw = c_uint(0)
        gh = c_uint(0)
        gb = c_uint(0)
        gd = c_uint(0)
        if not x11.XGetGeometry(
            dpy, xid, byref(g_root), byref(gx), byref(gy), byref(gw), byref(gh), byref(gb), byref(gd)
        ):
            return None
        left_ext, top_ext = _frame_extents_left_top(x11, dpy, xid)
        return (int(dx.value) - left_ext, int(dy.value) - top_ext, int(gw.value), int(gh.value))
    except Exception:
        return None
    finally:
        x11.XCloseDisplay(dpy)


def compute_hud_orientation(
    win_x: int,
    win_y: int,
    win_w: int,
    win_h: int,
    monitors: list,
    *,
    current_orientation: str = "horizontal",
    edge_margin: int = 24,
    release_margin: int = 56,
) -> tuple[str, Optional[str]]:
    """Determine whether the recording HUD should be 'horizontal' or 'vertical' with edge hysteresis."""
    if not monitors:
        return ("horizontal", None)

    cx = win_x + win_w / 2.0
    cy = win_y + win_h / 2.0

    def _rect_of(mon):
        return mon.rect if hasattr(mon, "rect") else mon

    target_rect = None
    best_dist = float("inf")
    for mon in monitors:
        r = _rect_of(mon)
        if r.x <= cx <= r.x + r.width and r.y <= cy <= r.y + r.height:
            target_rect = r
            break
        mx = r.x + r.width / 2.0
        my = r.y + r.height / 2.0
        dist = (cx - mx) ** 2 + (cy - my) ** 2
        if dist < best_dist:
            best_dist = dist
            target_rect = r

    if target_rect is None:
        return ("horizontal", None)

    mx, mw = int(target_rect.x), int(target_rect.width)
    margin = int(release_margin) if current_orientation == "vertical" else int(edge_margin)
    if win_x <= mx + margin:
        return ("vertical", "left")
    if win_x + win_w >= mx + mw - margin:
        return ("vertical", "right")
    return ("horizontal", None)


def schedule_restore_window_position(win, pos: Optional[tuple[int, int]]) -> None:
    """Apply saved X11 (x, y) position once the GTK4 window surface is mapped."""
    if win is None or pos is None:
        return
    x, y = int(pos[0]), int(pos[1])
    move_window(win, x, y)
    GLib.idle_add(lambda: (move_window(win, x, y), False)[1])
    GLib.timeout_add(45, lambda: (move_window(win, x, y), False)[1])
