"""Native X11 capture backend using ctypes (libX11, libXfixes, libXrandr)."""

from __future__ import annotations

import ctypes
from ctypes import POINTER, Structure, byref, c_char_p, c_int, c_long, c_short, c_uint, c_ulong, c_ushort, c_void_p
from typing import Optional

from PIL import Image

from snaplin.capture.base import MonitorInfo, WindowInfo
from snaplin.models.frame import CaptureFrame, Rect

ZPIXMAP = 2
ALL_PLANES = 0xFFFFFFFF
ANY_PROPERTY_TYPE = 0
XA_WINDOW = 33


class XWindowAttributes(Structure):
    _fields_ = [
        ("x", c_int),
        ("y", c_int),
        ("width", c_int),
        ("height", c_int),
        ("border_width", c_int),
        ("depth", c_int),
        ("visual", c_void_p),
        ("root", c_ulong),
        ("c_class", c_int),
        ("bit_gravity", c_int),
        ("win_gravity", c_int),
        ("backing_store", c_int),
        ("backing_planes", c_ulong),
        ("backing_pixel", c_ulong),
        ("save_under", c_int),
        ("colormap", c_ulong),
        ("map_installed", c_int),
        ("map_state", c_int),
        ("all_event_masks", c_long),
        ("your_event_mask", c_long),
        ("do_not_propagate_mask", c_long),
        ("override_redirect", c_int),
        ("screen", c_void_p),
    ]


class XImage(Structure):
    _fields_ = [
        ("width", c_int),
        ("height", c_int),
        ("xoffset", c_int),
        ("format", c_int),
        ("data", c_void_p),
        ("byte_order", c_int),
        ("bitmap_unit", c_int),
        ("bitmap_bit_order", c_int),
        ("bitmap_pad", c_int),
        ("depth", c_int),
        ("bytes_per_line", c_int),
        ("bits_per_pixel", c_int),
        ("red_mask", c_ulong),
        ("green_mask", c_ulong),
        ("blue_mask", c_ulong),
        ("obdata", c_void_p),
    ]


class XFixesCursorImage(Structure):
    _fields_ = [
        ("x", c_short),
        ("y", c_short),
        ("width", c_ushort),
        ("height", c_ushort),
        ("xhot", c_ushort),
        ("yhot", c_ushort),
        ("cursor_serial", c_ulong),
        ("pixels", POINTER(c_ulong)),
        ("atom", c_ulong),
        ("name", c_char_p),
    ]


class XRRMonitorInfo(Structure):
    _fields_ = [
        ("name", c_ulong),
        ("primary", c_int),
        ("automatic", c_int),
        ("noutput", c_int),
        ("x", c_int),
        ("y", c_int),
        ("width", c_int),
        ("height", c_int),
        ("mwidth", c_int),
        ("mheight", c_int),
        ("outputs", POINTER(c_ulong)),
    ]


class X11CaptureBackend:
    """Zero-dependency native X11 screen, window, monitor, and cursor capture."""

    def __init__(self) -> None:
        self._x11 = ctypes.CDLL("libX11.so.6")
        self._x11.XOpenDisplay.argtypes = [c_char_p]
        self._x11.XOpenDisplay.restype = c_void_p
        self._x11.XCloseDisplay.argtypes = [c_void_p]
        self._x11.XDefaultScreen.argtypes = [c_void_p]
        self._x11.XDefaultScreen.restype = c_int
        self._x11.XRootWindow.argtypes = [c_void_p, c_int]
        self._x11.XRootWindow.restype = c_ulong
        self._x11.XDisplayWidth.argtypes = [c_void_p, c_int]
        self._x11.XDisplayWidth.restype = c_int
        self._x11.XDisplayHeight.argtypes = [c_void_p, c_int]
        self._x11.XDisplayHeight.restype = c_int
        self._x11.XGetImage.argtypes = [c_void_p, c_ulong, c_int, c_int, c_uint, c_uint, c_ulong, c_int]
        self._x11.XGetImage.restype = POINTER(XImage)
        self._x11.XDestroyImage.argtypes = [POINTER(XImage)]
        self._x11.XInternAtom.argtypes = [c_void_p, c_char_p, c_int]
        self._x11.XInternAtom.restype = c_ulong
        self._x11.XGetAtomName.argtypes = [c_void_p, c_ulong]
        self._x11.XGetAtomName.restype = c_char_p
        self._x11.XGetWindowProperty.argtypes = [
            c_void_p, c_ulong, c_ulong, c_long, c_long, c_int, c_ulong,
            POINTER(c_ulong), POINTER(c_int), POINTER(c_ulong), POINTER(c_ulong),
            POINTER(c_void_p),
        ]
        self._x11.XGetWindowProperty.restype = c_int
        self._x11.XGetWindowAttributes.argtypes = [c_void_p, c_ulong, POINTER(XWindowAttributes)]
        self._x11.XGetWindowAttributes.restype = c_int
        self._x11.XTranslateCoordinates.argtypes = [
            c_void_p, c_ulong, c_ulong, c_int, c_int, POINTER(c_int), POINTER(c_int), POINTER(c_ulong)
        ]
        self._x11.XTranslateCoordinates.restype = c_int
        self._x11.XFree.argtypes = [c_void_p]

        self._xfixes = None
        try:
            xf = ctypes.CDLL("libXfixes.so.3")
            xf.XFixesGetCursorImage.argtypes = [c_void_p]
            xf.XFixesGetCursorImage.restype = POINTER(XFixesCursorImage)
            self._xfixes = xf
        except OSError:
            pass

        self._xrandr = None
        try:
            xr = ctypes.CDLL("libXrandr.so.2")
            xr.XRRGetMonitors.argtypes = [c_void_p, c_ulong, c_int, POINTER(c_int)]
            xr.XRRGetMonitors.restype = POINTER(XRRMonitorInfo)
            xr.XRRFreeMonitors.argtypes = [POINTER(XRRMonitorInfo)]
            self._xrandr = xr
        except OSError:
            pass

    @property
    def name(self) -> str:
        return "x11"

    def _open_display(self):
        dpy = self._x11.XOpenDisplay(None)
        if not dpy:
            raise RuntimeError("Could not open X11 display (check DISPLAY).")
        return dpy

    def list_monitors(self) -> list[MonitorInfo]:
        dpy = self._open_display()
        try:
            scr = self._x11.XDefaultScreen(dpy)
            root = self._x11.XRootWindow(dpy, scr)
            monitors: list[MonitorInfo] = []
            if self._xrandr is not None:
                count = c_int(0)
                arr = self._xrandr.XRRGetMonitors(dpy, root, 1, byref(count))
                if arr and count.value > 0:
                    try:
                        for i in range(count.value):
                            m = arr[i]
                            raw_name = self._x11.XGetAtomName(dpy, m.name)
                            mname = raw_name.decode("utf-8", "replace") if raw_name else f"Monitor-{i}"
                            monitors.append(
                                MonitorInfo(
                                    name=mname,
                                    rect=Rect(m.x, m.y, m.width, m.height),
                                    primary=bool(m.primary),
                                )
                            )
                    finally:
                        self._xrandr.XRRFreeMonitors(arr)
            if not monitors:
                w = self._x11.XDisplayWidth(dpy, scr)
                h = self._x11.XDisplayHeight(dpy, scr)
                monitors.append(MonitorInfo(name="Default", rect=Rect(0, 0, w, h), primary=True))
            return monitors
        finally:
            self._x11.XCloseDisplay(dpy)

    def _get_window_title(self, dpy: c_void_p, win: int) -> str:
        for atom_name in (b"_NET_WM_NAME", b"WM_NAME"):
            atom = self._x11.XInternAtom(dpy, atom_name, 0)
            actual_type = c_ulong(0)
            actual_fmt = c_int(0)
            nitems = c_ulong(0)
            bytes_after = c_ulong(0)
            prop = c_void_p(0)
            rc = self._x11.XGetWindowProperty(
                dpy, win, atom, 0, 1024, 0, ANY_PROPERTY_TYPE,
                byref(actual_type), byref(actual_fmt), byref(nitems), byref(bytes_after), byref(prop)
            )
            if rc == 0 and prop.value:
                try:
                    if actual_fmt.value == 8 and nitems.value > 0:
                        data = ctypes.string_at(prop.value, nitems.value)
                        return data.decode("utf-8", "replace")
                finally:
                    self._x11.XFree(prop)
        return ""

    def list_windows(self, exclude_titles: tuple[str, ...] = ("SnapLin",)) -> list[WindowInfo]:
        """Return visible top-level windows in top-to-bottom stacking order."""
        dpy = self._open_display()
        try:
            scr = self._x11.XDefaultScreen(dpy)
            root = self._x11.XRootWindow(dpy, scr)
            atom = self._x11.XInternAtom(dpy, b"_NET_CLIENT_LIST_STACKING", 0)
            actual_type = c_ulong(0)
            actual_fmt = c_int(0)
            nitems = c_ulong(0)
            bytes_after = c_ulong(0)
            prop = c_void_p(0)
            rc = self._x11.XGetWindowProperty(
                dpy, root, atom, 0, 4096, 0, XA_WINDOW,
                byref(actual_type), byref(actual_fmt), byref(nitems), byref(bytes_after), byref(prop)
            )
            if rc != 0 or not prop.value:
                return []
            try:
                if actual_fmt.value != 32 or nitems.value == 0:
                    return []
                win_ids = list(ctypes.cast(prop.value, POINTER(c_ulong))[: nitems.value])
            finally:
                self._x11.XFree(prop)

            result: list[WindowInfo] = []
            # _NET_CLIENT_LIST_STACKING is bottom-to-top; reverse for top-to-bottom hit testing
            for wid in reversed(win_ids):
                attrs = XWindowAttributes()
                if not self._x11.XGetWindowAttributes(dpy, wid, byref(attrs)):
                    continue
                if attrs.map_state != 2 or attrs.width <= 1 or attrs.height <= 1:
                    continue
                rx, ry, child = c_int(0), c_int(0), c_ulong(0)
                self._x11.XTranslateCoordinates(dpy, wid, root, 0, 0, byref(rx), byref(ry), byref(child))
                title = self._get_window_title(dpy, wid)
                if any(ex.lower() in title.lower() for ex in exclude_titles if ex):
                    continue
                result.append(WindowInfo(window_id=int(wid), title=title, rect=Rect(rx.value, ry.value, attrs.width, attrs.height)))
            return result
        finally:
            self._x11.XCloseDisplay(dpy)

    def _composite_cursor(self, dpy: c_void_p, img: Image.Image, origin_x: int, origin_y: int) -> None:
        if self._xfixes is None:
            return
        cur_ptr = self._xfixes.XFixesGetCursorImage(dpy)
        if not cur_ptr:
            return
        try:
            cur = cur_ptr.contents
            cw, ch = int(cur.width), int(cur.height)
            if cw <= 0 or ch <= 0 or cw > 4096 or ch > 4096 or not cur.pixels:
                return
            cx = int(cur.x) - int(cur.xhot) - origin_x
            cy = int(cur.y) - int(cur.yhot) - origin_y
            if cx + cw <= 0 or cy + ch <= 0 or cx >= img.width or cy >= img.height:
                return
            # XFixes pixels are premultiplied ARGB stored in c_ulong (64-bit on x86_64)
            rgba = bytearray(cw * ch * 4)
            pix = cur.pixels
            for i in range(cw * ch):
                v = pix[i] & 0xFFFFFFFF
                a = (v >> 24) & 0xFF
                r = (v >> 16) & 0xFF
                g = (v >> 8) & 0xFF
                b = v & 0xFF
                if 0 < a < 255:
                    r = min(255, (r * 255) // a)
                    g = min(255, (g * 255) // a)
                    b = min(255, (b * 255) // a)
                off = i * 4
                rgba[off] = r
                rgba[off + 1] = g
                rgba[off + 2] = b
                rgba[off + 3] = a
            cursor_img = Image.frombytes("RGBA", (cw, ch), bytes(rgba))
            img.alpha_composite(cursor_img, (cx, cy))
        finally:
            self._x11.XFree(cur_ptr)

    def capture_region(self, rect: Rect, include_cursor: bool = True) -> CaptureFrame:
        dpy = self._open_display()
        try:
            scr = self._x11.XDefaultScreen(dpy)
            root = self._x11.XRootWindow(dpy, scr)
            sw = self._x11.XDisplayWidth(dpy, scr)
            sh = self._x11.XDisplayHeight(dpy, scr)
            clamped = rect.clamped(sw, sh)
            if clamped.is_empty():
                raise ValueError(f"Capture region {rect} is outside display {sw}x{sh}.")

            ximg_ptr = self._x11.XGetImage(
                dpy, root, clamped.x, clamped.y, clamped.width, clamped.height, ALL_PLANES, ZPIXMAP
            )
            if not ximg_ptr:
                raise RuntimeError("XGetImage failed for requested region.")
            try:
                ximg = ximg_ptr.contents
                bpl = int(ximg.bytes_per_line)
                bpp = int(ximg.bits_per_pixel)
                if bpp not in (24, 32):
                    raise RuntimeError(f"Unsupported X11 bits_per_pixel: {bpp}")
                if (
                    not ximg.data
                    or bpl <= 0
                    or int(ximg.height) < clamped.height
                    or bpl < clamped.width * (bpp // 8)
                ):
                    raise RuntimeError("XGetImage returned invalid image buffer.")
                raw = ctypes.string_at(ximg.data, bpl * clamped.height)
                if bpp == 32:
                    pil_rgb = Image.frombuffer(
                        "RGB", (clamped.width, clamped.height), raw, "raw", "BGRX", bpl, 1
                    )
                elif bpp == 24:
                    pil_rgb = Image.frombuffer(
                        "RGB", (clamped.width, clamped.height), raw, "raw", "BGR", bpl, 1
                    )
                else:
                    raise RuntimeError(f"Unsupported X11 bits_per_pixel: {bpp}")
                pil_rgba = pil_rgb.convert("RGBA")
            finally:
                self._x11.XDestroyImage(ximg_ptr)

            if include_cursor:
                self._composite_cursor(dpy, pil_rgba, clamped.x, clamped.y)

            return CaptureFrame.from_pil(
                pil_rgba,
                source_kind="x11",
                metadata={"rect": [clamped.x, clamped.y, clamped.width, clamped.height]},
            )
        finally:
            self._x11.XCloseDisplay(dpy)

    def capture_fullscreen(self, include_cursor: bool = True) -> CaptureFrame:
        dpy = self._open_display()
        try:
            scr = self._x11.XDefaultScreen(dpy)
            w = self._x11.XDisplayWidth(dpy, scr)
            h = self._x11.XDisplayHeight(dpy, scr)
        finally:
            self._x11.XCloseDisplay(dpy)
        return self.capture_region(Rect(0, 0, w, h), include_cursor=include_cursor)

    def capture_window(self, window_id: int, include_cursor: bool = True) -> CaptureFrame:
        dpy = self._open_display()
        try:
            scr = self._x11.XDefaultScreen(dpy)
            root = self._x11.XRootWindow(dpy, scr)
            attrs = XWindowAttributes()
            if not self._x11.XGetWindowAttributes(dpy, window_id, byref(attrs)):
                raise RuntimeError(f"Failed to query X11 window 0x{window_id:x}")
            rx, ry, child = c_int(0), c_int(0), c_ulong(0)
            self._x11.XTranslateCoordinates(dpy, window_id, root, 0, 0, byref(rx), byref(ry), byref(child))
            rect = Rect(rx.value, ry.value, attrs.width, attrs.height)
        finally:
            self._x11.XCloseDisplay(dpy)
        return self.capture_region(rect, include_cursor=include_cursor)
