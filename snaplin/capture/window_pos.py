"""X11 window position capture & restore helpers (no-op safely on Wayland/headless)."""

from __future__ import annotations

import ctypes
from ctypes import POINTER, byref, c_char_p, c_int, c_long, c_ubyte, c_ulong, c_void_p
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


def schedule_restore_window_position(win, pos: Optional[tuple[int, int]]) -> None:
    """Apply saved X11 (x, y) position once the GTK4 window surface is mapped."""
    if win is None or pos is None:
        return
    x, y = int(pos[0]), int(pos[1])
    move_window(win, x, y)
    GLib.idle_add(lambda: (move_window(win, x, y), False)[1])
    GLib.timeout_add(45, lambda: (move_window(win, x, y), False)[1])
