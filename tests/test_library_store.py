"""Tests for SQLite LibraryStore: CRUD, AUTOINCREMENT, recovery, LIKE escaping, portability."""

import shutil
import sqlite3
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from PIL import Image

from snaplin.config import AppConfig
from snaplin.i18n import set_language
from snaplin.library.store import (
    SCHEMA_VERSION,
    CaptureRecord,
    LibraryStore,
    StoreError,
    group_records_by_date,
    sort_records,
)
from snaplin.models.frame import CaptureFrame
from snaplin.models.scene import Annotation, Scene
from snaplin.system import (
    default_capture_title,
    next_copy_name,
    sanitize_ascii_filename,
)
from snaplin.ui.library_view import format_group_date_label


def _make_frame(color=(30, 100, 200, 255)) -> CaptureFrame:
    return CaptureFrame.from_pil(Image.new("RGBA", (64, 48), color), source_kind="test")


class TestLibraryStore(unittest.TestCase):
    def test_crud_autoincrement_search_and_portability(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "lib"
            with LibraryStore(root) as store:
                s1 = Scene()
                s1.annotations.append(Annotation(id=s1.allocate_id(), kind="arrow", x=5, y=5, x2=40, y2=30))
                rec1 = store.insert_image(_make_frame(), s1, title="Ação 100%_final\\v1", tags=["bug", "linux"])
                rec2 = store.insert_image(_make_frame((200, 30, 30, 255)), Scene(), title="Outra Captura")

                # Case-insensitive non-ASCII match
                found = store.search("ação")
                self.assertEqual([r.id for r in found], [rec1.id])

                # Wildcard characters % _ \ must NOT act as SQL LIKE wildcards
                self.assertEqual([r.id for r in store.search("100%_final\\v1")], [rec1.id])
                self.assertEqual(store.search("%"), [rec1])  # only rec1 literally contains '%'

                # Update scene & rename
                s1_mod = store.load_scene(rec1.id)
                s1_mod.annotations.append(Annotation(id=s1_mod.allocate_id(), kind="step", x=10, y=10, text="1"))
                store.update_scene(rec1.id, store.load_frame(rec1.id), s1_mod)
                self.assertEqual(len(store.load_scene(rec1.id).annotations), 2)

                renamed = store.rename(rec2.id, "Relatório Atualizado")
                self.assertEqual(renamed.title, "Relatório Atualizado")
                self.assertTrue((store.capture_dir(rec2.id) / "Relatorio_Atualizado.png").exists())

                # Video filename matches sanitized Library title on insert and stays in sync on rename
                dummy_mp4 = Path(td) / "tmp_vid.mp4"
                dummy_mp4.write_bytes(b"ftypmp42dummy")
                vrec = store.insert_video(dummy_mp4, _make_frame(), title="Demo Login 10:45")
                self.assertEqual(vrec.video_filename, "Demo_Login_10_45.mp4")
                self.assertTrue((store.capture_dir(vrec.id) / "Demo_Login_10_45.mp4").exists())
                vrec2 = store.rename(vrec.id, "Tutorial Final")
                self.assertEqual(vrec2.video_filename, "Tutorial_Final.mp4")
                self.assertTrue((store.capture_dir(vrec.id) / "Tutorial_Final.mp4").exists())
                self.assertFalse((store.capture_dir(vrec.id) / "Demo_Login_10_45.mp4").exists())

                # Delete rec2 and verify AUTOINCREMENT does NOT reuse rec2.id
                deleted_id = rec2.id
                store.delete(deleted_id)
                self.assertFalse(store.capture_dir(deleted_id).exists())
                rec3 = store.insert_image(_make_frame(), Scene(), title="Nova")
                self.assertGreater(rec3.id, deleted_id)

            # Portability: move entire library root to a new directory and reopen
            moved = Path(td) / "lib_moved"
            shutil.move(str(root), str(moved))
            with LibraryStore(moved) as store2:
                loaded_scene = store2.load_scene(rec1.id)
                self.assertEqual(len(loaded_scene.annotations), 2)

    def test_recovery_and_schema_version_check(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "lib"
            store = LibraryStore(root)
            rec = store.insert_image(_make_frame(), Scene(), title="OK")
            # Simulate crash leaving pending & deleting rows + dirs
            conn = sqlite3.connect(str(store.db_path))
            conn.execute(
                "INSERT INTO captures (id, title, title_folded, created_unix, media_type, state) VALUES (99, 'p', 'p', 1, 'image', 'pending')"
            )
            conn.execute(
                "INSERT INTO captures (id, title, title_folded, created_unix, media_type, state) VALUES (100, 'd', 'd', 1, 'image', 'deleting')"
            )
            conn.commit()
            conn.close()
            (root / "captures" / "99").mkdir(parents=True)
            (root / "captures" / "100").mkdir(parents=True)
            store.close()

            with LibraryStore(root) as recovered:
                self.assertFalse((root / "captures" / "99").exists())
                self.assertFalse((root / "captures" / "100").exists())
                self.assertEqual([r.id for r in recovered.list()], [rec.id])

            # Corrupt user_version -> must raise StoreError
            conn = sqlite3.connect(str(root / "library.sqlite"))
            conn.execute("PRAGMA user_version = 42")
            conn.commit()
            conn.close()
            with self.assertRaises(StoreError):
                LibraryStore(root)

    def test_v1_migration_and_updated_unix_tracking(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "legacy_lib"
            root.mkdir(parents=True)
            (root / "captures").mkdir()
            db_path = root / "library.sqlite"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                PRAGMA user_version = 1;
                CREATE TABLE captures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    title_folded TEXT NOT NULL,
                    created_unix INTEGER NOT NULL,
                    media_type TEXT NOT NULL CHECK (media_type IN ('image', 'video')),
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    video_filename TEXT,
                    state TEXT NOT NULL CHECK (state IN ('pending', 'ready', 'deleting'))
                );
                INSERT INTO captures (id, title, title_folded, created_unix, media_type, state)
                VALUES (1, 'Captura Antiga', 'captura antiga', 1700000000, 'image', 'ready');
                """
            )
            conn.commit()
            conn.close()

            with LibraryStore(root) as store:
                uv = sqlite3.connect(str(db_path)).execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(uv, SCHEMA_VERSION)
                rec = store.get(1)
                self.assertEqual(rec.created_unix, 1700000000)
                self.assertEqual(rec.updated_unix, 1700000000)

                renamed = store.rename(1, "Captura Renomeada")
                self.assertEqual(renamed.created_unix, 1700000000)
                self.assertGreater(renamed.updated_unix, 1700000000)

                tagged = store.set_tags(1, ["ui", "linux"])
                self.assertGreaterEqual(tagged.updated_unix, renamed.updated_unix)

    def test_sort_group_date_labels_and_config_preferences(self):
        d1 = int(datetime(2026, 12, 6, 10, 0).timestamp())
        d2 = int(datetime(2026, 12, 7, 14, 0).timestamp())
        d3 = int(datetime(2026, 12, 8, 9, 0).timestamp())

        r_b = CaptureRecord(id=1, title="beta", created_unix=d1, updated_unix=d3, media_type="image", tags=[], width=10, height=10)
        r_a = CaptureRecord(id=2, title="Alpha", created_unix=d2, updated_unix=d2, media_type="image", tags=[], width=10, height=10)
        r_c = CaptureRecord(id=3, title="Gamma", created_unix=d3, updated_unix=d1, media_type="video", tags=[], width=10, height=10)
        recs = [r_b, r_a, r_c]

        self.assertEqual([r.id for r in sort_records(recs, sort_by="created", descending=True)], [3, 2, 1])
        self.assertEqual([r.id for r in sort_records(recs, sort_by="created", descending=False)], [1, 2, 3])
        self.assertEqual([r.id for r in sort_records(recs, sort_by="updated", descending=True)], [1, 2, 3])
        self.assertEqual([r.id for r in sort_records(recs, sort_by="name", descending=False)], [2, 1, 3])
        self.assertEqual([r.id for r in sort_records(recs, sort_by="name", descending=True)], [3, 1, 2])

        # Group by none
        g_none = group_records_by_date(recs, group_by="none", sort_by="name", descending=False)
        self.assertEqual(len(g_none), 1)
        self.assertIsNone(g_none[0][0])
        self.assertEqual([r.id for r in g_none[0][1]], [2, 1, 3])

        # Group by created date (newest day first)
        g_created = group_records_by_date(recs, group_by="created", sort_by="created", descending=True)
        self.assertEqual([d for d, _ in g_created], [date(2026, 12, 8), date(2026, 12, 7), date(2026, 12, 6)])

        # Group by updated date
        g_updated = group_records_by_date(recs, group_by="updated", sort_by="updated", descending=True)
        self.assertEqual([items[0].id for _, items in g_updated], [1, 2, 3])

        # Date header formatting in pt_BR & en_US
        try:
            today = date(2026, 12, 8)
            set_language("pt_BR")
            self.assertEqual(format_group_date_label(date(2026, 12, 8), today=today), "Hoje — 08/12/2026")
            self.assertEqual(format_group_date_label(date(2026, 12, 7), today=today), "Ontem — 07/12/2026")
            self.assertEqual(format_group_date_label(date(2026, 12, 1), today=today), "01/12/2026")

            set_language("en_US")
            self.assertEqual(format_group_date_label(date(2026, 12, 8), today=today), "Today — Dec 08, 2026")
            self.assertEqual(format_group_date_label(date(2026, 12, 7), today=today), "Yesterday — Dec 07, 2026")
        finally:
            set_language("pt_BR")

        # AppConfig persistence for Library view/sort/group
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            cfg = AppConfig(
                library_sort_by="updated",
                library_sort_desc=False,
                library_group_by="created",
                library_view_mode="list",
            )
            cfg.save(p)
            loaded = AppConfig.load(p)
            self.assertEqual(loaded.library_sort_by, "updated")
            self.assertFalse(loaded.library_sort_desc)
            self.assertEqual(loaded.library_group_by, "created")
            self.assertEqual(loaded.library_view_mode, "list")

    def test_media_browser_zoom_helpers_and_imported_view_prefs(self):
        from snaplin.ui.widgets import (
            MEDIA_ZOOM_LEVELS,
            clamp_media_zoom,
            compute_grid_card_metrics,
            compute_list_row_metrics,
            format_media_zoom_pct,
            step_media_zoom,
        )

        self.assertAlmostEqual(clamp_media_zoom(0.1), MEDIA_ZOOM_LEVELS[0])
        self.assertAlmostEqual(clamp_media_zoom(9.9), MEDIA_ZOOM_LEVELS[-1])
        self.assertAlmostEqual(clamp_media_zoom(1.0), 1.0)
        self.assertEqual(format_media_zoom_pct(1.0), "100%")
        self.assertEqual(format_media_zoom_pct(1.25), "125%")

        z_up = step_media_zoom(1.0, 1)
        z_down = step_media_zoom(1.0, -1)
        self.assertGreater(z_up, 1.0)
        self.assertLess(z_down, 1.0)
        self.assertAlmostEqual(step_media_zoom(MEDIA_ZOOM_LEVELS[-1], 1), MEDIA_ZOOM_LEVELS[-1])
        self.assertAlmostEqual(step_media_zoom(MEDIA_ZOOM_LEVELS[0], -1), MEDIA_ZOOM_LEVELS[0])

        small_g = compute_grid_card_metrics(MEDIA_ZOOM_LEVELS[0])
        base_g = compute_grid_card_metrics(1.0)
        large_g = compute_grid_card_metrics(MEDIA_ZOOM_LEVELS[-1])
        self.assertLess(small_g["card_w"], base_g["card_w"])
        self.assertGreater(large_g["card_w"], base_g["card_w"])
        self.assertLess(small_g["thumb_h"], base_g["thumb_h"])
        self.assertGreater(large_g["thumb_h"], base_g["thumb_h"])
        self.assertGreaterEqual(small_g["max_per_line"], base_g["max_per_line"])
        self.assertLessEqual(large_g["max_per_line"], base_g["max_per_line"])

        small_l = compute_list_row_metrics(MEDIA_ZOOM_LEVELS[0])
        base_l = compute_list_row_metrics(1.0)
        large_l = compute_list_row_metrics(MEDIA_ZOOM_LEVELS[-1])
        self.assertLess(small_l["thumb_w"], base_l["thumb_w"])
        self.assertGreater(large_l["thumb_w"], base_l["thumb_w"])
        self.assertLess(small_l["thumb_h"], base_l["thumb_h"])
        self.assertGreater(large_l["thumb_h"], base_l["thumb_h"])

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "cfg.json"
            cfg = AppConfig(
                library_zoom=1.5,
                imported_view_mode="list",
                imported_zoom=0.8,
            )
            cfg.save(cfg_path)
            loaded = AppConfig.load(cfg_path)
            self.assertAlmostEqual(loaded.library_zoom, 1.5)
            self.assertEqual(loaded.imported_view_mode, "list")
            self.assertAlmostEqual(loaded.imported_zoom, 0.8)

    def test_ascii_naming_and_copy_suffixes(self):
        self.assertEqual(sanitize_ascii_filename("Vídeo Ação 01:02"), "Video_Acao_01_02")
        self.assertEqual(sanitize_ascii_filename("   "), "captura")

        t_pt_img = default_capture_title("image", 1700000000, lang="pt_BR")
        t_en_img = default_capture_title("image", 1700000000, lang="en_US")
        t_vid = default_capture_title("video", 1700000000, lang="pt_BR")
        for title in (t_pt_img, t_en_img, t_vid):
            self.assertNotIn(" ", title)
            self.assertEqual(title, title.encode("ascii").decode("ascii"))
        self.assertTrue(t_pt_img.startswith("Captura_"))
        self.assertTrue(t_en_img.startswith("Capture_"))
        self.assertTrue(t_vid.startswith("Video_"))

        self.assertEqual(next_copy_name("Vídeo Demo", [], lang="pt_BR"), "Video_Demo_copia1")
        self.assertEqual(
            next_copy_name("Video_Demo_copia1", ["Video_Demo_copia1"], lang="pt_BR"),
            "Video_Demo_copia2",
        )
        self.assertEqual(
            next_copy_name("Video Demo", ["Video_Demo_copy1"], lang="en_US"),
            "Video_Demo_copy2",
        )

    def test_v2_to_v3_migration_imported_files_and_video_scenes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "lib_v2"
            root.mkdir(parents=True)
            (root / "captures").mkdir()
            db_path = root / "library.sqlite"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                PRAGMA user_version = 2;
                CREATE TABLE captures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    title_folded TEXT NOT NULL,
                    created_unix INTEGER NOT NULL,
                    updated_unix INTEGER NOT NULL DEFAULT 0,
                    media_type TEXT NOT NULL CHECK (media_type IN ('image', 'video')),
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    width INTEGER NOT NULL DEFAULT 0,
                    height INTEGER NOT NULL DEFAULT 0,
                    video_filename TEXT,
                    state TEXT NOT NULL CHECK (state IN ('pending', 'ready', 'deleting'))
                );
                """
            )
            conn.commit()
            conn.close()

            src_dir = Path(td) / "computer_media"
            sub_dir = src_dir / "nested"
            sub_dir.mkdir(parents=True)
            img1 = src_dir / "foto_teste.png"
            img2 = src_dir / "outra.jpg"
            nested_img = sub_dir / "nao_importar.png"
            ignored_txt = src_dir / "notas.txt"
            Image.new("RGBA", (80, 60), (255, 0, 0, 255)).save(img1)
            Image.new("RGB", (40, 30), (0, 255, 0)).save(img2)
            Image.new("RGBA", (20, 20), (0, 0, 255, 255)).save(nested_img)
            ignored_txt.write_text("ignore me", encoding="utf-8")

            with LibraryStore(root) as store:
                uv = sqlite3.connect(str(db_path)).execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(uv, SCHEMA_VERSION)

                # Non-recursive folder import skips nested/ and .txt
                imported = store.import_folder(src_dir)
                self.assertEqual(len(imported), 2)
                self.assertEqual({r.title for r in imported}, {"foto_teste", "outra"})

                # Re-importing same file deduplicates
                again = store.import_file(img1)
                self.assertEqual(again.id, next(r.id for r in imported if r.title == "foto_teste"))
                self.assertTrue(store.imported_preview_path(again.id).exists())

                # Removing from imported list NEVER deletes the original file
                store.remove_imported(again.id)
                self.assertTrue(img1.exists())
                self.assertFalse(store.imported_preview_path(again.id).exists())
                self.assertEqual(len(store.list_imported()), 1)

                # Non-destructive video scene persistence
                dummy_mp4 = Path(td) / "clip.mp4"
                dummy_mp4.write_bytes(b"ftypmp42dummy")
                vrec = store.insert_video(dummy_mp4, _make_frame(), title="Clip_01")
                vscene = Scene()
                vscene.annotations.append(
                    Annotation(id=vscene.allocate_id(), kind="arrow", x=10, y=10, x2=50, y2=40, start_sec=0.5, end_sec=2.0)
                )
                store.save_video_scene(vrec.id, vscene)
                loaded_vs = store.load_video_scene(vrec.id)
                self.assertEqual(len(loaded_vs.annotations), 1)
                self.assertAlmostEqual(loaded_vs.annotations[0].start_sec, 0.5)
                self.assertAlmostEqual(loaded_vs.annotations[0].end_sec, 2.0)


if __name__ == "__main__":
    unittest.main()
