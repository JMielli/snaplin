"""Tests for embedded video editing (probe, trim, middle-cut), timeline math, and cursor texture."""

import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from snaplin.capture.region_overlay import build_crosshair_cursor_rgba
from snaplin.editor.renderer import render_annotations_overlay_to_pil
from snaplin.models.scene import Annotation, Scene, Stroke
from snaplin.ui.exports_view import ExportJobStore
from snaplin.ui.video_editor_widget import (
    TIMELINE_DEFAULT_HEIGHT,
    TIMELINE_MIN_HEIGHT,
    TRACK_BAR_Y,
    TRIM_LANE_BOTTOM,
    TimelineAnnotationSpan,
    VideoTimelineBar,
    _create_low_latency_audio_sink,
    build_video_sink_pipeline_description,
    choose_ruler_step,
    choose_ruler_sub_step,
    clamp_timeline_zoom,
    clamp_trim_range,
    compute_auto_scroll_x,
    compute_default_annotation_span,
    compute_fitted_video_rect,
    compute_timeline_content_width,
    compute_timeline_layout,
    compute_zoom_scroll_x,
    format_ruler_tick,
    format_timecode,
    pack_annotation_lanes,
    pick_timeline_drag_target,
    pick_timeline_interaction,
    pixel_to_time,
    time_to_pixel,
    widget_to_video_coords,
)
from snaplin.video.recorder import (
    RecordingSpec,
    ScreenVideoRecorder,
    compress_video,
    cut_video_segment,
    disable_unstable_vaapi_plugins,
    estimate_compressed_size_bytes,
    export_video_to_gif,
    extract_video_frame,
    format_file_size,
    probe_video_info,
    render_annotated_video,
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
        # Spacious ruler steps (~96px per label) avoid cramped timestamps at 1.0x
        self.assertEqual(choose_ruler_step(15.0, 900.0), 2.0)
        self.assertEqual(choose_ruler_step(30.0, 900.0), 5.0)
        self.assertEqual(choose_ruler_step(50.0, 900.0), 10.0)
        self.assertGreaterEqual(choose_ruler_step(19.4, 1200.0), 1.0)
        self.assertGreaterEqual(choose_ruler_step(19.4, 1860.0), 1.0)
        self.assertAlmostEqual(choose_ruler_sub_step(2.0), 0.5)
        self.assertAlmostEqual(choose_ruler_sub_step(1.0), 0.2)
        self.assertAlmostEqual(choose_ruler_sub_step(0.1), 0.05)
        self.assertIn("MB", format_file_size(2 * 1024 * 1024))

        # Fitted video rectangle and widget -> video coordinate mapping (pillarbox + letterbox)
        ox, oy, dw, dh = compute_fitted_video_rect(800, 600, 1280, 720)
        self.assertAlmostEqual(ox, 0.0)
        self.assertAlmostEqual(dw, 800.0)
        self.assertAlmostEqual(dh, 450.0)
        self.assertAlmostEqual(oy, 75.0)
        vx, vy = widget_to_video_coords(400.0, 300.0, 800, 600, 1280, 720)
        self.assertAlmostEqual(vx, 640.0)
        self.assertAlmostEqual(vy, 360.0)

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

    def test_temporal_video_annotations_and_burn_in(self):
        ann = Annotation(
            id=1,
            kind="shape",
            x=40.0,
            y=40.0,
            x2=200.0,
            y2=160.0,
            fill="#FF0000FF",
            stroke=Stroke(color="#FF0000FF", width=4.0),
            variant="rectangle",
            start_sec=0.3,
            end_sec=1.1,
        )
        self.assertFalse(ann.is_visible_at(0.1))
        self.assertTrue(ann.is_visible_at(0.7))
        self.assertFalse(ann.is_visible_at(1.5))

        blur_ann = Annotation(
            id=2,
            kind="blur",
            x=210.0,
            y=40.0,
            x2=290.0,
            y2=120.0,
            variant="pixelate",
            block_px=10,
            start_sec=0.3,
            end_sec=1.1,
        )
        txt_ann = Annotation(
            id=3,
            kind="text",
            x=40.0,
            y=170.0,
            x2=240.0,
            y2=210.0,
            text="Anotacao",
            start_sec=0.3,
            end_sec=1.1,
        )
        scene = Scene(annotations=[ann, blur_ann, txt_ann])
        self.assertEqual(len(scene.visible_annotations_at(0.7)), 3)
        self.assertEqual(len(scene.visible_annotations_at(1.5)), 0)

        roundtrip = Scene.from_dict(scene.to_dict())
        self.assertAlmostEqual(roundtrip.annotations[0].start_sec, 0.3)
        self.assertAlmostEqual(roundtrip.annotations[0].end_sec, 1.1)

        ov_pil = render_annotations_overlay_to_pil(320, 240, [ann, txt_ann])
        self.assertEqual((ov_pil.width, ov_pil.height), (320, 240))
        r, g, b, a = ov_pil.getpixel((120, 100))
        self.assertGreater(r, 200)
        self.assertGreater(a, 200)
        self.assertEqual(ov_pil.getpixel((5, 5))[3], 0)

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "src.mp4"
            annotated = Path(td) / "annotated.mp4"
            gif_out = Path(td) / "annotated.gif"
            desc = (
                f'mp4mux name=mux ! filesink location="{src}" '
                "videotestsrc name=vsrc is-live=true pattern=black do-timestamp=true ! "
                "video/x-raw,width=320,height=240,framerate=30/1 ! "
                "videoconvert ! video/x-raw,format=I420 ! queue ! "
                "x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=2000 ! "
                "video/x-h264,profile=constrained-baseline ! queue ! mux."
            )
            rec = ScreenVideoRecorder(RecordingSpec(output_path=src, record_mic=False), custom_pipeline_desc=desc)
            rec.start()
            time.sleep(2.2)
            rec.stop()

            _, orig_b, final_b = render_annotated_video(src, annotated, scene, preset_id="original")
            self.assertGreater(orig_b, 1000)
            self.assertGreater(final_b, 1000)

            inside = extract_video_frame(annotated, timestamp_sec=0.7).to_pil()
            outside = extract_video_frame(annotated, timestamp_sec=1.6).to_pil()
            ir, ig, ib, _ = inside.getpixel((120, 100))
            or_, og, ob, _ = outside.getpixel((120, 100))
            self.assertGreater(ir, 180)
            self.assertLess(ig, 60)
            self.assertLess(or_, 40)

            export_video_to_gif(src, gif_out, fps=8, width=160, scene=scene)
            self.assertTrue(gif_out.read_bytes().startswith(b"GIF8"))

    def test_low_latency_playback_sinks(self):
        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        silent_sink = _create_low_latency_audio_sink(False)
        self.assertIsNotNone(silent_sink)
        self.assertEqual(silent_sink.get_factory().get_name(), "fakesink")
        self.assertFalse(silent_sink.get_property("async"))
        audio_sink = _create_low_latency_audio_sink(True)
        self.assertIsNotNone(audio_sink)

    def test_continuous_video_frame_delivery_during_playback(self):
        desc_sink = build_video_sink_pipeline_description(2)
        self.assertIn("queue max-size-buffers=4", desc_sink)
        self.assertNotIn("leaky=", desc_sink)
        self.assertNotIn("max-lateness", desc_sink)
        self.assertNotIn("qos=true", desc_sink)
        self.assertIn("videoconvert n-threads=2", desc_sink)

        import gi

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst

        Gst.init(None)
        disable_unstable_vaapi_plugins()

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "playback_1_5s.mp4"
            rec_desc = (
                f'mp4mux name=mux ! filesink location="{src}" '
                "videotestsrc name=vsrc is-live=true do-timestamp=true ! "
                "video/x-raw,width=320,height=240,framerate=30/1 ! "
                "videoconvert ! video/x-raw,format=I420 ! queue ! "
                "x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=2000 ! "
                "video/x-h264,profile=constrained-baseline ! queue ! mux. "
                "audiotestsrc name=asrc is-live=true do-timestamp=true ! "
                "audioconvert ! audioresample ! queue ! avenc_aac bitrate=128000 ! aacparse ! queue ! mux."
            )
            rec = ScreenVideoRecorder(RecordingSpec(output_path=src), custom_pipeline_desc=rec_desc)
            rec.start()
            time.sleep(1.7)
            rec.stop()

            info = probe_video_info(src)
            self.assertGreater(info.duration_sec, 1.2)

            samples = []
            playbin = Gst.ElementFactory.make("playbin", None)
            vsink_bin = Gst.parse_bin_from_description(desc_sink, True)
            appsink = vsink_bin.get_by_name("vsink")

            def on_new_sample(sink):
                sample = sink.emit("pull-sample")
                if sample is not None:
                    caps = sample.get_caps().get_structure(0)
                    samples.append((caps.get_value("width"), caps.get_value("height")))
                return Gst.FlowReturn.OK

            sig_id = appsink.connect("new-sample", on_new_sample)
            playbin.set_property("video-sink", vsink_bin)
            asink = _create_low_latency_audio_sink(True)
            if asink is not None:
                playbin.set_property("audio-sink", asink)
            playbin.set_property("uri", src.resolve().as_uri())

            try:
                playbin.set_state(Gst.State.PAUSED)
                playbin.get_state(3 * Gst.SECOND)
                playbin.set_state(Gst.State.PLAYING)
                playbin.get_state(3 * Gst.SECOND)
                time.sleep(0.8)
            finally:
                appsink.disconnect(sig_id)
                appsink.set_property("emit-signals", False)
                playbin.set_state(Gst.State.NULL)
                playbin.get_state(Gst.SECOND)

            self.assertGreaterEqual(len(samples), 10, f"Expected >= 10 frames in 0.8s, got {len(samples)}")
            self.assertEqual(samples[-1], (320, 240))

    def test_timeline_zoom_helpers_and_ruler_intervals(self):
        # Clamp zoom range without duration (1.0 .. 10.0) and with duration
        self.assertAlmostEqual(clamp_timeline_zoom(0.2, 0.0), 1.0)
        self.assertAlmostEqual(clamp_timeline_zoom(5.0, 0.0), 5.0)
        self.assertAlmostEqual(clamp_timeline_zoom(25.0, 0.0), 10.0)
        self.assertAlmostEqual(clamp_timeline_zoom(50.0, 10.0), 20.0)
        self.assertAlmostEqual(clamp_timeline_zoom(0.5, 90.0), 1.0)
        self.assertAlmostEqual(clamp_timeline_zoom(20.0, 90.0), 20.0)
        self.assertAlmostEqual(clamp_timeline_zoom(60.0, 45.0), 30.0)
        self.assertAlmostEqual(clamp_timeline_zoom(100.0, 200.0), 60.0)

        # Content width computation
        self.assertEqual(compute_timeline_content_width(800.0, 1.0), 800)
        self.assertEqual(compute_timeline_content_width(800.0, 0.5), 800)
        self.assertEqual(compute_timeline_content_width(800.0, 2.5), 2000)
        self.assertEqual(compute_timeline_content_width(0.0, 4.0), 0)

        # Ruler step narrows cleanly as zoom increases on a 90s video (and reaches 0.1s on 19.4s video)
        viewport_w = 900.0
        pad = VideoTimelineBar.PAD_X * 2.0
        step_1x = choose_ruler_step(90.0, compute_timeline_content_width(viewport_w, 1.0) - pad)
        step_5x = choose_ruler_step(90.0, compute_timeline_content_width(viewport_w, 5.0) - pad)
        step_10x = choose_ruler_step(90.0, compute_timeline_content_width(viewport_w, 10.0) - pad)
        step_25x = choose_ruler_step(90.0, compute_timeline_content_width(viewport_w, 25.0) - pad)
        step_60x = choose_ruler_step(90.0, compute_timeline_content_width(viewport_w, 60.0) - pad)
        self.assertGreaterEqual(step_1x, 10.0)
        self.assertLessEqual(step_5x, 2.0)
        self.assertLessEqual(step_10x, 1.0)
        self.assertLessEqual(step_25x, 0.5)
        self.assertLessEqual(step_60x, 0.2)
        self.assertTrue(step_1x >= step_5x >= step_10x >= step_25x >= step_60x)

        short_steps = [
            choose_ruler_step(19.4, compute_timeline_content_width(1200.0, z) - pad)
            for z in (1.0, 2.0, 4.0, 8.0, 16.0, 20.0)
        ]
        self.assertGreaterEqual(short_steps[0], 1.0)
        self.assertAlmostEqual(short_steps[-1], 0.1)
        for a, b in zip(short_steps, short_steps[1:]):
            self.assertGreaterEqual(a, b)

        # Scroll anchor helpers keep playhead visible on zoom & playback
        scroll_z = compute_zoom_scroll_x(
            pos_sec=45.0,
            duration=90.0,
            old_zoom=1.0,
            new_zoom=5.0,
            old_scroll_x=0.0,
            viewport_w=900.0,
            pad_x=VideoTimelineBar.PAD_X,
        )
        self.assertGreater(scroll_z, 1000.0)
        self.assertLessEqual(scroll_z, compute_timeline_content_width(900.0, 5.0) - 900.0)
        self.assertEqual(
            compute_zoom_scroll_x(
                pos_sec=45.0,
                duration=90.0,
                old_zoom=5.0,
                new_zoom=1.0,
                old_scroll_x=scroll_z,
                viewport_w=900.0,
                pad_x=VideoTimelineBar.PAD_X,
            ),
            0.0,
        )
        self.assertIsNone(compute_auto_scroll_x(pos_x=300.0, scroll_x=0.0, viewport_w=900.0, content_w=4500.0))
        auto_fwd = compute_auto_scroll_x(pos_x=895.0, scroll_x=0.0, viewport_w=900.0, content_w=4500.0)
        self.assertIsNotNone(auto_fwd)
        self.assertGreater(auto_fwd, 0.0)

        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, Gtk

        if Gtk.init_check() and Gdk.Display.get_default() is not None:
            import cairo

            bar = VideoTimelineBar(on_seek=lambda *_a: None, on_range_changed=lambda *_a: None)
            self.assertEqual(bar.get_content_height(), TIMELINE_MIN_HEIGHT)
            bar.configure(90.0)
            self.assertAlmostEqual(bar.zoom, 1.0)
            bar.set_zoom(4.0, 800.0)
            self.assertAlmostEqual(bar.zoom, 4.0)
            # Virtual width scales for zoom while DrawingArea texture width stays bounded (0 = viewport width)
            self.assertEqual(bar.virtual_content_width(800.0), 3200)
            self.assertEqual(bar.get_content_width(), 0)
            bar.set_scroll_x(5000.0, 800.0)
            self.assertAlmostEqual(bar.scroll_x, 2400.0)
            bar.set_zoom(100.0, 800.0)
            self.assertAlmostEqual(bar.zoom, 60.0)
            self.assertEqual(bar.get_content_width(), 0)

            # Render all 11 annotation/effect kinds across multiple heights (132, 156, 260)
            all_spans = [
                TimelineAnnotationSpan(
                    ann_id=idx + 1,
                    kind=kind,
                    start_sec=float(idx * 2),
                    end_sec=float(idx * 2 + 4),
                    color_hex="#E01B24FF",
                    label=kind.title(),
                )
                for idx, kind in enumerate(sorted(Annotation.VALID_KINDS))
            ]
            bar.set_annotation_spans(all_spans, selected_id=1)
            for test_h in (TIMELINE_MIN_HEIGHT, TIMELINE_DEFAULT_HEIGHT, 260):
                surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 800, test_h)
                cr = cairo.Context(surf)
                bar.set_scroll_x(12000.0 if test_h == TIMELINE_MIN_HEIGHT else 0.0, 800.0)
                bar._on_draw(bar, cr, 800, test_h)
                self.assertTrue(any(surf.get_data()))

            bar.set_zoom(1.0, 800.0)
            self.assertAlmostEqual(bar.scroll_x, 0.0)

    def test_default_annotation_span_and_timeline_lanes(self):
        # Full-video IN/OUT creates a 3.0s window from playhead
        self.assertEqual(compute_default_annotation_span(5.0, 0.0, 20.0, 20.0), (5.0, 8.0))
        # Near end of video shifts start back to preserve a useful window
        self.assertEqual(compute_default_annotation_span(19.8, 0.0, 20.0, 20.0), (17.0, 20.0))
        # Short video keeps playhead start when remaining span >= 0.5s; shifts back when near end
        self.assertEqual(compute_default_annotation_span(0.4, 0.0, 1.5, 1.5), (0.4, 1.5))
        self.assertEqual(compute_default_annotation_span(1.2, 0.0, 1.5, 1.5), (0.0, 1.5))
        # Custom IN/OUT span is respected directly
        self.assertEqual(compute_default_annotation_span(1.0, 4.2, 9.5, 20.0), (4.2, 9.5))

        # Lane packing: disjoint spans share lane 0; overlapping spans stack
        spans = [
            TimelineAnnotationSpan(ann_id=1, kind="blur", start_sec=1.0, end_sec=4.0),
            TimelineAnnotationSpan(ann_id=2, kind="arrow", start_sec=5.0, end_sec=8.0),
            TimelineAnnotationSpan(ann_id=3, kind="text", start_sec=2.0, end_sec=6.0),
            TimelineAnnotationSpan(ann_id=4, kind="highlight", start_sec=3.0, end_sec=7.0),
        ]
        assignments, lane_count = pack_annotation_lanes(spans)
        self.assertEqual(lane_count, 3)
        self.assertEqual(assignments[1], assignments[2])
        self.assertNotEqual(assignments[1], assignments[3])
        self.assertNotEqual(assignments[3], assignments[4])

        # Layout expands annotation band with timeline height
        l_min = compute_timeline_layout(132.0, lane_count=2)
        l_def = compute_timeline_layout(156.0, lane_count=2)
        l_tall = compute_timeline_layout(260.0, lane_count=2)
        self.assertGreater(l_def.ann_band_h, l_min.ann_band_h)
        self.assertGreater(l_tall.ann_band_h, l_def.ann_band_h)

        # Interaction hit-testing: IN, OUT, annotation start/end/move, playhead
        rect_y = l_def.ann_band_y + 3.0
        span_rects = [(10, 120.0, rect_y, 100.0, l_def.row_h)]
        self.assertEqual(
            pick_timeline_interaction(28.0, 12.0, 28.0, 400.0, 50.0, span_rects, l_def),
            ("in", None),
        )
        self.assertEqual(
            pick_timeline_interaction(400.0, 12.0, 28.0, 400.0, 50.0, span_rects, l_def),
            ("out", None),
        )
        self.assertEqual(
            pick_timeline_interaction(122.0, rect_y + 5.0, 28.0, 400.0, 50.0, span_rects, l_def),
            ("ann_start", 10),
        )
        self.assertEqual(
            pick_timeline_interaction(218.0, rect_y + 5.0, 28.0, 400.0, 50.0, span_rects, l_def),
            ("ann_end", 10),
        )
        self.assertEqual(
            pick_timeline_interaction(170.0, rect_y + 5.0, 28.0, 400.0, 50.0, span_rects, l_def),
            ("ann_move", 10),
        )
        self.assertEqual(
            pick_timeline_interaction(170.0, l_def.track_bar_y + 6.0, 28.0, 400.0, 50.0, span_rects, l_def),
            ("playhead", None),
        )

    def test_temporal_blur_and_overlay_combined_burn_in(self):
        import numpy as np

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "smpte.mp4"
            out = Path(td) / "out.mp4"
            desc = (
                f'mp4mux name=mux ! filesink location="{src}" '
                "videotestsrc name=vsrc is-live=true pattern=smpte do-timestamp=true ! "
                "video/x-raw,width=320,height=240,framerate=30/1 ! "
                "videoconvert ! video/x-raw,format=I420 ! queue ! "
                "x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=2000 ! "
                "video/x-h264,profile=constrained-baseline ! queue ! mux."
            )
            rec = ScreenVideoRecorder(RecordingSpec(output_path=src, record_mic=False), custom_pipeline_desc=desc)
            rec.start()
            time.sleep(2.4)
            rec.stop()

            blur_ann = Annotation(
                id=1,
                kind="blur",
                x=20.0,
                y=20.0,
                x2=150.0,
                y2=140.0,
                variant="pixelate",
                block_px=16,
                start_sec=0.4,
                end_sec=0.9,
            )
            shape_ann = Annotation(
                id=2,
                kind="shape",
                x=180.0,
                y=60.0,
                x2=280.0,
                y2=160.0,
                fill="#FF0000FF",
                stroke=Stroke(color="#FF0000FF", width=4.0),
                variant="rectangle",
                start_sec=1.2,
                end_sec=1.7,
            )
            scene = Scene(annotations=[blur_ann, shape_ann])
            render_annotated_video(src, out, scene, preset_id="original")

            def region_mean_diff(img_a, img_b, box):
                ca = np.array(img_a.crop(box), dtype=float)
                cb = np.array(img_b.crop(box), dtype=float)
                return float(np.abs(ca - cb).mean())

            src_ref = extract_video_frame(src, timestamp_sec=0.2).to_pil()
            f_before = extract_video_frame(out, timestamp_sec=0.15).to_pil()
            f_blur = extract_video_frame(out, timestamp_sec=0.65).to_pil()
            f_between = extract_video_frame(out, timestamp_sec=1.05).to_pil()
            f_shape = extract_video_frame(out, timestamp_sec=1.45).to_pil()
            f_after = extract_video_frame(out, timestamp_sec=2.0).to_pil()

            blur_box = (25, 25, 145, 135)
            self.assertLess(region_mean_diff(f_before, src_ref, blur_box), 8.0)
            self.assertGreater(region_mean_diff(f_blur, src_ref, blur_box), 14.0)
            self.assertLess(region_mean_diff(f_between, src_ref, blur_box), 8.0)
            self.assertLess(region_mean_diff(f_after, src_ref, blur_box), 8.0)

            # Red shape is only visible inside [1.2, 1.7]
            shape_box = (185, 65, 275, 155)
            self.assertLess(region_mean_diff(f_before, src_ref, shape_box), 8.0)
            self.assertLess(region_mean_diff(f_blur, src_ref, shape_box), 8.0)
            self.assertLess(region_mean_diff(f_between, src_ref, shape_box), 8.0)
            self.assertGreater(region_mean_diff(f_shape, src_ref, shape_box), 20.0)
            sr, sg, sb, _ = f_shape.getpixel((230, 110))
            self.assertGreater(sr, 200)
            self.assertLess(sg, 50)
            self.assertLess(region_mean_diff(f_after, src_ref, shape_box), 8.0)


if __name__ == "__main__":
    unittest.main()
