"""Tests for recording HUD edge docking, live mic muting, recording shortcuts, and .agents skills."""

import tempfile
import time
import unittest
from pathlib import Path

from snaplin.capture.base import MonitorInfo
from snaplin.capture.window_pos import compute_hud_orientation
from snaplin.main import resolve_recording_shortcut_action
from snaplin.models.frame import Rect
from snaplin.video.recorder import RecordingSpec, ScreenVideoRecorder


class TestRecordingHudAndShortcuts(unittest.TestCase):
    def test_hud_orientation_left_right_center_and_hysteresis(self):
        mons = [
            MonitorInfo(name="DP-1", rect=Rect(0, 0, 1920, 1080), primary=True),
            MonitorInfo(name="HDMI-1", rect=Rect(1920, 0, 1920, 1080), primary=False),
        ]

        # Centered on primary monitor -> horizontal
        self.assertEqual(
            compute_hud_orientation(760, 100, 340, 56, mons, current_orientation="horizontal"),
            ("horizontal", None),
        )

        # Touching left edge -> vertical left
        self.assertEqual(
            compute_hud_orientation(10, 200, 340, 56, mons, current_orientation="horizontal"),
            ("vertical", "left"),
        )

        # Touching right edge of primary monitor -> vertical right
        self.assertEqual(
            compute_hud_orientation(1600, 200, 340, 56, mons, current_orientation="horizontal"),
            ("vertical", "right"),
        )

        # Hysteresis: when already vertical at x=40 (< release_margin=56), stay vertical
        self.assertEqual(
            compute_hud_orientation(40, 200, 80, 220, mons, current_orientation="vertical"),
            ("vertical", "left"),
        )

        # Moving away past release_margin -> reverts to horizontal
        self.assertEqual(
            compute_hud_orientation(120, 200, 80, 220, mons, current_orientation="vertical"),
            ("horizontal", None),
        )

        # Secondary monitor right edge (1920 + 1920 = 3840)
        self.assertEqual(
            compute_hud_orientation(3510, 200, 340, 56, mons, current_orientation="horizontal"),
            ("vertical", "right"),
        )

    def test_recording_shortcut_resolution(self):
        # When NOT recording
        self.assertEqual(resolve_recording_shortcut_action("recording_pause", is_recording=False), "noop")
        self.assertEqual(resolve_recording_shortcut_action("recording_stop", is_recording=False), "noop")
        self.assertEqual(resolve_recording_shortcut_action("video_region", is_recording=False), "start_capture")
        self.assertEqual(resolve_recording_shortcut_action("all_in_one", is_recording=False), "start_capture")

        # When recording IS active
        self.assertEqual(resolve_recording_shortcut_action("recording_pause", is_recording=True), "toggle_pause")
        self.assertEqual(resolve_recording_shortcut_action("recording_stop", is_recording=True), "stop_recording")
        self.assertEqual(resolve_recording_shortcut_action("video_region", is_recording=True), "toggle_pause")
        self.assertEqual(resolve_recording_shortcut_action("video_fullscreen", is_recording=True), "toggle_pause")
        self.assertEqual(resolve_recording_shortcut_action("all_in_one", is_recording=True), "toggle_pause")
        self.assertEqual(resolve_recording_shortcut_action("quick_capture", is_recording=True), "toggle_pause")
        self.assertEqual(resolve_recording_shortcut_action("image_region", is_recording=True), "start_capture")

    def test_live_mic_mute_toggle_in_worker(self):
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "mic_toggle.mp4"
            desc = (
                f'mp4mux name=mux ! filesink location="{mp4}" '
                "videotestsrc name=vsrc is-live=true do-timestamp=true ! "
                "video/x-raw,width=320,height=240,framerate=30/1 ! "
                "videoconvert ! video/x-raw,format=I420 ! queue ! "
                "x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=2000 ! "
                "video/x-h264,profile=constrained-baseline ! queue ! mux. "
                "audiotestsrc name=asrc is-live=true do-timestamp=true ! "
                "volume name=micvol mute=false ! audioconvert ! audioresample ! "
                "audio/x-raw,rate=44100,channels=2 ! queue ! avenc_aac bitrate=128000 ! aacparse ! queue ! mux."
            )
            rec = ScreenVideoRecorder(RecordingSpec(output_path=mp4, record_mic=True), custom_pipeline_desc=desc)
            rec.start()
            self.assertTrue(rec.has_audio_track)
            self.assertFalse(rec.mic_muted)
            time.sleep(0.4)
            self.assertTrue(rec.set_mic_muted(True))
            self.assertTrue(rec.mic_muted)
            time.sleep(0.4)
            self.assertTrue(rec.set_mic_muted(False))
            self.assertFalse(rec.mic_muted)
            time.sleep(0.4)
            out = rec.stop()
            self.assertTrue(out.exists())
            self.assertGreater(out.stat().st_size, 5_000)

    def test_project_agents_skills_valid(self):
        root = Path(__file__).resolve().parent.parent / ".agents" / "skills"
        expected = {
            "snaplin-button-standards",
            "snaplin-reuse-components",
            "snaplin-tdd-testing",
        }
        for name in expected:
            skill_md = root / name / "SKILL.md"
            self.assertTrue(skill_md.exists(), f"Missing {skill_md}")
            text = skill_md.read_text(encoding="utf-8")
            lines = text.splitlines()
            self.assertLess(len(lines), 500)
            self.assertTrue(text.startswith("---\n"))
            self.assertIn(f"name: {name}", text)
            self.assertIn("description:", text)


if __name__ == "__main__":
    unittest.main()
