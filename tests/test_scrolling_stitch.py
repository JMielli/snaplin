"""Tests for vertical scrolling stitcher and GStreamer pipeline builder."""

import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from PIL import Image, ImageDraw

from snaplin.models.frame import CaptureFrame, Rect
from snaplin.ui.video_editor_widget import unpack_rgba_buffer
from snaplin.video.recorder import (
    RecordingSpec,
    ScreenVideoRecorder,
    build_gst_pipeline_description,
    disable_unstable_vaapi_plugins,
    export_video_to_gif,
    extract_video_frame,
    probe_video_info,
)
from snaplin.video.scrolling import estimate_vertical_shift, stitch_vertical_frames


class TestScrollingAndVideo(unittest.TestCase):
    def _build_tall_document(self, width: int = 300, height: int = 700) -> Image.Image:
        img = Image.new("RGBA", (width, height), (250, 250, 252, 255))
        draw = ImageDraw.Draw(img)
        # Distinct non-repeating rows (unique colored bars & patterns every 25px)
        for i in range(0, height, 25):
            r = (i * 37) % 210 + 20
            g = (i * 73 + 50) % 210 + 20
            b = (i * 19 + 100) % 210 + 20
            draw.rectangle([20, i + 4, 20 + ((i * 13) % 220) + 30, i + 18], fill=(r, g, b, 255))
        return img

    def test_exact_vertical_shift_and_stitching(self):
        tall = self._build_tall_document(300, 680)
        viewport_h = 260
        step_dy = 120
        offsets = [0, 120, 240, 360]  # covers 0..620
        frames = [
            CaptureFrame.from_pil(tall.crop((0, y, 300, y + viewport_h)), source_kind="test")
            for y in offsets
        ]

        # Identical frame -> shift 0
        self.assertEqual(estimate_vertical_shift(frames[0].to_pil(), frames[0].to_pil()), 0)

        # Consecutive frames -> exact shift 120
        for i in range(len(frames) - 1):
            dy = estimate_vertical_shift(frames[i].to_pil(), frames[i + 1].to_pil())
            self.assertEqual(dy, step_dy)

        stitched = stitch_vertical_frames(frames)
        self.assertEqual(stitched.width, 300)
        self.assertEqual(stitched.height, offsets[-1] + viewport_h)

        # Verify pixel identity against the original tall ground truth
        expected = tall.crop((0, 0, 300, stitched.height))
        self.assertEqual(stitched.to_pil().tobytes(), expected.tobytes())

    def test_unscrolled_window_with_blank_bottom_and_cursor_never_duplicates(self):
        # Simulate a terminal/browser window with textured top, blank dark bottom, and small blinking caret
        base = Image.new("RGBA", (320, 260), (24, 26, 30, 255))
        draw = ImageDraw.Draw(base)
        for y in range(20, 120, 18):
            draw.rectangle([20, y, 240, y + 8], fill=(180, 190, 200, 255))
        f1 = CaptureFrame.from_pil(base, source_kind="test")

        # Frame 2: identical window except a blinking cursor + clock pixel change
        base2 = base.copy()
        d2 = ImageDraw.Draw(base2)
        d2.rectangle([244, 100, 252, 114], fill=(255, 255, 255, 255))
        d2.rectangle([280, 4, 315, 16], fill=(90, 95, 105, 255))
        f2 = CaptureFrame.from_pil(base2, source_kind="test")

        self.assertEqual(estimate_vertical_shift(f1.to_pil(), f2.to_pil()), 0)
        stitched = stitch_vertical_frames([f1, f2, f1, f2])
        self.assertEqual(stitched.height, 260)  # Must NEVER duplicate!

    def test_gstreamer_pipeline_descriptions(self):
        # X11 odd-width region gets even-aligned cleanly
        x11_desc = build_gst_pipeline_description(
            RecordingSpec(
                output_path=Path("/tmp/test_x11.mp4"),
                backend="x11",
                region=Rect(10, 20, 641, 481),
                fps=30,
                record_mic=True,
            )
        )
        self.assertIn("ximagesrc name=vsrc use-damage=false do-timestamp=true", x11_desc)
        self.assertIn("startx=10 starty=20 endx=649 endy=499", x11_desc)
        self.assertIn("mp4mux name=mux !", x11_desc)
        self.assertNotIn("faststart=true", x11_desc)
        self.assertIn("volume name=micvol mute=false", x11_desc)

        x11_muted = build_gst_pipeline_description(
            RecordingSpec(output_path=Path("/tmp/test_muted.mp4"), backend="x11", record_mic=True),
            include_audio=True,
            mic_muted=True,
        )
        self.assertIn("volume name=micvol mute=true", x11_muted)

        wl_desc = build_gst_pipeline_description(
            RecordingSpec(
                output_path=Path("/tmp/test_wl.mp4"),
                backend="wayland",
                pipewire_fd=12,
                pipewire_node_id=55,
                record_mic=False,
            )
        )
        self.assertIn("pipewiresrc name=vsrc fd=12 path=55", wl_desc)
        self.assertNotIn("pulsesrc", wl_desc)

    def test_live_recorder_produces_playable_mp4_frame_and_gif(self):
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "live.mp4"
            gif = Path(td) / "live.gif"
            desc = (
                f'mp4mux name=mux ! filesink location="{mp4}" '
                "videotestsrc name=vsrc is-live=true do-timestamp=true ! "
                "video/x-raw,width=320,height=240,framerate=30/1 ! "
                "videoconvert ! video/x-raw,format=I420 ! queue ! "
                "x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=2000 ! "
                "video/x-h264,profile=main ! queue ! mux. "
                "audiotestsrc name=asrc is-live=true do-timestamp=true ! "
                "audioconvert ! audioresample ! queue ! avenc_aac bitrate=128000 ! aacparse ! queue ! mux."
            )
            rec = ScreenVideoRecorder(RecordingSpec(output_path=mp4), custom_pipeline_desc=desc)
            rec.start()
            time.sleep(1.2)
            out = rec.stop()
            self.assertEqual(out, mp4)
            self.assertGreater(mp4.stat().st_size, 10_000)

            raw_mp4 = mp4.read_bytes()
            moov_pos = raw_mp4.find(b"moov")
            mdat_pos = raw_mp4.find(b"mdat")
            self.assertNotEqual(moov_pos, -1)
            self.assertNotEqual(mdat_pos, -1)
            self.assertLess(moov_pos, mdat_pos)

            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,codec_type", "-of", "compact", str(mp4)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("codec_name=h264", probe.stdout)
            self.assertIn("codec_name=aac", probe.stdout)

            frame = extract_video_frame(mp4, timestamp_sec=0.1)
            self.assertEqual((frame.width, frame.height), (320, 240))

            export_video_to_gif(mp4, gif, fps=8, width=160)
            self.assertTrue(gif.read_bytes().startswith(b"GIF8"))

    def test_worker_recorder_pause_resume_stop_lifecycle(self):
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "paused_resume.mp4"
            desc = (
                f'mp4mux name=mux ! filesink location="{mp4}" '
                "videotestsrc name=vsrc is-live=true do-timestamp=true ! "
                "video/x-raw,width=320,height=240,framerate=30/1 ! "
                "videoconvert ! video/x-raw,format=I420 ! queue ! "
                "x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=2000 ! "
                "video/x-h264,profile=main ! queue ! mux."
            )
            rec = ScreenVideoRecorder(RecordingSpec(output_path=mp4, record_mic=False), custom_pipeline_desc=desc)
            rec.start()
            self.assertEqual(rec.state, "recording")
            time.sleep(0.5)
            rec.pause()
            self.assertEqual(rec.state, "paused")
            time.sleep(0.3)
            rec.resume()
            self.assertEqual(rec.state, "recording")
            time.sleep(0.5)
            out = rec.stop()
            self.assertEqual(rec.state, "stopped")
            self.assertEqual(out, mp4)
            self.assertGreater(mp4.stat().st_size, 5_000)
            info = probe_video_info(mp4)
            self.assertTrue(info.has_audio)

    def test_disable_vaapi_and_unpack_rgba_buffer_strides(self):
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        disable_unstable_vaapi_plugins()
        feat = Gst.ElementFactory.find("vaapidecodebin")
        if feat is not None:
            self.assertEqual(int(feat.get_rank()), 0)

        # Tight packing
        tight = bytes(range(16))
        self.assertEqual(unpack_rgba_buffer(tight, 2, 2), tight)

        # Padded stride + non-zero offset (2x2 RGBA = 8 bytes per row, stride=12, offset=4)
        row0 = bytes([1, 2, 3, 4, 5, 6, 7, 8])
        row1 = bytes([9, 10, 11, 12, 13, 14, 15, 16])
        padded = b"\x00" * 4 + row0 + b"\xff" * 4 + row1 + b"\xaa" * 4
        unpacked = unpack_rgba_buffer(padded, 2, 2, stride=12, offset=4)
        self.assertEqual(unpacked, row0 + row1)
        self.assertIsNone(unpack_rgba_buffer(b"\x00\x01", 2, 2))


if __name__ == "__main__":
    unittest.main()
