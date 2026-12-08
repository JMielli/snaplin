"""Tests for symlink launcher, visual/headless installer, and StatusNotifierItem/DBusMenu tray."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from snaplin import APP_ID
from snaplin.config import AppConfig
from snaplin.i18n import set_language, tr
from snaplin.installer_ui import run_full_install, stop_running_snaplin
from snaplin.ui.tray import (
    SnapLinTrayIcon,
    build_dbusmenu_layout_variant,
    build_icon_pixmaps,
    build_tray_menu_items,
    rgba_to_argb_bytes,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestTraySplashInstaller(unittest.TestCase):
    def tearDown(self) -> None:
        set_language("pt_BR")

    def test_symlink_launcher_resolves_package_root(self):
        with tempfile.TemporaryDirectory() as td:
            link_path = Path(td) / "snaplin"
            link_path.symlink_to(REPO_ROOT / "bin" / "snaplin")
            proc = subprocess.run(
                [str(link_path), "--help"],
                cwd=td,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("SnapLin", proc.stdout)
            self.assertIn("--quit", proc.stdout)
            self.assertIn("--settings", proc.stdout)
            self.assertIsInstance(stop_running_snaplin(timeout_sec=0.2), bool)

            set_language("pt_BR")
            msg_pt = tr("inst_done", dir="/tmp/snapLin")
            self.assertIn("!\n", msg_pt)
            self.assertIn("Configurações", msg_pt)
            self.assertEqual(tr("inst_btn_settings"), "Configurações")

            set_language("en_US")
            msg_en = tr("inst_done", dir="/tmp/snapLin")
            self.assertIn("!\n", msg_en)
            self.assertIn("Settings", msg_en)
            self.assertEqual(tr("inst_btn_settings"), "Settings")

    def test_installer_engine_creates_dirs_symlink_icon_and_desktop(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td)
            steps_seen: list[tuple[int, int, str]] = []
            paths = run_full_install(
                REPO_ROOT,
                home_dir=fake_home,
                on_step=lambda i, t, m: steps_seen.append((i, t, m)),
            )
            self.assertEqual(len(steps_seen), 5)
            self.assertTrue((fake_home / "Pictures" / "snapLin").is_dir())
            self.assertTrue(paths["bin_exec"].is_symlink())
            self.assertEqual(paths["bin_exec"].resolve(), (REPO_ROOT / "bin" / "snaplin").resolve())
            self.assertTrue(paths["icon_file"].exists())
            desktop_txt = paths["desktop_file"].read_text(encoding="utf-8")
            self.assertIn(f"Exec={fake_home / '.local' / 'bin' / 'snaplin'}", desktop_txt)
            self.assertIn(f"Icon={APP_ID}", desktop_txt)

    def test_tray_pixmaps_menu_items_and_dbusmenu_variant(self):
        # ARGB byte ordering check: RGBA (10, 20, 30, 255) -> ARGB (255, 10, 20, 30)
        self.assertEqual(rgba_to_argb_bytes(bytes([10, 20, 30, 255])), bytes([255, 10, 20, 30]))

        pixmaps = build_icon_pixmaps()
        self.assertGreaterEqual(len(pixmaps), 1)
        for w, h, argb in pixmaps:
            self.assertGreater(w, 0)
            self.assertGreater(h, 0)
            self.assertEqual(len(argb), w * h * 4)

        cfg = AppConfig()
        cfg.set_shortcut("image_region", "Ctrl+Alt+1")
        cfg.set_shortcut("video_region", "Ctrl+Alt+2")

        set_language("pt_BR")
        items_pt = build_tray_menu_items(cfg)
        labels_pt = {it.action: it.label for it in items_pt if not it.is_separator}
        self.assertEqual(labels_pt["screenshot"], "ScreenShot (Ctrl+Alt+1)")
        self.assertEqual(labels_pt["video"], "Vídeo (Ctrl+Alt+2)")
        self.assertEqual(labels_pt["settings"], "Configurações")
        self.assertEqual(labels_pt["open_app"], "Abrir SnapLin")
        self.assertEqual(labels_pt["quit"], "Sair")

        set_language("en_US")
        items_en = build_tray_menu_items(cfg)
        labels_en = {it.action: it.label for it in items_en if not it.is_separator}
        self.assertEqual(labels_en["screenshot"], "ScreenShot (Ctrl+Alt+1)")
        self.assertEqual(labels_en["video"], "Video (Ctrl+Alt+2)")
        self.assertEqual(labels_en["settings"], "Settings")
        self.assertEqual(labels_en["open_app"], "Open SnapLin")
        self.assertEqual(labels_en["quit"], "Quit")

        layout_v = build_dbusmenu_layout_variant(items_pt, revision=2, parent_id=0, recursion_depth=-1)
        self.assertEqual(layout_v.get_type_string(), "(u(ia{sv}av))")
        rev, root_tuple = layout_v.unpack()
        self.assertEqual(rev, 2)
        self.assertEqual(len(root_tuple[2]), len(items_pt))

    def test_tray_action_dispatch_schedules_callbacks(self):
        from gi.repository import GLib

        cfg = AppConfig()
        called: list[str] = []
        tray = SnapLinTrayIcon(
            config=cfg,
            on_screenshot=lambda: called.append("screenshot"),
            on_video=lambda: called.append("video"),
            on_settings=lambda: called.append("settings"),
            on_open_app=lambda: called.append("open_app"),
            on_quit=lambda: called.append("quit"),
        )
        for item_id in (1, 2, 4, 5, 7):
            self.assertTrue(tray.dispatch_action(item_id))
        self.assertFalse(tray.dispatch_action(3))  # separator

        ctx = GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)
        self.assertEqual(called, ["screenshot", "video", "open_app", "settings", "quit"])


if __name__ == "__main__":
    unittest.main()
