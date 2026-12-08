"""Pure GTK-free CaptureStateMachine and CaptureBackend protocol."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol

from snaplin.models.capture_spec import (
    CaptureOutcome,
    CapturePhase,
    CaptureRequest,
    OutcomeKind,
)
from snaplin.models.frame import CaptureFrame, Rect


@dataclass(frozen=True)
class WindowInfo:
    window_id: int
    title: str
    rect: Rect


@dataclass(frozen=True)
class MonitorInfo:
    name: str
    rect: Rect
    primary: bool = False
    scale: float = 1.0


class CaptureBackend(Protocol):
    @property
    def name(self) -> str: ...

    def list_monitors(self) -> list[MonitorInfo]: ...

    def list_windows(self) -> list[WindowInfo]: ...

    def capture_fullscreen(self, include_cursor: bool = True) -> CaptureFrame: ...

    def capture_region(self, rect: Rect, include_cursor: bool = True) -> CaptureFrame: ...

    def capture_window(self, window_id: int, include_cursor: bool = True) -> CaptureFrame: ...


@dataclass(frozen=True)
class TransitionResult:
    phase: CapturePhase
    effect: str  # none | hide_and_select | request_permission | start_countdown | perform_capture | close_session | deliver_outcome
    outcome: Optional[CaptureOutcome] = None


class CaptureStateMachine:
    """Deterministic capture lifecycle ensuring single active capture & clean closing."""

    def __init__(self) -> None:
        self.phase: CapturePhase = CapturePhase.IDLE
        self.active_request: Optional[CaptureRequest] = None
        self._has_open_session: bool = False
        self._pending_outcome: Optional[CaptureOutcome] = None

    def start(self, request: CaptureRequest, *, needs_permission: bool = False) -> TransitionResult:
        if self.phase != CapturePhase.IDLE:
            return TransitionResult(self.phase, "none")
        self.active_request = request
        self._pending_outcome = None
        if needs_permission:
            self.phase = CapturePhase.AWAITING_PERMISSION
            self._has_open_session = True
            return TransitionResult(self.phase, "request_permission")
        if request.selection.value in ("region", "window") and request.region is None and request.window_id is None:
            self.phase = CapturePhase.SELECTING
            return TransitionResult(self.phase, "hide_and_select")
        if request.delay_seconds > 0:
            self.phase = CapturePhase.COUNTDOWN
            return TransitionResult(self.phase, "start_countdown")
        self.phase = CapturePhase.CAPTURING
        return TransitionResult(self.phase, "perform_capture")

    def on_selection_confirmed(self, rect: Optional[Rect] = None, window_id: Optional[int] = None) -> TransitionResult:
        if self.phase != CapturePhase.SELECTING or self.active_request is None:
            return TransitionResult(self.phase, "none")
        req = self.active_request
        self.active_request = CaptureRequest(
            mode=req.mode,
            selection=req.selection,
            delay_seconds=req.delay_seconds,
            include_cursor=req.include_cursor,
            preview_in_editor=req.preview_in_editor,
            copy_to_clipboard=req.copy_to_clipboard,
            region=rect if rect is not None else req.region,
            window_id=window_id if window_id is not None else req.window_id,
            record_mic=req.record_mic,
            record_system_audio=req.record_system_audio,
        )
        if self.active_request.delay_seconds > 0:
            self.phase = CapturePhase.COUNTDOWN
            return TransitionResult(self.phase, "start_countdown")
        self.phase = CapturePhase.CAPTURING
        return TransitionResult(self.phase, "perform_capture")

    def on_permission_granted(self) -> TransitionResult:
        if self.phase != CapturePhase.AWAITING_PERMISSION or self.active_request is None:
            return TransitionResult(self.phase, "none")
        if self.active_request.delay_seconds > 0:
            self.phase = CapturePhase.COUNTDOWN
            return TransitionResult(self.phase, "start_countdown")
        self.phase = CapturePhase.CAPTURING
        return TransitionResult(self.phase, "perform_capture")

    def on_countdown_finished(self) -> TransitionResult:
        if self.phase != CapturePhase.COUNTDOWN:
            return TransitionResult(self.phase, "none")
        self.phase = CapturePhase.CAPTURING
        return TransitionResult(self.phase, "perform_capture")

    def on_frame_captured(self, frame: CaptureFrame) -> TransitionResult:
        if self.phase != CapturePhase.CAPTURING:
            return TransitionResult(self.phase, "none")
        return self._finish(CaptureOutcome(OutcomeKind.FRAME, frame=frame))

    def on_cancel(self) -> TransitionResult:
        if self.phase == CapturePhase.IDLE:
            return TransitionResult(self.phase, "none")
        return self._finish(CaptureOutcome(OutcomeKind.CANCELLED))

    def on_denied(self, reason: str = "Permission denied by desktop portal") -> TransitionResult:
        if self.phase == CapturePhase.IDLE:
            return TransitionResult(self.phase, "none")
        return self._finish(CaptureOutcome(OutcomeKind.DENIED, reason=reason))

    def on_error(self, reason: str) -> TransitionResult:
        if self.phase == CapturePhase.IDLE:
            return TransitionResult(self.phase, "none")
        return self._finish(CaptureOutcome(OutcomeKind.FAILED, reason=reason))

    def on_session_closed(self) -> TransitionResult:
        if self.phase != CapturePhase.CLOSING:
            return TransitionResult(self.phase, "none")
        outcome = self._pending_outcome
        self._pending_outcome = None
        self._has_open_session = False
        self.active_request = None
        self.phase = CapturePhase.IDLE
        return TransitionResult(self.phase, "deliver_outcome", outcome=outcome)

    def _finish(self, outcome: CaptureOutcome) -> TransitionResult:
        if self._has_open_session:
            self._pending_outcome = outcome
            self.phase = CapturePhase.CLOSING
            return TransitionResult(self.phase, "close_session")
        self.active_request = None
        self.phase = CapturePhase.IDLE
        return TransitionResult(self.phase, "deliver_outcome", outcome=outcome)
