"""OS-level integration helpers for SnapLin: XDG Autostart and captures folder management."""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path
from typing import Optional

from snaplin import APP_ID, APP_NAME

_UNSAFE_STEM_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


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
    cleaned = _UNSAFE_STEM_RE.sub("-", (stem or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or fallback


def unique_capture_filepath(directory: Path, stem: str, ext: str) -> Path:
    """Return a collision-free file path inside directory for the given stem and extension."""
    clean = _clean_stem(stem)
    norm_ext = ext if ext.startswith(".") else f".{ext}"
    candidate = directory / f"{clean}{norm_ext}"
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        cand = directory / f"{clean} ({idx}){norm_ext}"
        if not cand.exists():
            return cand
        idx += 1


def save_image_to_captures_dir(directory: Path, title: str, png_bytes: bytes) -> Path:
    """Atomically write PNG image bytes into the user's configured captures folder."""
    target_dir = ensure_captures_dir(directory)
    target = unique_capture_filepath(target_dir, title, ".png")
    tmp = target.with_name(target.name + ".tmp")
    with tmp.open("wb") as f:
        f.write(png_bytes)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, target)
    return target


def save_video_to_captures_dir(directory: Path, title: str, src_video: Path) -> Path:
    """Atomically copy an MP4 recording into the user's configured captures folder."""
    target_dir = ensure_captures_dir(directory)
    ext = src_video.suffix or ".mp4"
    target = unique_capture_filepath(target_dir, title, ext)
    tmp = target.with_name(target.name + ".tmp")
    shutil.copy2(src_video, tmp)
    os.replace(tmp, target)
    return target


def xdg_autostart_dir(config_home: Optional[Path] = None) -> Path:
    base = config_home or Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "autostart"


def get_autostart_desktop_path(config_home: Optional[Path] = None) -> Path:
    return xdg_autostart_dir(config_home) / f"{APP_ID}.desktop"


def resolve_exec_command() -> str:
    """Resolve the best executable command for SnapLin desktop/autostart entries."""
    which = shutil.which("snaplin")
    if which:
        return which
    repo_bin = Path(__file__).resolve().parent.parent / "bin" / "snaplin"
    if repo_bin.exists():
        return str(repo_bin)
    return f"{sys.executable} -m snaplin.main"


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
    cmd = exec_cmd or resolve_exec_command()
    content = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Version=1.0\n"
        f"Name={APP_NAME}\n"
        "Comment=SnapLin Screen Capture & Editor\n"
        "Comment[pt_BR]=SnapLin Captura de Tela e Editor\n"
        f"Exec={cmd} --background\n"
        f"Icon={APP_ID}\n"
        "Terminal=false\n"
        "Categories=Graphics;Utility;\n"
        "X-GNOME-Autostart-enabled=true\n"
    )
    tmp = desktop_path.with_name(desktop_path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, desktop_path)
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
