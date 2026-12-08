"""Tests for CaptureStateMachine, session detection, config, and hotkey parsing."""

import tempfile
import unittest
from pathlib import Path

from snaplin.capture.base import CaptureStateMachine
from snaplin.capture.detector import detect_session_kind
from snaplin.capture.hotkeys import CONTROL_MASK, SHIFT_MASK, parse_hotkey
from snaplin.capture.region_overlay import (
    compute_cursor_popover_point,
    compute_monitor_crop,
    local_to_global_rect,
)
from snaplin.capture.window_pos import get_window_position, move_window
from snaplin.config import AppConfig
from snaplin.models.capture_spec import (
    CaptureMode,
    CapturePhase,
    CaptureRequest,
    OutcomeKind,
    SelectionMode,
)
from snaplin.models.frame import CaptureFrame, Rect


def _dummy_frame() -> CaptureFrame:
    return CaptureFrame(width=4, height=4, rgba=bytes([255, 0, 0, 255] * 16), source_kind="test")


class TestCaptureStateMachine(unittest.TestCase):
    def test_instant_fullscreen_capture(self):
        fsm = CaptureStateMachine()
        req = CaptureRequest(mode=CaptureMode.IMAGE, selection=SelectionMode.FULLSCREEN, delay_seconds=0)
        t1 = fsm.start(req)
        self.assertEqual(t1.phase, CapturePhase.CAPTURING)
        self.assertEqual(t1.effect, "perform_capture")

        # Concurrent start ignored while busy
        t_dup = fsm.start(req)
        self.assertEqual(t_dup.effect, "none")

        t2 = fsm.on_frame_captured(_dummy_frame())
        self.assertEqual(t2.phase, CapturePhase.IDLE)
        self.assertEqual(t2.effect, "deliver_outcome")
        self.assertIsNotNone(t2.outcome)
        self.assertEqual(t2.outcome.kind, OutcomeKind.FRAME)

    def test_region_selection_with_delay_and_cancel(self):
        fsm = CaptureStateMachine()
        req = CaptureRequest(mode=CaptureMode.ALL_IN_ONE, selection=SelectionMode.REGION, delay_seconds=3)
        self.assertEqual(fsm.start(req).phase, CapturePhase.SELECTING)

        t2 = fsm.on_selection_confirmed(rect=Rect(10, 20, 100, 80))
        self.assertEqual(t2.phase, CapturePhase.COUNTDOWN)
        self.assertEqual(t2.effect, "start_countdown")

        t3 = fsm.on_cancel()
        self.assertEqual(t3.phase, CapturePhase.IDLE)
        self.assertEqual(t3.outcome.kind, OutcomeKind.CANCELLED)

    def test_portal_session_always_passes_through_closing(self):
        fsm = CaptureStateMachine()
        req = CaptureRequest(mode=CaptureMode.IMAGE, selection=SelectionMode.FULLSCREEN, delay_seconds=2)
        t1 = fsm.start(req, needs_permission=True)
        self.assertEqual(t1.phase, CapturePhase.AWAITING_PERMISSION)

        t2 = fsm.on_permission_granted()
        self.assertEqual(t2.phase, CapturePhase.COUNTDOWN)

        t3 = fsm.on_cancel()
        self.assertEqual(t3.phase, CapturePhase.CLOSING)
        self.assertEqual(t3.effect, "close_session")

        t4 = fsm.on_session_closed()
        self.assertEqual(t4.phase, CapturePhase.IDLE)
        self.assertEqual(t4.outcome.kind, OutcomeKind.CANCELLED)

    def test_portal_denied_and_error(self):
        fsm = CaptureStateMachine()
        req = CaptureRequest(selection=SelectionMode.FULLSCREEN)
        fsm.start(req, needs_permission=True)
        self.assertEqual(fsm.on_denied("User rejected").phase, CapturePhase.CLOSING)
        res = fsm.on_session_closed()
        self.assertEqual(res.outcome.kind, OutcomeKind.DENIED)

        fsm.start(req, needs_permission=True)
        fsm.on_permission_granted()
        self.assertEqual(fsm.on_error("PipeWire timeout").phase, CapturePhase.CLOSING)
        res2 = fsm.on_session_closed()
        self.assertEqual(res2.outcome.kind, OutcomeKind.FAILED)

    def test_session_detection(self):
        self.assertEqual(detect_session_kind({"XDG_SESSION_TYPE": "x11"}), "x11")
        self.assertEqual(detect_session_kind({"XDG_SESSION_TYPE": "wayland"}), "wayland")
        self.assertEqual(detect_session_kind({"WAYLAND_DISPLAY": "wayland-0"}), "wayland")
        self.assertEqual(detect_session_kind({"DISPLAY": ":0"}), "x11")
        self.assertEqual(detect_session_kind({}), "headless")

    def test_config_roundtrip_and_hotkey(self):
        mods, key = parse_hotkey("Ctrl+Shift+S")
        self.assertEqual(mods, CONTROL_MASK | SHIFT_MASK)
        self.assertEqual(key, "S")
        self.assertEqual(parse_hotkey("Print"), (0, "Print"))

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            cfg = AppConfig(theme="light", delay_seconds=4)
            cfg.save(p)
            loaded = AppConfig.load(p)
            self.assertEqual(loaded.theme, "light")
            self.assertEqual(loaded.delay_seconds, 4)
            self.assertGreaterEqual(len(loaded.profiles), 4)

    def test_multimonitor_crop_and_global_translation(self):
        # Dual 1920x1080 monitors combined into 3840x1080 root frame
        mon0 = compute_monitor_crop(Rect(0, 0, 1920, 1080), 3840, 1080)
        mon1 = compute_monitor_crop(Rect(1920, 0, 1920, 1080), 3840, 1080)
        self.assertEqual(mon0, Rect(0, 0, 1920, 1080))
        self.assertEqual(mon1, Rect(1920, 0, 1920, 1080))

        # Dragged region on Monitor 1 translates cleanly to global X11 desktop coords
        g = local_to_global_rect(Rect(100, 50, 400, 300), mon1)
        self.assertEqual(g, Rect(2020, 50, 400, 300))

    def test_cursor_popover_point_and_window_pos_safety(self):
        self.assertEqual(compute_cursor_popover_point(960, 540, 1920, 1080, 1920, 1080), (960, 540))
        self.assertEqual(compute_cursor_popover_point(500, 250, 1000, 500, 2000, 1000), (1000, 500))
        self.assertEqual(compute_cursor_popover_point(-20, 9999, 1000, 500, 800, 600), (0, 599))

        # Headless / unmapped safety checks
        self.assertIsNone(get_window_position(None))
        self.assertFalse(move_window(None, 120, 240))


if __name__ == "__main__":
    unittest.main()
