"""SQLite-backed LibraryStore with atomic project files, crash recovery, and safe search."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from PIL import Image

from snaplin.config import xdg_data_dir
from snaplin.editor.renderer import render_scene_to_pil
from snaplin.models.frame import CaptureFrame
from snaplin.models.scene import Scene

SCHEMA_VERSION = 2


class StoreError(RuntimeError):
    """Raised on database schema mismatch or storage integrity errors."""


@dataclass(frozen=True)
class CaptureRecord:
    id: int
    title: str
    created_unix: int
    media_type: str  # image | video
    tags: list[str]
    width: int
    height: int
    video_filename: Optional[str] = None
    updated_unix: int = 0


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_UNSAFE_FNAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def sanitize_filename(title: str, fallback: str = "captura") -> str:
    """Turn a Library title into a clean, cross-platform filename stem matching the title."""
    cleaned = _UNSAFE_FNAME_RE.sub("-", (title or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or fallback


def _pil_to_png_bytes(img: Image.Image) -> bytes:
    import io

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="wb",
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
        delete=False,
    ) as tf:
        tmp = Path(tf.name)
        try:
            tf.write(data)
            tf.flush()
            os.fsync(tf.fileno())
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    try:
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _make_preview_png(img: Image.Image, max_side: int = 320) -> bytes:
    import io

    thumb = img.copy()
    thumb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    thumb.save(buf, format="PNG")
    return buf.getvalue()


class LibraryStore:
    """Single-owner SQLite + directory layout store.

    Layout under root:
      library.sqlite
      captures/<id>/source.png
      captures/<id>/project.json
      captures/<id>/preview.png
      captures/<id>/<video.mp4>   (for media_type == 'video')
    """

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = (root or xdg_data_dir()).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass
        self.captures_root = self.root / "captures"
        self.captures_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.chmod(self.captures_root, 0o700)
        except OSError:
            pass
        self.db_path = self.root / "library.sqlite"
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        try:
            if self.db_path.exists():
                os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        self._recover_incomplete_rows()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "LibraryStore":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def capture_dir(self, capture_id: int) -> Path:
        return self.captures_root / str(capture_id)

    def source_path(self, capture_id: int) -> Path:
        return self.capture_dir(capture_id) / "source.png"

    def project_path(self, capture_id: int) -> Path:
        return self.capture_dir(capture_id) / "project.json"

    def preview_path(self, capture_id: int) -> Path:
        return self.capture_dir(capture_id) / "preview.png"

    def named_image_path(self, capture_id: int, title: str) -> Path:
        return self.capture_dir(capture_id) / f"{sanitize_filename(title, 'captura')}.png"

    def video_path(self, rec: CaptureRecord) -> Path:
        vname = rec.video_filename or f"{sanitize_filename(rec.title, 'video')}.mp4"
        return self.capture_dir(rec.id) / vname

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        uv = cur.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            r[0]
            for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if uv == 0 and "captures" not in tables:
            cur.executescript(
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
                CREATE INDEX idx_captures_created ON captures (created_unix DESC);
                CREATE INDEX idx_captures_updated ON captures (updated_unix DESC);
                CREATE INDEX idx_captures_title ON captures (title_folded);
                """
            )
            self._conn.commit()
        elif uv == 1 and "captures" in tables:
            cols = {r["name"] for r in cur.execute("PRAGMA table_info(captures)").fetchall()}
            if "updated_unix" not in cols:
                cur.execute("ALTER TABLE captures ADD COLUMN updated_unix INTEGER NOT NULL DEFAULT 0")
            cur.execute("UPDATE captures SET updated_unix = created_unix WHERE updated_unix = 0")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_captures_updated ON captures (updated_unix DESC)")
            cur.execute("PRAGMA user_version = 2")
            self._conn.commit()
        elif uv != SCHEMA_VERSION:
            raise StoreError(
                f"Incompatible library database schema version: expected {SCHEMA_VERSION}, got {uv}"
            )

    def _recover_incomplete_rows(self) -> None:
        rows = self._conn.execute(
            "SELECT id, state FROM captures WHERE state IN ('pending', 'deleting')"
        ).fetchall()
        for row in rows:
            cid = int(row["id"])
            cdir = self.capture_dir(cid)
            if cdir.exists():
                shutil.rmtree(cdir, ignore_errors=True)
            self._conn.execute("DELETE FROM captures WHERE id = ?", (cid,))
        if rows:
            self._conn.commit()

    def _row_to_record(self, row: sqlite3.Row) -> CaptureRecord:
        try:
            tags = json.loads(row["tags_json"] or "[]")
            if not isinstance(tags, list):
                tags = []
        except Exception:
            tags = []
        created = int(row["created_unix"])
        updated_raw = row["updated_unix"] if "updated_unix" in row.keys() else created
        updated = int(updated_raw or created)
        return CaptureRecord(
            id=int(row["id"]),
            title=str(row["title"]),
            created_unix=created,
            media_type=str(row["media_type"]),
            tags=[str(t) for t in tags],
            width=int(row["width"]),
            height=int(row["height"]),
            video_filename=row["video_filename"],
            updated_unix=updated,
        )

    def insert_image(
        self,
        frame: CaptureFrame,
        scene: Optional[Scene] = None,
        *,
        title: Optional[str] = None,
        tags: Optional[list[str]] = None,
    ) -> CaptureRecord:
        now = int(time.time())
        final_title = title or datetime.fromtimestamp(now).strftime("Captura %Y-%m-%d %H-%M-%S")
        final_scene = scene or Scene()
        tags_list = [t.strip() for t in (tags or []) if t.strip()]

        # Step 1: Reserve AUTOINCREMENT id in pending state
        cur = self._conn.execute(
            """
            INSERT INTO captures (title, title_folded, created_unix, updated_unix, media_type, tags_json, width, height, state)
            VALUES (?, ?, ?, ?, 'image', ?, ?, ?, 'pending')
            """,
            (final_title, final_title.lower(), now, now, json.dumps(tags_list), frame.width, frame.height),
        )
        cid = int(cur.lastrowid)
        self._conn.commit()

        cdir = self.capture_dir(cid)
        if cdir.exists():
            self._conn.execute("DELETE FROM captures WHERE id = ?", (cid,))
            self._conn.commit()
            raise StoreError(f"Capture directory already exists for new id {cid}: {cdir}")

        try:
            cdir.mkdir(mode=0o700, parents=False, exist_ok=False)
            os.chmod(cdir, 0o700)
            _atomic_write_bytes(self.source_path(cid), frame.to_png_bytes())
            proj_bytes = json.dumps(final_scene.to_dict(), indent=2, ensure_ascii=False).encode("utf-8")
            _atomic_write_bytes(self.project_path(cid), proj_bytes)
            rendered = render_scene_to_pil(frame, final_scene)
            _atomic_write_bytes(self.preview_path(cid), _make_preview_png(rendered))
            named_path = self.named_image_path(cid, final_title)
            if named_path.name not in ("source.png", "preview.png"):
                _atomic_write_bytes(named_path, _pil_to_png_bytes(rendered))

            self._conn.execute("UPDATE captures SET state = 'ready' WHERE id = ?", (cid,))
            self._conn.commit()
        except Exception:
            shutil.rmtree(cdir, ignore_errors=True)
            self._conn.execute("DELETE FROM captures WHERE id = ?", (cid,))
            self._conn.commit()
            raise

        return self.get(cid)

    def insert_video(
        self,
        video_file: Path,
        preview_frame: Optional[CaptureFrame] = None,
        *,
        title: Optional[str] = None,
        tags: Optional[list[str]] = None,
    ) -> CaptureRecord:
        now = int(time.time())
        final_title = title or datetime.fromtimestamp(now).strftime("Vídeo %Y-%m-%d %H-%M-%S")
        tags_list = [t.strip() for t in (tags or []) if t.strip()]
        w = preview_frame.width if preview_frame else 0
        h = preview_frame.height if preview_frame else 0
        ext = video_file.suffix or ".mp4"
        vname = f"{sanitize_filename(final_title, 'video')}{ext}"

        cur = self._conn.execute(
            """
            INSERT INTO captures (title, title_folded, created_unix, updated_unix, media_type, tags_json, width, height, video_filename, state)
            VALUES (?, ?, ?, ?, 'video', ?, ?, ?, ?, 'pending')
            """,
            (final_title, final_title.lower(), now, now, json.dumps(tags_list), w, h, vname),
        )
        cid = int(cur.lastrowid)
        self._conn.commit()

        cdir = self.capture_dir(cid)
        try:
            cdir.mkdir(mode=0o700, parents=False, exist_ok=False)
            os.chmod(cdir, 0o700)
            shutil.copy2(video_file, cdir / vname)
            try:
                os.chmod(cdir / vname, 0o600)
            except OSError:
                pass
            if preview_frame is not None:
                _atomic_write_bytes(self.source_path(cid), preview_frame.to_png_bytes())
                _atomic_write_bytes(self.preview_path(cid), _make_preview_png(preview_frame.to_pil()))
            self._conn.execute("UPDATE captures SET state = 'ready' WHERE id = ?", (cid,))
            self._conn.commit()
        except Exception:
            shutil.rmtree(cdir, ignore_errors=True)
            self._conn.execute("DELETE FROM captures WHERE id = ?", (cid,))
            self._conn.commit()
            raise
        return self.get(cid)

    def get(self, capture_id: int) -> CaptureRecord:
        row = self._conn.execute(
            "SELECT * FROM captures WHERE id = ? AND state = 'ready'", (capture_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Capture id not found: {capture_id}")
        return self._row_to_record(row)

    def list(self, *, offset: int = 0, limit: int = 50, media_type: Optional[str] = None) -> list[CaptureRecord]:
        if media_type:
            rows = self._conn.execute(
                "SELECT * FROM captures WHERE state = 'ready' AND media_type = ? ORDER BY created_unix DESC, id DESC LIMIT ? OFFSET ?",
                (media_type, limit, offset),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM captures WHERE state = 'ready' ORDER BY created_unix DESC, id DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def search(self, query: str, *, offset: int = 0, limit: int = 50) -> list[CaptureRecord]:
        q = query.strip().lower()
        if not q:
            return self.list(offset=offset, limit=limit)
        pat = f"%{_escape_like(q)}%"
        rows = self._conn.execute(
            """
            SELECT * FROM captures
            WHERE state = 'ready'
              AND (title_folded LIKE ? ESCAPE '\\' OR lower(tags_json) LIKE ? ESCAPE '\\')
            ORDER BY created_unix DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (pat, pat, limit, offset),
        ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def load_frame(self, capture_id: int) -> CaptureFrame:
        self.get(capture_id)
        return CaptureFrame.from_png_bytes(self.source_path(capture_id).read_bytes(), source_kind="library")

    def load_scene(self, capture_id: int) -> Scene:
        self.get(capture_id)
        raw = json.loads(self.project_path(capture_id).read_text(encoding="utf-8"))
        return Scene.from_dict(raw)

    def update_scene(self, capture_id: int, frame: CaptureFrame, scene: Scene) -> None:
        rec = self.get(capture_id)
        proj_bytes = json.dumps(scene.to_dict(), indent=2, ensure_ascii=False).encode("utf-8")
        _atomic_write_bytes(self.project_path(capture_id), proj_bytes)
        rendered = render_scene_to_pil(frame, scene)
        _atomic_write_bytes(self.preview_path(capture_id), _make_preview_png(rendered))
        named_path = self.named_image_path(capture_id, rec.title)
        if named_path.name not in ("source.png", "preview.png"):
            _atomic_write_bytes(named_path, _pil_to_png_bytes(rendered))
        self._conn.execute(
            "UPDATE captures SET updated_unix = ? WHERE id = ?",
            (int(time.time()), capture_id),
        )
        self._conn.commit()

    def rename(self, capture_id: int, new_title: str) -> CaptureRecord:
        clean = new_title.strip()
        if not clean:
            raise ValueError("Title cannot be empty.")
        old_rec = self.get(capture_id)
        cdir = self.capture_dir(capture_id)
        new_video_filename = old_rec.video_filename

        if old_rec.media_type == "video":
            old_vname = old_rec.video_filename or "recording.mp4"
            old_vpath = cdir / old_vname
            ext = Path(old_vname).suffix or ".mp4"
            candidate_vname = f"{sanitize_filename(clean, 'video')}{ext}"
            new_vpath = cdir / candidate_vname
            if old_vpath.exists() and old_vpath != new_vpath:
                os.replace(old_vpath, new_vpath)
            new_video_filename = candidate_vname
        else:
            old_img = self.named_image_path(capture_id, old_rec.title)
            new_img = self.named_image_path(capture_id, clean)
            if (
                old_img.exists()
                and old_img.name not in ("source.png", "preview.png")
                and new_img.name not in ("source.png", "preview.png")
                and old_img != new_img
            ):
                os.replace(old_img, new_img)

        self._conn.execute(
            "UPDATE captures SET title = ?, title_folded = ?, video_filename = ?, updated_unix = ? WHERE id = ?",
            (clean, clean.lower(), new_video_filename, int(time.time()), capture_id),
        )
        self._conn.commit()
        return self.get(capture_id)

    def set_tags(self, capture_id: int, tags: list[str]) -> CaptureRecord:
        self.get(capture_id)
        cleaned = sorted({t.strip() for t in tags if t.strip()})
        self._conn.execute(
            "UPDATE captures SET tags_json = ?, updated_unix = ? WHERE id = ?",
            (json.dumps(cleaned), int(time.time()), capture_id),
        )
        self._conn.commit()
        return self.get(capture_id)

    def delete(self, capture_id: int) -> None:
        self.get(capture_id)
        self._conn.execute("UPDATE captures SET state = 'deleting' WHERE id = ?", (capture_id,))
        self._conn.commit()
        cdir = self.capture_dir(capture_id)
        if cdir.exists():
            shutil.rmtree(cdir)
        self._conn.execute("DELETE FROM captures WHERE id = ?", (capture_id,))
        self._conn.commit()


def sort_records(
    records: list[CaptureRecord],
    *,
    sort_by: str = "created",
    descending: bool = True,
) -> list[CaptureRecord]:
    """Return records sorted by 'created', 'updated', or 'name'."""
    if sort_by == "updated":
        return sorted(
            records,
            key=lambda r: (r.updated_unix or r.created_unix, r.id),
            reverse=descending,
        )
    if sort_by == "name":
        return sorted(
            records,
            key=lambda r: (r.title.casefold(), r.id),
            reverse=descending,
        )
    return sorted(
        records,
        key=lambda r: (r.created_unix, r.id),
        reverse=descending,
    )


def group_records_by_date(
    records: list[CaptureRecord],
    *,
    group_by: str = "none",
    sort_by: str = "created",
    descending: bool = True,
) -> list[tuple[Optional[date], list[CaptureRecord]]]:
    """Group records into date buckets ('none' | 'created' | 'updated') and sort each bucket."""
    if not records:
        return []
    if group_by not in ("created", "updated"):
        return [(None, sort_records(records, sort_by=sort_by, descending=descending))]

    buckets: dict[date, list[CaptureRecord]] = {}
    for rec in records:
        ts = (rec.updated_unix or rec.created_unix) if group_by == "updated" else rec.created_unix
        day = datetime.fromtimestamp(ts).date()
        buckets.setdefault(day, []).append(rec)

    group_desc = descending if sort_by == group_by else True
    ordered_days = sorted(buckets.keys(), reverse=group_desc)
    return [
        (day, sort_records(buckets[day], sort_by=sort_by, descending=descending))
        for day in ordered_days
    ]
