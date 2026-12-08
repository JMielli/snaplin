"""Regression tests for all 7 Security Review fixes."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from snaplin.capture.x11_backend import X11CaptureBackend
from snaplin.config import AppConfig
from snaplin.export.still import save_still
from snaplin.installer_ui import perform_install_step
from snaplin.library.store import LibraryStore
from snaplin.models.capture_spec import CaptureMode, CaptureRequest, SelectionMode
from snaplin.models.frame import CaptureFrame, Rect
from snaplin.models.scene import Scene
from snaplin.system import escape_desktop_exec_arg, set_autostart_enabled
from snaplin.video.recorder import (
    RecordingSpec,
    ScreenVideoRecorder,
    build_gst_pipeline_description,
    probe_video_info,
    remux_mp4_faststart,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestSecurityFixes(unittest.TestCase):
    def test_1_remux_faststart_uses_exclusive_temp_and_ignores_decoy(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            src = d / "clip.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=navy:s=64x64:d=0.4",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(src),
                ],
                check=True,
                capture_output=True,
            )
            # Pre-create the legacy predictable path as a decoy
            decoy = d / "clip.faststart.mp4"
            decoy.write_bytes(b"DECOY_SENTINEL")

            out = remux_mp4_faststart(src)
            self.assertEqual(out, src)
            self.assertEqual(decoy.read_bytes(), b"DECOY_SENTINEL")
            info = probe_video_info(src)
            self.assertTrue(info.has_audio)
            self.assertEqual((info.width, info.height), (64, 64))

    def test_2_gst_pipeline_avoids_location_injection_and_supports_special_path(self):
        evil_path = Path('/tmp/bad" ! fakesink location="/tmp/pwn.mp4')
        desc = build_gst_pipeline_description(
            RecordingSpec(output_path=evil_path, backend="x11", record_mic=False)
        )
        self.assertIn("filesink name=fsink", desc)
        self.assertNotIn("pwn.mp4", desc)
        self.assertNotIn('location="', desc)

        with self.assertRaises(ValueError):
            build_gst_pipeline_description(
                RecordingSpec(
                    output_path=Path("/tmp/ok.mp4"),
                    backend="wayland",
                    pipewire_fd=-1,
                    pipewire_node_id=5,
                )
            )

        with tempfile.TemporaryDirectory() as td:
            special_dir = Path(td) / 'dir with "quotes" & spaces'
            special_dir.mkdir(mode=0o700)
            out_mp4 = special_dir / 'rec "1".mp4'
            custom_desc = (
                "mp4mux name=mux ! filesink name=fsink "
                "videotestsrc name=vsrc is-live=true do-timestamp=true ! "
                "video/x-raw,width=160,height=120,framerate=30/1 ! "
                "videoconvert ! video/x-raw,format=I420 ! queue ! "
                "x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=1200 ! "
                "video/x-h264,profile=constrained-baseline ! queue ! mux."
            )
            rec = ScreenVideoRecorder(RecordingSpec(output_path=out_mp4), custom_pipeline_desc=custom_desc)
            rec.start()
            time.sleep(1.0)
            final = rec.stop()
            self.assertEqual(final, out_mp4)
            self.assertTrue(out_mp4.exists())
            self.assertGreater(out_mp4.stat().st_size, 1024)
            # Worker sets umask 0077 -> output should not be group/world-readable
            self.assertEqual(stat.S_IMODE(out_mp4.stat().st_mode) & 0o077, 0)

    def test_3_x11_backend_guards_invalid_property_format_and_null_buffers(self):
        backend = object.__new__(X11CaptureBackend)
        freed: list[int] = []

        def fake_get_window_prop(
            dpy, win, atom, long_offset, long_length, delete, req_type,
            actual_type_ref, actual_fmt_ref, nitems_ref, bytes_after_ref, prop_ref
        ):
            actual_fmt_ref._obj.value = 8  # Invalid format for XA_WINDOW list (expects 32)
            nitems_ref._obj.value = 4
            prop_ref._obj.value = 0x1234
            return 0

        fake_x11 = types.SimpleNamespace(
            XDefaultScreen=lambda dpy: 0,
            XRootWindow=lambda dpy, scr: 1,
            XInternAtom=lambda dpy, name, only_if: 42,
            XGetWindowProperty=fake_get_window_prop,
            XFree=lambda ptr: freed.append(1),
            XCloseDisplay=lambda dpy: None,
            XDisplayWidth=lambda dpy, scr: 100,
            XDisplayHeight=lambda dpy, scr: 100,
            XGetImage=lambda *args: types.SimpleNamespace(
                contents=types.SimpleNamespace(
                    bytes_per_line=0,
                    bits_per_pixel=32,
                    height=100,
                    data=None,
                )
            ),
            XDestroyImage=lambda ptr: freed.append(2),
        )
        backend._x11 = fake_x11
        backend._open_display = lambda: 0x999
        backend._xfixes = types.SimpleNamespace(
            XFixesGetCursorImage=lambda dpy: types.SimpleNamespace(
                contents=types.SimpleNamespace(
                    width=16, height=16, x=10, y=10, xhot=0, yhot=0, pixels=None
                )
            )
        )

        self.assertEqual(backend.list_windows(), [])
        self.assertEqual(freed, [1])

        img = Image.new("RGBA", (64, 64), (0, 0, 0, 255))
        # Must not crash when cur.pixels is NULL
        backend._composite_cursor(0x999, img, 0, 0)
        self.assertEqual(freed, [1, 1])

        with self.assertRaises(RuntimeError):
            backend.capture_region(Rect(0, 0, 10, 10), include_cursor=False)
        self.assertEqual(freed, [1, 1, 2])

    def test_4_wayland_screencast_session_and_rec_tmpdir_cleanup(self):
        from snaplin.main import SnapLinApplication

        closed: list[tuple[str, object]] = []
        errors: list[str] = []

        app = types.SimpleNamespace(
            _session_kind="wayland",
            _backend=types.SimpleNamespace(
                close_screencast_session=lambda handle, pw_fd=None: closed.append((handle, pw_fd))
            ),
            _active_pw_session={"session_handle": "/org/sess/1", "pw_fd": 77, "node_id": 99},
            _active_recorder=None,
            _active_rec_tmpdir=None,
            _hotkey=None,
            _tray=None,
            _capture_win=None,
            _holding=False,
            _store=types.SimpleNamespace(close=lambda: None),
            quit=lambda: None,
            _on_capture_error=lambda msg: (errors.append(msg), False)[1],
        )
        for name in (
            "_cleanup_recording_tmpdir",
            "_close_active_pw_session",
            "_start_video_recording",
            "_finish_stopped_video",
            "_quit_cleanly",
        ):
            setattr(app, name, types.MethodType(getattr(SnapLinApplication, name), app))

        req = CaptureRequest(mode=CaptureMode.VIDEO, selection=SelectionMode.REGION, record_mic=False)

        with mock.patch("snaplin.main.ScreenVideoRecorder") as rec_cls:
            rec_cls.return_value.start.side_effect = RuntimeError("boom")
            app._start_video_recording(None, req)

        self.assertEqual(closed, [("/org/sess/1", 77)])
        self.assertIsNone(app._active_pw_session)
        self.assertIsNone(app._active_rec_tmpdir)
        self.assertEqual(len(errors), 1)
        # Ensure no leftover snaplin_rec_* dir remained uncleaned for this failure
        with tempfile.TemporaryDirectory() as td:
            orphan_dir = Path(td) / "rec_tmp"
            orphan_dir.mkdir(mode=0o700)
            app._active_pw_session = {"session_handle": "/org/sess/2", "pw_fd": 88}
            app._active_rec_tmpdir = orphan_dir
            app._quit_cleanly()
            self.assertFalse(orphan_dir.exists())
            self.assertIsNone(app._active_rec_tmpdir)
            self.assertEqual(closed[-1], ("/org/sess/2", 88))

        # Error finish also cleans rec_tmpdir
        with tempfile.TemporaryDirectory() as td:
            orphan_dir2 = Path(td) / "rec_tmp2"
            orphan_dir2.mkdir(mode=0o700)
            app._active_pw_session = {"session_handle": "/org/sess/3", "pw_fd": 99}
            app._finish_stopped_video(None, None, None, "failed", rec_tmpdir=orphan_dir2)
            self.assertFalse(orphan_dir2.exists())
            self.assertEqual(closed[-1], ("/org/sess/3", 99))

    def test_5_desktop_exec_escaping_and_control_char_rejection(self):
        from gi.repository import GLib

        with self.assertRaises(ValueError):
            escape_desktop_exec_arg("/tmp/bad\nName=Evil")
        with self.assertRaises(ValueError):
            escape_desktop_exec_arg("/tmp/bad\r")
        with self.assertRaises(ValueError):
            escape_desktop_exec_arg("/tmp/bad\x00")

        with tempfile.TemporaryDirectory() as td:
            tricky_cmd = '/tmp/my dir/a"b$c`d\\e%f/snaplin'
            desktop = set_autostart_enabled(True, config_home=Path(td), exec_cmd=tricky_cmd)
            kf = GLib.KeyFile()
            raw = desktop.read_bytes()
            kf.load_from_data(raw.decode("utf-8"), len(raw), GLib.KeyFileFlags.NONE)
            exec_val = kf.get_string("Desktop Entry", "Exec")
            ok, argv = GLib.shell_parse_argv(exec_val)
            self.assertTrue(ok)
            self.assertEqual(argv[0].replace("%%", "%"), tricky_cmd)
            self.assertEqual(argv[1], "--background")

            # Installer step 3 also escapes homes containing spaces/metacharacters
            spaced_home = Path(td) / "user $home %"
            spaced_home.mkdir()
            paths = perform_install_step(3, REPO_ROOT, home_dir=spaced_home, state={})
            df_bytes = paths["desktop_file"].read_bytes()
            kf2 = GLib.KeyFile()
            kf2.load_from_data(df_bytes.decode("utf-8"), len(df_bytes), GLib.KeyFileFlags.NONE)
            ok2, argv2 = GLib.shell_parse_argv(kf2.get_string("Desktop Entry", "Exec"))
            self.assertTrue(ok2)
            self.assertEqual(argv2[0].replace("%%", "%"), str(spaced_home / ".local" / "bin" / "snaplin"))

    def test_6_restrictive_permissions_and_save_still_exclusive_tmp(self):
        with tempfile.TemporaryDirectory() as td:
            xdg_cfg = Path(td) / "xdg_cfg"
            prev_xdg = os.environ.get("XDG_CONFIG_HOME")
            os.environ["XDG_CONFIG_HOME"] = str(xdg_cfg)
            try:
                cfg = AppConfig(screencast_restore_token="secret-token-123")
                cfg.save()
                cfg_dir = xdg_cfg / "snaplin"
                cfg_file = cfg_dir / "config.json"
                self.assertEqual(stat.S_IMODE(cfg_dir.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(cfg_file.stat().st_mode), 0o600)
            finally:
                if prev_xdg is None:
                    os.environ.pop("XDG_CONFIG_HOME", None)
                else:
                    os.environ["XDG_CONFIG_HOME"] = prev_xdg

            lib_root = Path(td) / "lib_data"
            img = Image.new("RGBA", (32, 32), (10, 20, 30, 255))
            frame = CaptureFrame.from_pil(img, source_kind="test")
            with LibraryStore(lib_root) as store:
                rec = store.insert_image(frame, Scene(), title="Privada")
                cdir = store.capture_dir(rec.id)
                self.assertEqual(stat.S_IMODE(lib_root.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(store.captures_root.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(store.db_path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(cdir.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(store.source_path(rec.id).stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(store.project_path(rec.id).stat().st_mode), 0o600)

            out_png = Path(td) / "export.png"
            decoy_tmp = out_png.with_suffix(".png.tmp")
            decoy_tmp.write_bytes(b"KEEP_ME")
            save_still(frame, Scene(), out_png, "png")
            self.assertTrue(out_png.exists())
            self.assertEqual(decoy_tmp.read_bytes(), b"KEEP_ME")

    def test_7_ffprobe_accepts_leading_dash_relative_filename(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            dash_mp4 = d / "-leading-dash.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=64x64:d=0.3",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(dash_mp4),
                ],
                check=True,
                capture_output=True,
            )
            old_cwd = os.getcwd()
            os.chdir(d)
            try:
                info = probe_video_info(Path("-leading-dash.mp4"))
                self.assertEqual((info.width, info.height), (64, 64))
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
