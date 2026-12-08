"""Capture mode, selection mode, request, and outcome domain types (aligned with REA findings)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

from snaplin.models.frame import CaptureFrame, Rect


class CaptureMode(str, Enum):
    ALL_IN_ONE = "all_in_one"
    IMAGE = "image"
    VIDEO = "video"


class SelectionMode(str, Enum):
    REGION = "region"
    WINDOW = "window"
    FULLSCREEN = "fullscreen"
    SCROLLING = "scrolling"


class CapturePhase(str, Enum):
    IDLE = "idle"
    SELECTING = "selecting"
    AWAITING_PERMISSION = "awaiting_permission"
    COUNTDOWN = "countdown"
    CAPTURING = "capturing"
    CLOSING = "closing"


class OutcomeKind(str, Enum):
    FRAME = "frame"
    VIDEO_READY = "video_ready"
    CANCELLED = "cancelled"
    DENIED = "denied"
    FAILED = "failed"


@dataclass(frozen=True)
class CaptureRequest:
    mode: CaptureMode = CaptureMode.ALL_IN_ONE
    selection: SelectionMode = SelectionMode.REGION
    delay_seconds: int = 0
    include_cursor: bool = True
    preview_in_editor: bool = True
    copy_to_clipboard: bool = False
    region: Optional[Rect] = None
    window_id: Optional[int] = None
    monitor_index: Optional[int] = None
    record_mic: bool = True
    record_system_audio: bool = False


@dataclass(frozen=True)
class CaptureOutcome:
    kind: OutcomeKind
    frame: Optional[CaptureFrame] = None
    video_path: Optional[str] = None
    reason: str = ""
