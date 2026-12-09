"""OS-level integration helpers for SnapLin: XDG Autostart and captures folder management."""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from snaplin import APP_ID, APP_NAME

_UNSAFE_STEM_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_COPY_SUFFIX_RE = re.compile(r"_(?:copia|copy)\d+$", re.IGNORECASE)


def sanitize_ascii_filename(name: str, fallback: str = "captura") -> str:
    """Convert any title/stem into a safe ASCII filename without accents or spaces."""
    raw = (name or "").strip()
    nfkd = unicodedata.normalize("NFKD", raw)
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    ascii_only = ascii_only.encode("ascii", "ignore").decode("ascii")
    cleaned = _UNSAFE_STEM_RE.sub("_", ascii_only)
    cleaned = re.sub(r"\s+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned)
    cleaned = re.sub(r"_-|-_", "-", cleaned)
    cleaned = cleaned.strip(" ._ -")
    return cleaned or fallback


def copy_suffix_word(lang: Optional[str] = None) -> str:
    """Return 'copy' for English or 'copia' for Portuguese (no accent)."""
    if lang is None:
        from snaplin.i18n import get_language

        lang = get_language()
    return "copy" if lang == "en_US" else "copia"


def strip_copy_suffix(stem: str) -> str:
    """Sanitize a filename stem and remove any trailing _copiaN or _copyN suffix."""
    clean = sanitize_ascii_filename(stem, fallback="")
    if not clean:
        return ""
    stripped = _COPY_SUFFIX_RE.sub("", clean).strip(" ._ -")
    return stripped or clean


def next_copy_name(
    base_name: str,
    existing_names: Iterable[str] = (),
    *,
    directory: Optional[Path] = None,
    ext: str = "",
    lang: Optional[str] = None,
) -> str:
    """Return the next sequential '<base>_copiaN' (or '<base>_copyN') name avoiding collisions."""
    root = strip_copy_suffix(base_name) or "captura"
    word = copy_suffix_word(lang)
    taken = {
        sanitize_ascii_filename(item, fallback="").lower()
        for item in existing_names
        if item
    }
    norm_ext = ""
    if ext:
        norm_ext = ext if ext.startswith(".") else f".{ext}"

    idx = 1
    while True:
        cand = f"{root}_{word}{idx}"
        cand_low = cand.lower()
        disk_clash = False
        if directory is not None:
            if norm_ext:
                disk_clash = (directory / f"{cand}{norm_ext}").exists()
            else:
                disk_clash = (directory / cand).exists()
        if cand_low not in taken and not disk_clash:
            return cand
        idx += 1


def default_capture_title(
    media_type: str,
    now: Optional[int] = None,
    *,
    lang: Optional[str] = None,
) -> str:
    """Return an accent-free, space-free default title for a new image or video capture."""
    ts = int(now) if now is not None else int(__import__("time").time())
    dt = datetime.fromtimestamp(ts)
    if media_type == "video":
        return dt.strftime("Video_%Y-%m-%d_%H-%M-%S")
    if lang is None:
        from snaplin.i18n import get_language

        lang = get_language()
    prefix = "Capture" if lang == "en_US" else "Captura"
    return dt.strftime(f"{prefix}_%Y-%m-%d_%H-%M-%S")


def default_captures_dir(home: Optional[Path] = None) -> Path:
    """Return the default captures folder: <HOME>/Pictures/snapLin."""
    base = home or Path.home()
    return base / "Pictures" / "snapLin"


def ensure_captures_dir(path: Optional[Path] = None) -> Path:
    """Ensure the captures destination folder exists and return its resolved Path."""
    target = (path or default_captures_dir()).expanduser()
    target.mkdir(parents=True, exist_ok=True)
    return target.resolve()


def _clean_stem(stem: str, fallback: str = "capture") -> str:
    return sanitize_ascii_filename(stem, fallback=fallback)


def unique_capture_filepath(directory: Path, stem: str, ext: str) -> Path:
    """Return a collision-free ASCII file path inside directory for the given stem and extension."""
    clean = sanitize_ascii_filename(stem, fallback="capture")
    norm_ext = ext if ext.startswith(".") else f".{ext}"
    candidate = directory / f"{clean}{norm_ext}"
    if not candidate.exists():
        return candidate
    copy_stem = next_copy_name(clean, directory=directory, ext=norm_ext)
    return directory / f"{copy_stem}{norm_ext}"


def save_image_to_captures_dir(directory: Path, title: str, png_bytes: bytes) -> Path:
    """Atomically write PNG image bytes into the user's configured captures folder."""
    target_dir = ensure_captures_dir(directory)
    target = unique_capture_filepath(target_dir, title, ".png")
    with tempfile.NamedTemporaryFile(
        mode="wb",
        dir=target_dir,
        prefix=f".{target.stem}.",
        suffix=".tmp",
        delete=False,
    ) as tf:
        tmp = Path(tf.name)
        try:
            tf.write(png_bytes)
            tf.flush()
            os.fsync(tf.fileno())
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    try:
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def save_video_to_captures_dir(directory: Path, title: str, src_video: Path) -> Path:
    """Atomically copy an MP4 recording into the user's configured captures folder."""
    target_dir = ensure_captures_dir(directory)
    ext = src_video.suffix or ".mp4"
    target = unique_capture_filepath(target_dir, title, ext)
    with tempfile.NamedTemporaryFile(
        dir=target_dir,
        prefix=f".{target.stem}.",
        suffix=".tmp",
        delete=False,
    ) as tf:
        tmp = Path(tf.name)
    try:
        shutil.copy2(src_video, tmp)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target


def xdg_autostart_dir(config_home: Optional[Path] = None) -> Path:
    base = config_home or Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "autostart"


def get_autostart_desktop_path(config_home: Optional[Path] = None) -> Path:
    return xdg_autostart_dir(config_home) / f"{APP_ID}.desktop"


_DESKTOP_EXEC_RESERVED = set(' \t\n"\'\\><~|&;$*?()`#')


def escape_desktop_exec_arg(arg: str) -> str:
    """Escape a single argument for a Freedesktop .desktop Exec= value."""
    if any(ch in arg for ch in ("\r", "\n", "\x00")):
        raise ValueError("Desktop Exec argument cannot contain control characters.")
    esc_pct = arg.replace("%", "%%")
    if not esc_pct or any(ch in _DESKTOP_EXEC_RESERVED for ch in esc_pct):
        inner = (
            esc_pct.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("`", "\\`")
            .replace("$", "\\$")
        )
        # Desktop Entry key-file string encoding escapes backslashes once more
        return f'"{inner}"'.replace("\\", "\\\\")
    return esc_pct


def format_desktop_exec_line(argv: list[str]) -> str:
    if not argv:
        raise ValueError("Desktop Exec argv cannot be empty.")
    return " ".join(escape_desktop_exec_arg(part) for part in argv)


def resolve_exec_argv() -> list[str]:
    """Resolve the best executable argv for SnapLin desktop/autostart entries."""
    local_bin = Path.home() / ".local" / "bin" / "snaplin"
    if local_bin.exists() and os.access(local_bin, os.X_OK):
        return [str(local_bin)]
    repo_bin = Path(__file__).resolve().parent.parent / "bin" / "snaplin"
    if repo_bin.exists():
        return [str(repo_bin)]
    which = shutil.which("snaplin")
    if which:
        return [which]
    return [sys.executable, "-m", "snaplin.main"]


def resolve_exec_command() -> str:
    """Resolve the best executable command for SnapLin desktop/autostart entries."""
    return format_desktop_exec_line(resolve_exec_argv())


def set_autostart_enabled(
    enabled: bool,
    *,
    config_home: Optional[Path] = None,
    exec_cmd: Optional[str] = None,
) -> Path:
    """Create or remove the XDG Autostart .desktop entry for SnapLin."""
    desktop_path = get_autostart_desktop_path(config_home)
    if not enabled:
        desktop_path.unlink(missing_ok=True)
        return desktop_path

    desktop_path.parent.mkdir(parents=True, exist_ok=True)
    if exec_cmd:
        exec_line = format_desktop_exec_line([exec_cmd, "--background"])
    else:
        exec_line = format_desktop_exec_line(resolve_exec_argv() + ["--background"])
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        f"Name={APP_NAME}\n"
        "Comment=SnapLin Screen Capture & Editor\n"
        "Comment[pt_BR]=SnapLin Captura de Tela e Editor\n"
        f"Exec={exec_line}\n"
        f"Icon={APP_ID}\n"
        "Terminal=false\n"
        "Categories=Graphics;Utility;\n"
        "X-GNOME-Autostart-enabled=true\n"
    )
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=desktop_path.parent,
        prefix=f".{desktop_path.name}.",
        suffix=".tmp",
        delete=False,
    ) as tf:
        tmp = Path(tf.name)
        try:
            tf.write(content)
            tf.flush()
            os.fsync(tf.fileno())
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    try:
        os.chmod(tmp, 0o644)
        os.replace(tmp, desktop_path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return desktop_path


def is_autostart_enabled(config_home: Optional[Path] = None) -> bool:
    """Return True if a valid, enabled XDG autostart entry exists for SnapLin."""
    desktop_path = get_autostart_desktop_path(config_home)
    if not desktop_path.exists():
        return False
    try:
        lines = desktop_path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return False
    for raw in lines:
        line = raw.strip()
        if line.lower() == "hidden=true":
            return False
        if line.lower() == "x-gnome-autostart-enabled=false":
            return False
    return True
