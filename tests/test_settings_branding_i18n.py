"""Tests for SnapLin branding, i18n parity, autostart, captures folder, config, and hotkeys."""

import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from snaplin import APP_ID, APP_NAME
from snaplin.branding import APP_ICON_SVG, BRAND_MARK_SVG
from snaplin.capture.hotkeys import (
    CONTROL_MASK,
    MOD1_MASK,
    SHIFT_MASK,
    cli_fallback_command,
    normalize_hotkey,
    parse_hotkey,
)
from snaplin.config import (
    CAPTURE_ACTION_IDS,
    AppConfig,
    ModeCaptureSettings,
    default_profiles,
    default_shortcuts,
)
from snaplin.i18n import SUPPORTED_LANGUAGES, TRANSLATIONS, get_language, set_language, tr
from snaplin.system import (
    default_captures_dir,
    ensure_captures_dir,
    is_autostart_enabled,
    save_image_to_captures_dir,
    save_video_to_captures_dir,
    set_autostart_enabled,
)


class TestSnapLinFeatures(unittest.TestCase):
    def tearDown(self) -> None:
        set_language("pt_BR")

    def test_brand_identity_and_valid_svg_assets(self):
        self.assertEqual(APP_NAME, "SnapLin")
        self.assertEqual(APP_ID, "io.github.snaplin.SnapLin")
        self.assertTrue(APP_ICON_SVG.exists(), f"Missing {APP_ICON_SVG}")
        self.assertTrue(BRAND_MARK_SVG.exists(), f"Missing {BRAND_MARK_SVG}")

        for svg_path in (APP_ICON_SVG, BRAND_MARK_SVG):
            tree = ET.parse(svg_path)
            self.assertTrue(tree.getroot().tag.endswith("svg"))

        import gi

        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf

        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(APP_ICON_SVG), 48, 48, True)
        self.assertEqual(pb.get_width(), 48)
        self.assertEqual(pb.get_height(), 48)

    def test_i18n_key_parity_and_translation(self):
        codes = [code for code, _ in SUPPORTED_LANGUAGES]
        self.assertEqual(codes, ["pt_BR", "en_US"])

        pt_keys = set(TRANSLATIONS["pt_BR"].keys())
        en_keys = set(TRANSLATIONS["en_US"].keys())
        self.assertEqual(pt_keys - en_keys, set(), "Keys missing in en_US")
        self.assertEqual(en_keys - pt_keys, set(), "Keys missing in pt_BR")

        set_language("pt_BR")
        self.assertEqual(get_language(), "pt_BR")
        self.assertEqual(tr("theme_dark"), "Escuro")

        set_language("en_US")
        self.assertEqual(get_language(), "en_US")
        self.assertEqual(tr("theme_dark"), "Dark")

        set_language("unknown_lang")
        self.assertEqual(get_language(), "pt_BR")

    def test_default_captures_folder_and_atomic_saves(self):
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td)
            expected_default = fake_home / "Pictures" / "snapLin"
            self.assertEqual(default_captures_dir(fake_home), expected_default)

            created = ensure_captures_dir(expected_default)
            self.assertTrue(created.is_dir())

            p1 = save_image_to_captures_dir(created, "Captura Teste", b"\x89PNG\r\n\x1a\nfirst")
            p2 = save_image_to_captures_dir(created, "Captura Teste", b"\x89PNG\r\n\x1a\nsecond")
            self.assertEqual(p1.name, "Captura_Teste.png")
            self.assertEqual(p2.name, "Captura_Teste_copia1.png")
            self.assertEqual(p1.read_bytes(), b"\x89PNG\r\n\x1a\nfirst")
            self.assertEqual(p2.read_bytes(), b"\x89PNG\r\n\x1a\nsecond")

            set_language("en_US")
            p3 = save_image_to_captures_dir(created, "Captura Teste", b"\x89PNG\r\n\x1a\nthird")
            self.assertEqual(p3.name, "Captura_Teste_copy1.png")

            src_vid = fake_home / "tmp.mp4"
            src_vid.write_bytes(b"ftypmp42")
            vp = save_video_to_captures_dir(created, "Meu Vídeo: 01", src_vid)
            self.assertEqual(vp.name, "Meu_Video_01.mp4")
            self.assertEqual(vp.read_bytes(), b"ftypmp42")

    def test_autostart_desktop_toggle(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_home = Path(td)
            self.assertFalse(is_autostart_enabled(cfg_home))

            desktop = set_autostart_enabled(True, config_home=cfg_home, exec_cmd="/usr/local/bin/snaplin")
            self.assertTrue(desktop.exists())
            self.assertTrue(is_autostart_enabled(cfg_home))
            txt = desktop.read_text(encoding="utf-8")
            self.assertIn("Exec=/usr/local/bin/snaplin --background", txt)
            self.assertIn(f"Icon={APP_ID}", txt)
            self.assertIn("X-GNOME-Autostart-enabled=true", txt)

            set_autostart_enabled(False, config_home=cfg_home)
            self.assertFalse(desktop.exists())
            self.assertFalse(is_autostart_enabled(cfg_home))

    def test_config_roundtrip_and_shortcut_dedup(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg = AppConfig(
                theme="light",
                language="en_US",
                autostart=True,
                captures_dir=str(Path(td) / "custom_snaps"),
                video_timeline_height=224,
            )
            displaced = cfg.set_shortcut("image_region", "ctrl+alt+f9")
            self.assertIsNone(displaced)
            self.assertEqual(cfg.shortcuts["image_region"], "Ctrl+Alt+F9")

            # Assigning same shortcut to another action deduplicates cleanly
            displaced2 = cfg.set_shortcut("all_in_one", "Ctrl+Alt+F9")
            self.assertEqual(displaced2, "image_region")
            self.assertEqual(cfg.shortcuts["image_region"], "")
            self.assertEqual(cfg.shortcuts["all_in_one"], "Ctrl+Alt+F9")
            self.assertEqual(cfg.global_hotkey, "Ctrl+Alt+F9")

            cfg.save(cfg_path)
            loaded = AppConfig.load(cfg_path)
            self.assertEqual(loaded.theme, "light")
            self.assertEqual(loaded.language, "en_US")
            self.assertTrue(loaded.autostart)
            self.assertEqual(loaded.video_timeline_height, 224)
            self.assertEqual(loaded.resolved_captures_dir(), Path(td) / "custom_snaps")
            self.assertEqual(set(loaded.shortcuts.keys()), set(CAPTURE_ACTION_IDS))
            self.assertEqual(loaded.shortcuts["all_in_one"], "Ctrl+Alt+F9")

            loaded.reset_shortcuts()
            self.assertEqual(loaded.shortcuts, default_shortcuts())
            self.assertEqual(loaded.global_hotkey, default_shortcuts()["all_in_one"])
            self.assertEqual(loaded.shortcuts["recording_pause"], "Ctrl+Shift+P")
            self.assertEqual(loaded.shortcuts["recording_stop"], "Ctrl+Shift+E")

    def test_hotkey_normalization_and_parsing(self):
        self.assertEqual(normalize_hotkey("ctrl+shift+s"), "Ctrl+Shift+S")
        self.assertEqual(normalize_hotkey("alt+f10"), "Alt+F10")
        self.assertEqual(normalize_hotkey("   "), "")
        self.assertEqual(parse_hotkey("Ctrl+Alt+F9"), (CONTROL_MASK | MOD1_MASK, "F9"))
        self.assertEqual(parse_hotkey("Ctrl+Shift+1"), (CONTROL_MASK | SHIFT_MASK, "1"))
        self.assertEqual(cli_fallback_command(), "snaplin --capture")
        self.assertEqual(cli_fallback_command("video_region"), "snaplin --capture-action video_region")

    def test_per_mode_quick_profiles_cover_selection_types(self):
        profiles = default_profiles()
        by_mode: dict[str, list] = {"all_in_one": [], "image": [], "video": []}
        for p in profiles:
            by_mode.setdefault(p.mode, []).append(p)

        self.assertEqual(
            {p.selection for p in by_mode["all_in_one"]},
            {"region", "window", "fullscreen"},
        )
        self.assertEqual(
            {p.selection for p in by_mode["image"]},
            {"region", "window", "fullscreen", "scrolling"},
        )
        self.assertEqual(
            {p.selection for p in by_mode["video"]},
            {"region", "window", "fullscreen"},
        )

    def test_per_mode_settings_roundtrip_and_legacy_migration(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg = AppConfig()
            cfg.set_mode_settings(
                "image",
                ModeCaptureSettings(
                    selection="scrolling",
                    delay_seconds=2,
                    include_cursor=False,
                    preview_in_editor=False,
                    copy_to_clipboard=True,
                    record_mic=False,
                    active_profile_id="scrolling_page",
                    monitor_name="DP-1",
                ),
                make_active=False,
            )
            cfg.set_mode_settings(
                "video",
                ModeCaptureSettings(
                    selection="window",
                    delay_seconds=3,
                    include_cursor=True,
                    preview_in_editor=True,
                    copy_to_clipboard=False,
                    record_mic=False,
                    active_profile_id="video_window",
                    monitor_name="__all__",
                ),
                make_active=True,
            )
            cfg.save(cfg_path)

            loaded = AppConfig.load(cfg_path)
            self.assertEqual(loaded.last_mode, "video")
            self.assertEqual(loaded.last_selection, "window")
            self.assertEqual(loaded.delay_seconds, 3)
            self.assertFalse(loaded.record_mic)

            img_ms = loaded.get_mode_settings("image")
            self.assertEqual(img_ms.selection, "scrolling")
            self.assertEqual(img_ms.delay_seconds, 2)
            self.assertFalse(img_ms.include_cursor)
            self.assertFalse(img_ms.preview_in_editor)
            self.assertTrue(img_ms.copy_to_clipboard)
            self.assertEqual(img_ms.active_profile_id, "scrolling_page")
            self.assertEqual(img_ms.monitor_name, "DP-1")

            vid_ms = loaded.get_mode_settings("video")
            self.assertEqual(vid_ms.selection, "window")
            self.assertEqual(vid_ms.delay_seconds, 3)
            self.assertFalse(vid_ms.record_mic)
            self.assertEqual(vid_ms.active_profile_id, "video_window")
            self.assertEqual(vid_ms.monitor_name, "__all__")

            # Legacy config migration: old 5 profiles + no mode_settings
            legacy_payload = {
                "last_mode": "image",
                "last_selection": "fullscreen",
                "delay_seconds": 5,
                "include_cursor": False,
                "preview_in_editor": True,
                "copy_to_clipboard": True,
                "record_mic": False,
                "profiles": [
                    {"id": "all_in_one", "name": "All-in-One", "mode": "all_in_one", "selection": "region"},
                    {"id": "image_region_clip", "name": "Região para Clipboard", "mode": "image", "selection": "region"},
                    {"id": "fullscreen_delay", "name": "Tela Cheia (3s)", "mode": "image", "selection": "fullscreen"},
                    {"id": "scrolling_page", "name": "Página Longa (Auto-Scroll)", "mode": "image", "selection": "scrolling"},
                    {"id": "video_region", "name": "Vídeo MP4", "mode": "video", "selection": "region"},
                ],
            }
            legacy_path = Path(td) / "legacy_config.json"
            legacy_path.write_text(json.dumps(legacy_payload), encoding="utf-8")
            migrated = AppConfig.load(legacy_path)

            self.assertGreater(len(migrated.profiles_for_mode("video")), 1)
            self.assertGreater(len(migrated.profiles_for_mode("all_in_one")), 1)
            self.assertGreaterEqual(len(migrated.profiles_for_mode("image")), 4)
            mig_img = migrated.get_mode_settings("image")
            self.assertEqual(mig_img.selection, "fullscreen")
            self.assertEqual(mig_img.delay_seconds, 5)
            self.assertFalse(mig_img.include_cursor)
            self.assertTrue(mig_img.copy_to_clipboard)

    def test_capture_window_css_classes_present(self):
        css_path = Path(__file__).resolve().parent.parent / "snaplin" / "ui" / "style.css"
        css = css_path.read_text(encoding="utf-8")
        self.assertIn(".capture-editor-btn", css)
        self.assertIn(".capture-profile-btn-active", css)
        self.assertIn(".recording-hud-vertical", css)
        self.assertIn(".hud-mic-active", css)
        self.assertIn(".hud-mic-muted", css)
        self.assertIn(".video-annotate-active", css)
        self.assertIn(".imported-path-missing", css)


if __name__ == "__main__":
    unittest.main()
