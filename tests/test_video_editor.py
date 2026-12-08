"""Tests for embedded video editing (probe, trim, middle-cut), timeline math, and cursor texture."""

import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from snaplin.capture.region_overlay import build_crosshair_cursor_rgba
from snaplin.ui.exports_view import ExportJobStore
from snaplin.ui.video_editor_widget import (
    TRACK_BAR_Y,
    TRIM_LANE_BOTTOM,
    choose_ruler_step,
    clamp_trim_range,
    format_ruler_tick,
    format_timecode,
    pick_timeline_drag_target,
    pixel_to_time,
    time_to_pixel,
)
from snaplin.video.recorder import (
    RecordingSpec,
    ScreenVideoRecorder,
    compress_video,
    cut_video_segment,
    estimate_compressed_size_bytes,
    format_file_size,
    probe_video_info,
    trim_video,
)


class TestVideoEditorAndCursor(unittest.TestCase):
    def test_timeline_math_and_clamping(self):
        self.assertEqual(format_timecode(65.4), "01:05.4")
        self.assertAlmostEqual(time_to_pixel(5.0, 10.0, 20.0, 200.0), 120.0)
        self.assertAlmostEqual(pixel_to_time(120.0, 10.0, 20.0, 200.0), 5.0)
        self.assertEqual(clamp_trim_range(-2.0, 15.0, 10.0), (0.0, 10.0))
        lo, hi = clamp_trim_range(8.0, 7.0, 10.0, min_gap=0.2)
        self.assertAlmostEqual(lo, 8.0)
        self.assertAlmostEqual(hi, 8.2)
        self.assertEqual(format_ruler_tick(125.0), "02:05")
        self.assertGreaterEqual(choose_ruler_step(30.0, 400.0), 5.0)
        self.assertIn("MB", format_file_size(2 * 1024 * 1024))

        # Grabbing IN/OUT pills in dedicated upper lane works even when playhead is at 00:00 (in_x == pos_x)
        self.assertEqual(pick_timeline_drag_target(30.0, 12.0, in_x=28.0, out_x=400.0, pos_x=28.0), "in")
        self.assertEqual(pick_timeline_drag_target(395.0, 12.0, in_x=28.0, out_x=400.0, pos_x=400.0), "out")
        # Clicking on the track bar itself NEVER grabs IN/OUT even directly at in_x / out_x
        self.assertEqual(pick_timeline_drag_target(28.0, TRACK_BAR_Y + 6.0, in_x=28.0, out_x=400.0, pos_x=100.0), "playhead")
        self.assertEqual(pick_timeline_drag_target(400.0, TRACK_BAR_Y + 6.0, in_x=28.0, out_x=400.0, pos_x=100.0), "playhead")
        self.assertEqual(pick_timeline_drag_target(200.0, TRIM_LANE_BOTTOM + 4.0, in_x=28.0, out_x=400.0, pos_x=100.0), "playhead")

    def test_crosshair_cursor_rgba_texture(self):
        w, h, rgba = build_crosshair_cursor_rgba(56)
        self.assertEqual((w, h), (56, 56))
        self.assertEqual(len(rgba), 56 * 56 * 4)
        # Center pixel (28, 28) should be opaque vivid orange-red
        off = (28 * 56 + 28) * 4
        r, g, b, a = rgba[off : off + 4]
        self.assertGreater(a, 200)
        self.assertGreater(r, 180)
        # Corner pixel (0, 0) should be fully transparent
        self.assertEqual(rgba[3], 0)

    def test_probe_trim_and_middle_cut_mp4(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src.mp4"
            trimmed = Path(td) / "trimmed.mp4"
            cut = Path(td) / "cut.mp4"
            desc = (
                f'mp4mux name=mux ! filesink location="{src}" '
                "videotestsrc name=vsrc is-live=true do-timestamp=true ! "
                "video/x-raw,width=320,height=240,framerate=30/1 ! "
                "videoconvert ! video/x-raw,format=I420 ! queue ! "
                "x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=2000 ! "
                "video/x-h264,profile=main ! queue ! mux. "
                "audiotestsrc name=asrc is-live=true do-timestamp=true ! "
                "audioconvert ! audioresample ! queue ! avenc_aac bitrate=128000 ! aacparse ! queue ! mux."
            )
            rec = ScreenVideoRecorder(RecordingSpec(output_path=src), custom_pipeline_desc=desc)
            rec.start()
            time.sleep(2.6)
            rec.stop()

            info = probe_video_info(src)
            self.assertEqual((info.width, info.height), (320, 240))
            self.assertTrue(info.has_audio)
            self.assertGreater(info.duration_sec, 2.0)

            # Trim [0.3, 1.5] -> ~1.2s
            trim_video(src, trimmed, 0.3, 1.5)
            t_info = probe_video_info(trimmed)
            self.assertGreater(t_info.duration_sec, 0.8)
            self.assertLess(t_info.duration_sec, 1.8)

            # Middle cut: remove [0.6, 1.4] -> duration shrinks by ~0.8s
            cut_video_segment(src, cut, 0.6, 1.4)
            c_info = probe_video_info(cut)
            self.assertTrue(c_info.has_audio)
            self.assertGreater(c_info.duration_sec, 0.8)
            self.assertLess(c_info.duration_sec, info.duration_sec - 0.4)

            # Compression estimates & actual MP4 compression
            orig_b, est_orig = estimate_compressed_size_bytes(src, "original", info=info)
            _, est_high = estimate_compressed_size_bytes(src, "high", info=info)
            _, est_med = estimate_compressed_size_bytes(src, "medium", info=info)
            _, est_comp = estimate_compressed_size_bytes(src, "compact", info=info)
            self.assertEqual(orig_b, est_orig)
            self.assertGreaterEqual(est_orig, est_high)
            self.assertGreaterEqual(est_high, est_med)
            self.assertGreaterEqual(est_med, est_comp)

            comp_out = Path(td) / "compact.mp4"
            _, b_orig, b_final = compress_video(src, comp_out, "compact")
            self.assertEqual(b_orig, orig_b)
            self.assertLess(b_final, b_orig)
            self.assertGreater(probe_video_info(comp_out).duration_sec, 1.8)

            # Verify universal WhatsApp/Discord/browser compatibility on compressed MP4
            probe_comp = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_name,profile,pix_fmt,has_b_frames,refs,level,channels,sample_rate",
                    "-of",
                    "compact",
                    str(comp_out),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertIn("profile=Constrained Baseline", probe_comp.stdout)
            self.assertIn("pix_fmt=yuv420p", probe_comp.stdout)
            self.assertIn("has_b_frames=0", probe_comp.stdout)
            self.assertIn("refs=1", probe_comp.stdout)
            self.assertIn("codec_name=aac", probe_comp.stdout)
            self.assertIn("channels=2", probe_comp.stdout)
            self.assertIn("sample_rate=44100", probe_comp.stdout)

            raw_comp = comp_out.read_bytes()
            moov_pos = raw_comp.find(b"moov")
            mdat_pos = raw_comp.find(b"mdat")
            self.assertNotEqual(moov_pos, -1)
            self.assertNotEqual(mdat_pos, -1)
            self.assertLess(moov_pos, mdat_pos)

            # Verify GStreamer PAUSED preroll & paused seek deliver RGBA preview frames via new-preroll
            import gi

            gi.require_version("Gst", "1.0")
            from gi.repository import Gst

            Gst.init(None)
            preroll_frames = []
            playbin = Gst.ElementFactory.make("playbin", None)
            vsink_bin = Gst.parse_bin_from_description(
                "videoconvert ! video/x-raw,format=RGBA ! appsink name=vsink emit-signals=true max-buffers=1 drop=true sync=true",
                True,
            )
            appsink = vsink_bin.get_by_name("vsink")

            def on_preroll(sink):
                s = sink.emit("pull-preroll")
                if s is not None:
                    c = s.get_caps().get_structure(0)
                    preroll_frames.append((c.get_value("width"), c.get_value("height")))
                return Gst.FlowReturn.OK

            appsink.connect("new-preroll", on_preroll)
            playbin.set_property("video-sink", vsink_bin)
            playbin.set_property("audio-sink", Gst.ElementFactory.make("fakesink", None))
            playbin.set_property("uri", src.resolve().as_uri())
            try:
                playbin.set_state(Gst.State.PAUSED)
                playbin.get_state(3 * Gst.SECOND)
                self.assertGreaterEqual(len(preroll_frames), 1)
                self.assertEqual(preroll_frames[-1], (320, 240))
                before = len(preroll_frames)
                ok = playbin.seek_simple(
                    Gst.Format.TIME,
                    Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE,
                    int(1.0 * Gst.SECOND),
                )
                self.assertTrue(ok)
                playbin.get_state(3 * Gst.SECOND)
                self.assertGreater(len(preroll_frames), before)
            finally:
                appsink.set_property("emit-signals", False)
                playbin.set_state(Gst.State.NULL)

    def test_export_job_store_lifecycle_and_css(self):
        store = ExportJobStore()
        self.assertEqual(store.active_count(), 0)
        self.assertFalse(store.has_active_jobs())

        j1 = store.start_job("Demo Video", Path("/tmp/demo_medium.mp4"), "mp4", "Equilibrado", orig_bytes=10_000)
        j2 = store.start_job("Demo GIF", Path("/tmp/demo.gif"), "gif", "GIF", orig_bytes=8_000)
        j3 = store.start_job("Broken", Path("/tmp/bad.mp4"), "mp4", "Compacto", orig_bytes=5_000)
        self.assertEqual(store.active_count(), 3)
        self.assertTrue(store.has_active_jobs())

        store.complete_job(j1.job_id, final_bytes=4_200)
        self.assertEqual(j1.status, "done")
        self.assertEqual(j1.final_bytes, 4_200)
        self.assertEqual(store.active_count(), 2)

        store.fail_job(j3.job_id, "ffmpeg error")
        self.assertEqual(j3.status, "error")
        self.assertEqual(j3.error_message, "ffmpeg error")
        self.assertEqual(store.active_count(), 1)
        self.assertTrue(store.has_active_jobs())

        removed = store.clear_finished()
        self.assertEqual(removed, 2)
        self.assertEqual([j.job_id for j in store.list_jobs()], [j2.job_id])

        store.complete_job(j2.job_id, final_bytes=1_500)
        self.assertEqual(store.active_count(), 0)
        self.assertFalse(store.has_active_jobs())

        css_path = Path(__file__).resolve().parent.parent / "snaplin" / "ui" / "style.css"
        css = css_path.read_text(encoding="utf-8")
        self.assertIn(".export-tab-running", css)
        self.assertIn(".exports-job-card", css)


if __name__ == "__main__":
    unittest.main()
