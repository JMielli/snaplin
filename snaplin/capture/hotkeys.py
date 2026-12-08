"""Global hotkey listener (X11 XGrabKey + multi-action manager + GDK key capture + CLI fallback)."""

from __future__ import annotations

import ctypes
import threading
from ctypes import Structure, byref, c_char_p, c_int, c_long, c_uint, c_ulong, c_void_p
from typing import Callable, Optional

KEY_PRESS = 2
SHIFT_MASK = 1 << 0
LOCK_MASK = 1 << 1
CONTROL_MASK = 1 << 2
MOD1_MASK = 1 << 3  # Alt
MOD2_MASK = 1 << 4  # NumLock
MOD4_MASK = 1 << 6  # Super

MOD_COMPARE_MASK = CONTROL_MASK | SHIFT_MASK | MOD1_MASK | MOD4_MASK

_SHIFTED_KEY_FALLBACK = {
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
    "_": "minus",
    "+": "equal",
    "exclam": "1",
    "at": "2",
    "numbersign": "3",
    "dollar": "4",
    "percent": "5",
    "asciicircum": "6",
    "ampersand": "7",
    "asterisk": "8",
    "parenleft": "9",
    "parenright": "0",
}

_MODIFIER_KEY_NAMES = {
    "Control_L",
    "Control_R",
    "Shift_L",
    "Shift_R",
    "Alt_L",
    "Alt_R",
    "Meta_L",
    "Meta_R",
    "Super_L",
    "Super_R",
    "Hyper_L",
    "Hyper_R",
    "ISO_Level3_Shift",
    "Caps_Lock",
    "Num_Lock",
    "Scroll_Lock",
}


class XKeyEvent(Structure):
    _fields_ = [
        ("type", c_int),
        ("serial", c_ulong),
        ("send_event", c_int),
        ("display", c_void_p),
        ("window", c_ulong),
        ("root", c_ulong),
        ("subwindow", c_ulong),
        ("time", c_ulong),
        ("x", c_int),
        ("y", c_int),
        ("x_root", c_int),
        ("y_root", c_int),
        ("state", c_uint),
        ("keycode", c_uint),
        ("same_screen", c_int),
    ]


class XEventUnion(ctypes.Union):
    _fields_ = [("type", c_int), ("xkey", XKeyEvent), ("pad", c_long * 24)]


def parse_hotkey(spec: str) -> tuple[int, str]:
    """Parse specs like 'Ctrl+Shift+S' or 'Print' into (X11 modifier mask, keysym name)."""
    parts = [p.strip() for p in spec.split("+") if p.strip()]
    if not parts:
        return (CONTROL_MASK | SHIFT_MASK, "S")
    mods = 0
    for mod in parts[:-1]:
        low = mod.lower()
        if low in ("ctrl", "control"):
            mods |= CONTROL_MASK
        elif low == "shift":
            mods |= SHIFT_MASK
        elif low in ("alt", "mod1"):
            mods |= MOD1_MASK
        elif low in ("super", "meta", "win", "mod4"):
            mods |= MOD4_MASK
    key = parts[-1]
    key_map = {
        "print": "Print",
        "prtsc": "Print",
        "prtscr": "Print",
        "space": "space",
        "return": "Return",
        "enter": "Return",
        "tab": "Tab",
        "ins": "Insert",
        "insert": "Insert",
        "del": "Delete",
        "delete": "Delete",
        "home": "Home",
        "end": "End",
        "page_up": "Page_Up",
        "pageup": "Page_Up",
        "page_down": "Page_Down",
        "pagedown": "Page_Down",
    }
    low_key = key.lower()
    if low_key in key_map:
        return mods, key_map[low_key]
    if len(key) == 1 and key.isalpha():
        return mods, key.upper()
    if low_key.startswith("f") and low_key[1:].isdigit():
        return mods, f"F{low_key[1:]}"
    return mods, key


def format_hotkey(mods: int, key_name: str) -> str:
    """Format (X11 modifier mask, keysym name) into canonical 'Ctrl+Shift+S' string."""
    parts: list[str] = []
    if mods & CONTROL_MASK:
        parts.append("Ctrl")
    if mods & SHIFT_MASK:
        parts.append("Shift")
    if mods & MOD1_MASK:
        parts.append("Alt")
    if mods & MOD4_MASK:
        parts.append("Super")
    display_map = {
        "space": "Space",
        "Return": "Return",
        "Print": "Print",
    }
    clean_key = display_map.get(key_name, key_name)
    if len(clean_key) == 1 and clean_key.isalpha():
        clean_key = clean_key.upper()
    parts.append(clean_key)
    return "+".join(parts)


def normalize_hotkey(spec: str) -> str:
    """Normalize a hotkey string, returning '' for empty input."""
    cleaned = (spec or "").strip()
    if not cleaned:
        return ""
    mods, key_name = parse_hotkey(cleaned)
    return format_hotkey(mods, key_name)


def gdk_key_to_hotkey_spec(keyval: int, keycode: int, state) -> Optional[str]:
    """Convert a GTK4/GDK key-pressed event into a canonical hotkey string, or None for bare modifiers."""
    import gi

    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk

    raw_name = Gdk.keyval_name(keyval) or ""
    if not raw_name or raw_name in _MODIFIER_KEY_NAMES:
        return None

    mods = 0
    if state & Gdk.ModifierType.CONTROL_MASK:
        mods |= CONTROL_MASK
    if state & Gdk.ModifierType.SHIFT_MASK:
        mods |= SHIFT_MASK
    if state & Gdk.ModifierType.ALT_MASK:
        mods |= MOD1_MASK
    if state & getattr(Gdk.ModifierType, "SUPER_MASK", Gdk.ModifierType.META_MASK):
        mods |= MOD4_MASK

    # Resolve base unshifted key when Shift altered a digit/letter (e.g. Shift+1 -> 'exclam' -> '1')
    key_name = raw_name
    if key_name in _SHIFTED_KEY_FALLBACK:
        key_name = _SHIFTED_KEY_FALLBACK[key_name]
    elif len(key_name) == 1 and key_name.isalpha():
        key_name = key_name.upper()
    else:
        display = Gdk.Display.get_default()
        if display is not None and keycode:
            try:
                ok, keys = display.map_keycode(keycode)
                if ok and keys:
                    base_name = Gdk.keyval_name(keys[0].keyval) or ""
                    if base_name and len(base_name) == 1 and (base_name.isdigit() or base_name.isalpha()):
                        key_name = base_name.upper()
            except Exception:
                pass

    return format_hotkey(mods, key_name)


def _configure_xlib_functions(x11) -> None:
    x11.XOpenDisplay.argtypes = [c_char_p]
    x11.XOpenDisplay.restype = c_void_p
    x11.XCloseDisplay.argtypes = [c_void_p]
    x11.XDefaultRootWindow.argtypes = [c_void_p]
    x11.XDefaultRootWindow.restype = c_ulong
    x11.XStringToKeysym.argtypes = [c_char_p]
    x11.XStringToKeysym.restype = c_ulong
    x11.XKeysymToKeycode.argtypes = [c_void_p, c_ulong]
    x11.XKeysymToKeycode.restype = c_int
    x11.XGrabKey.argtypes = [c_void_p, c_int, c_uint, c_ulong, c_int, c_int, c_int]
    x11.XUngrabKey.argtypes = [c_void_p, c_int, c_uint, c_ulong]
    x11.XPending.argtypes = [c_void_p]
    x11.XPending.restype = c_int
    x11.XNextEvent.argtypes = [c_void_p, ctypes.POINTER(XEventUnion)]
    x11.XSync.argtypes = [c_void_p, c_int]


_ERROR_HANDLER_CB_TYPE = ctypes.CFUNCTYPE(c_int, c_void_p, c_void_p)


@_ERROR_HANDLER_CB_TYPE
def _ignore_x11_error(_dpy, _err) -> int:
    return 0


class X11GlobalHotkeyListener:
    """Listens for a single global hotkey on X11 via XGrabKey in a daemon thread."""

    def __init__(self, hotkey_spec: str, callback: Callable[[], None]) -> None:
        self._spec = hotkey_spec
        self._callback = callback
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> bool:
        try:
            self._x11 = ctypes.CDLL("libX11.so.6")
        except OSError:
            return False
        self._thread = threading.Thread(target=self._run, daemon=True, name="x11-hotkey")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        x11 = self._x11
        _configure_xlib_functions(x11)
        x11.XSetErrorHandler.argtypes = [c_void_p]
        x11.XSetErrorHandler.restype = c_void_p
        ignore_ptr = ctypes.cast(_ignore_x11_error, c_void_p)

        dpy = x11.XOpenDisplay(None)
        if not dpy:
            return
        try:
            root = x11.XDefaultRootWindow(dpy)
            mods, key_name = parse_hotkey(self._spec)
            keysym = x11.XStringToKeysym(key_name.encode("ascii", "ignore"))
            if not keysym:
                keysym = x11.XStringToKeysym(key_name.lower().encode("ascii", "ignore"))
            keycode = x11.XKeysymToKeycode(dpy, keysym)
            if not keycode:
                return

            extra_masks = (0, LOCK_MASK, MOD2_MASK, LOCK_MASK | MOD2_MASK)
            prev_handler = x11.XSetErrorHandler(ignore_ptr)
            try:
                for extra in extra_masks:
                    x11.XGrabKey(dpy, keycode, mods | extra, root, 1, 1, 1)
                x11.XSync(dpy, 0)
            finally:
                x11.XSetErrorHandler(prev_handler)

            ev = XEventUnion()
            while not self._stop.is_set():
                if x11.XPending(dpy) > 0:
                    x11.XNextEvent(dpy, byref(ev))
                    if ev.type == KEY_PRESS and ev.xkey.keycode == keycode:
                        self._callback()
                else:
                    self._stop.wait(0.05)

            prev_handler = x11.XSetErrorHandler(ignore_ptr)
            try:
                for extra in extra_masks:
                    x11.XUngrabKey(dpy, keycode, mods | extra, root)
                x11.XSync(dpy, 0)
            finally:
                x11.XSetErrorHandler(prev_handler)
        finally:
            x11.XCloseDisplay(dpy)


class X11HotkeyManager:
    """Listens for multiple customizable capture hotkeys on X11 via XGrabKey."""

    def __init__(self, bindings: dict[str, str], on_trigger: Callable[[str], None]) -> None:
        self._bindings = dict(bindings)
        self._on_trigger = on_trigger
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._x11 = None

    def start(self) -> bool:
        try:
            self._x11 = ctypes.CDLL("libX11.so.6")
        except OSError:
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="x11-hotkeys")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None

    def reload(self, bindings: dict[str, str]) -> bool:
        self.stop()
        self._bindings = dict(bindings)
        return self.start()

    def _run(self) -> None:
        x11 = self._x11
        if x11 is None:
            return
        _configure_xlib_functions(x11)
        x11.XSetErrorHandler.argtypes = [c_void_p]
        x11.XSetErrorHandler.restype = c_void_p
        ignore_ptr = ctypes.cast(_ignore_x11_error, c_void_p)

        dpy = x11.XOpenDisplay(None)
        if not dpy:
            return
        try:
            root = x11.XDefaultRootWindow(dpy)
            extra_masks = (0, LOCK_MASK, MOD2_MASK, LOCK_MASK | MOD2_MASK)
            grabbed: list[tuple[int, int]] = []
            lookup: dict[tuple[int, int], str] = {}

            prev_handler = x11.XSetErrorHandler(ignore_ptr)
            try:
                for action_id, spec in self._bindings.items():
                    clean = (spec or "").strip()
                    if not clean:
                        continue
                    mods, key_name = parse_hotkey(clean)
                    keysym = x11.XStringToKeysym(key_name.encode("ascii", "ignore"))
                    if not keysym:
                        keysym = x11.XStringToKeysym(key_name.lower().encode("ascii", "ignore"))
                    keycode = x11.XKeysymToKeycode(dpy, keysym)
                    if not keycode:
                        continue
                    lookup[(keycode, mods & MOD_COMPARE_MASK)] = action_id
                    for extra in extra_masks:
                        x11.XGrabKey(dpy, keycode, mods | extra, root, 1, 1, 1)
                    grabbed.append((keycode, mods))
                x11.XSync(dpy, 0)
            finally:
                x11.XSetErrorHandler(prev_handler)

            ev = XEventUnion()
            while not self._stop.is_set():
                if x11.XPending(dpy) > 0:
                    x11.XNextEvent(dpy, byref(ev))
                    if ev.type == KEY_PRESS:
                        action_id = lookup.get((ev.xkey.keycode, ev.xkey.state & MOD_COMPARE_MASK))
                        if action_id:
                            self._on_trigger(action_id)
                else:
                    self._stop.wait(0.05)

            prev_handler = x11.XSetErrorHandler(ignore_ptr)
            try:
                for keycode, mods in grabbed:
                    for extra in extra_masks:
                        x11.XUngrabKey(dpy, keycode, mods | extra, root)
                x11.XSync(dpy, 0)
            finally:
                x11.XSetErrorHandler(prev_handler)
        finally:
            x11.XCloseDisplay(dpy)


def cli_fallback_command(action_id: Optional[str] = None) -> str:
    if action_id:
        return f"snaplin --capture-action {action_id}"
    return "snaplin --capture"
