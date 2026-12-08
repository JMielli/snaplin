"""Display server detection (X11 vs Wayland) and backend selection."""

from __future__ import annotations

import os
from typing import Literal

SessionKind = Literal["x11", "wayland", "headless"]


def detect_session_kind(env: dict[str, str] | None = None) -> SessionKind:
    e = env if env is not None else os.environ
    xdg = (e.get("XDG_SESSION_TYPE") or "").strip().lower()
    if xdg == "wayland":
        return "wayland"
    if xdg == "x11":
        return "x11"
    if e.get("WAYLAND_DISPLAY"):
        return "wayland"
    if e.get("DISPLAY"):
        return "x11"
    return "headless"


def create_capture_backend(preferred: str | None = None):
    kind = (preferred or detect_session_kind()).lower()
    if kind == "x11":
        from snaplin.capture.x11_backend import X11CaptureBackend

        return X11CaptureBackend()
    if kind == "wayland":
        from snaplin.capture.wayland_backend import WaylandPortalBackend

        return WaylandPortalBackend()
    raise RuntimeError("No active X11 or Wayland display session detected.")
