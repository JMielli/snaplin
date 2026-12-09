"""XDG configuration and capture profile persistence for SnapLin."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from snaplin.system import default_captures_dir

CAPTURE_ACTION_IDS: tuple[str, ...] = (
    "all_in_one",
    "image_region",
    "image_window",
    "image_fullscreen",
    "image_scrolling",
    "video_region",
    "video_fullscreen",
    "recording_pause",
    "recording_stop",
)


def default_shortcuts() -> dict[str, str]:
    return {
        "all_in_one": "Ctrl+Shift+S",
        "image_region": "Ctrl+Shift+1",
        "image_window": "Ctrl+Shift+2",
        "image_fullscreen": "Ctrl+Shift+3",
        "image_scrolling": "Ctrl+Shift+4",
        "video_region": "Ctrl+Shift+5",
        "video_fullscreen": "Ctrl+Shift+6",
        "recording_pause": "Ctrl+Shift+P",
        "recording_stop": "Ctrl+Shift+E",
    }


def xdg_config_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "snaplin"


def xdg_data_dir() -> Path:
    base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "snaplin"


@dataclass
class CaptureProfile:
    id: str
    name: str
    mode: str = "all_in_one"  # all_in_one | image | video
    selection: str = "region"  # region | window | fullscreen | scrolling
    delay_seconds: int = 0
    include_cursor: bool = True
    preview_in_editor: bool = True
    copy_to_clipboard: bool = False
    record_mic: bool = True
    record_system_audio: bool = False
    hotkey: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CaptureProfile":
        valid = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in data.items() if k in valid}
        return cls(**filtered)


@dataclass
class ModeCaptureSettings:
    """Persisted capture options for an individual CaptureMode."""

    selection: str = "region"  # region | window | fullscreen | scrolling
    delay_seconds: int = 0
    include_cursor: bool = True
    preview_in_editor: bool = True
    copy_to_clipboard: bool = False
    record_mic: bool = True
    active_profile_id: str = ""
    monitor_name: str = ""  # "" = primary, "__all__" = all monitors, or monitor name

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ModeCaptureSettings":
        valid = {f for f in cls.__dataclass_fields__}
        filtered = {k: v for k, v in data.items() if k in valid}
        return cls(**filtered)


def default_mode_settings() -> dict[str, ModeCaptureSettings]:
    return {
        "all_in_one": ModeCaptureSettings(
            selection="region",
            delay_seconds=0,
            include_cursor=True,
            preview_in_editor=True,
            copy_to_clipboard=False,
            record_mic=True,
            active_profile_id="all_in_one",
        ),
        "image": ModeCaptureSettings(
            selection="region",
            delay_seconds=0,
            include_cursor=True,
            preview_in_editor=True,
            copy_to_clipboard=False,
            record_mic=False,
            active_profile_id="",
        ),
        "video": ModeCaptureSettings(
            selection="region",
            delay_seconds=0,
            include_cursor=True,
            preview_in_editor=True,
            copy_to_clipboard=False,
            record_mic=True,
            active_profile_id="video_region",
        ),
    }


def default_profiles() -> list[CaptureProfile]:
    return [
        # All-in-One quick profiles
        CaptureProfile(
            id="all_in_one",
            name="Região Inteligente",
            mode="all_in_one",
            selection="region",
            include_cursor=True,
            preview_in_editor=True,
            record_mic=True,
            hotkey="Ctrl+Shift+S",
        ),
        CaptureProfile(
            id="all_in_one_window",
            name="Janela Inteligente",
            mode="all_in_one",
            selection="window",
            include_cursor=True,
            preview_in_editor=True,
            record_mic=True,
        ),
        CaptureProfile(
            id="all_in_one_delay",
            name="Região com Atraso (3s)",
            mode="all_in_one",
            selection="region",
            delay_seconds=3,
            include_cursor=True,
            preview_in_editor=True,
            record_mic=True,
        ),
        CaptureProfile(
            id="all_in_one_fullscreen",
            name="Tela Cheia Rápida",
            mode="all_in_one",
            selection="fullscreen",
            include_cursor=True,
            preview_in_editor=True,
            record_mic=True,
        ),
        # Image quick profiles
        CaptureProfile(
            id="image_region_clip",
            name="Região para Clipboard",
            mode="image",
            selection="region",
            include_cursor=False,
            preview_in_editor=True,
            copy_to_clipboard=True,
        ),
        CaptureProfile(
            id="image_window",
            name="Janela para Editor",
            mode="image",
            selection="window",
            include_cursor=False,
            preview_in_editor=True,
            copy_to_clipboard=False,
        ),
        CaptureProfile(
            id="fullscreen_delay",
            name="Tela Cheia (3s)",
            mode="image",
            selection="fullscreen",
            delay_seconds=3,
            include_cursor=True,
            preview_in_editor=True,
        ),
        CaptureProfile(
            id="scrolling_page",
            name="Página Longa (Auto-Scroll)",
            mode="image",
            selection="scrolling",
            include_cursor=False,
            preview_in_editor=True,
        ),
        # Video quick profiles
        CaptureProfile(
            id="video_region",
            name="Região MP4 (Com Áudio)",
            mode="video",
            selection="region",
            include_cursor=True,
            preview_in_editor=True,
            record_mic=True,
            record_system_audio=False,
        ),
        CaptureProfile(
            id="video_region_mute",
            name="Região MP4 (Sem Áudio)",
            mode="video",
            selection="region",
            include_cursor=True,
            preview_in_editor=True,
            record_mic=False,
            record_system_audio=False,
        ),
        CaptureProfile(
            id="video_window",
            name="Janela MP4",
            mode="video",
            selection="window",
            include_cursor=True,
            preview_in_editor=True,
            record_mic=True,
            record_system_audio=False,
        ),
        CaptureProfile(
            id="video_fullscreen",
            name="Tela Cheia MP4 (3s)",
            mode="video",
            selection="fullscreen",
            delay_seconds=3,
            include_cursor=True,
            preview_in_editor=True,
            record_mic=True,
            record_system_audio=False,
        ),
    ]


@dataclass
class AppConfig:
    theme: str = "dark"  # dark | light
    language: str = "pt_BR"  # pt_BR | en_US
    autostart: bool = False
    captures_dir: str = ""  # empty = ~/Pictures/snapLin
    settle_ms: int = 250
    run_in_background: bool = True
    global_hotkey: str = "Ctrl+Shift+S"
    shortcuts: dict[str, str] = field(default_factory=default_shortcuts)
    last_mode: str = "all_in_one"
    last_selection: str = "region"
    delay_seconds: int = 0
    include_cursor: bool = True
    preview_in_editor: bool = True
    copy_to_clipboard: bool = False
    record_mic: bool = True
    record_system_audio: bool = False
    screencast_restore_token: str = ""
    editor_sidebar_width: int = 280
    editor_tray_height: int = 112
    video_timeline_height: int = 156
    editor_sidebar_visible: bool = True
    library_sort_by: str = "created"  # created | updated | name
    library_sort_desc: bool = True
    library_group_by: str = "none"  # none | created | updated
    library_view_mode: str = "grid"  # grid | list
    library_zoom: float = 1.0
    imported_view_mode: str = "grid"  # grid | list
    imported_zoom: float = 1.0
    profiles: list[CaptureProfile] = field(default_factory=default_profiles)
    mode_settings: dict[str, ModeCaptureSettings] = field(default_factory=default_mode_settings)

    def profiles_for_mode(self, mode: str) -> list[CaptureProfile]:
        return [p for p in self.profiles if p.mode == mode]

    def get_mode_settings(self, mode: str) -> ModeCaptureSettings:
        defaults = default_mode_settings()
        target_mode = mode if mode in defaults else "all_in_one"
        if target_mode not in self.mode_settings or not isinstance(
            self.mode_settings[target_mode], ModeCaptureSettings
        ):
            self.mode_settings[target_mode] = defaults[target_mode]
        ms = self.mode_settings[target_mode]
        if target_mode == "video" and ms.selection == "scrolling":
            ms.selection = "region"
        return ms

    def set_mode_settings(
        self,
        mode: str,
        settings: ModeCaptureSettings,
        *,
        make_active: bool = True,
    ) -> None:
        target_mode = mode if mode in ("all_in_one", "image", "video") else "all_in_one"
        if target_mode == "video" and settings.selection == "scrolling":
            settings.selection = "region"
        self.mode_settings[target_mode] = settings
        if make_active or target_mode == self.last_mode:
            self.last_mode = target_mode
            self.last_selection = settings.selection
            self.delay_seconds = int(settings.delay_seconds)
            self.include_cursor = bool(settings.include_cursor)
            self.preview_in_editor = bool(settings.preview_in_editor)
            self.copy_to_clipboard = bool(settings.copy_to_clipboard)
            self.record_mic = bool(settings.record_mic)

    def resolved_captures_dir(self) -> Path:
        raw = (self.captures_dir or "").strip()
        if raw:
            return Path(raw).expanduser()
        return default_captures_dir()

    def set_shortcut(self, action_id: str, spec: str) -> Optional[str]:
        """Assign spec to action_id, deduplicating across other actions. Returns displaced action_id if any."""
        from snaplin.capture.hotkeys import normalize_hotkey

        norm = normalize_hotkey(spec)
        displaced: Optional[str] = None
        if norm:
            for k, existing in list(self.shortcuts.items()):
                if k != action_id and normalize_hotkey(existing) == norm:
                    self.shortcuts[k] = ""
                    displaced = k
                    if k == "all_in_one":
                        self.global_hotkey = ""
        self.shortcuts[action_id] = norm
        if action_id == "all_in_one":
            self.global_hotkey = norm
        return displaced

    def reset_shortcuts(self) -> None:
        self.shortcuts = default_shortcuts()
        self.global_hotkey = self.shortcuts["all_in_one"]

    def save(self, path: Path | None = None) -> None:
        target = path or (xdg_config_dir() / "config.json")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path is None:
            try:
                os.chmod(target.parent, 0o700)
            except OSError:
                pass
        self.global_hotkey = self.shortcuts.get("all_in_one", self.global_hotkey)
        payload = asdict(self)
        data = json.dumps(payload, indent=2, ensure_ascii=False)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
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

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        target = path or (xdg_config_dir() / "config.json")
        if not target.exists():
            return cls()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except Exception:
            return cls()
        profiles_raw = raw.pop("profiles", None)
        shortcuts_raw = raw.pop("shortcuts", None)
        mode_settings_raw = raw.pop("mode_settings", None)
        valid = {
            f
            for f in cls.__dataclass_fields__
            if f not in ("profiles", "shortcuts", "mode_settings")
        }
        cfg = cls(**{k: v for k, v in raw.items() if k in valid})

        merged_shortcuts = default_shortcuts()
        if isinstance(shortcuts_raw, dict):
            for k in CAPTURE_ACTION_IDS:
                if k in shortcuts_raw and isinstance(shortcuts_raw[k], str):
                    merged_shortcuts[k] = shortcuts_raw[k]
        elif "global_hotkey" in raw and isinstance(raw["global_hotkey"], str):
            merged_shortcuts["all_in_one"] = raw["global_hotkey"]
        cfg.shortcuts = merged_shortcuts
        cfg.global_hotkey = merged_shortcuts.get("all_in_one", cfg.global_hotkey)

        if isinstance(profiles_raw, list) and profiles_raw:
            loaded_profiles = [
                CaptureProfile.from_dict(p) for p in profiles_raw if isinstance(p, dict)
            ]
            seen_ids = {p.id for p in loaded_profiles}
            for builtin in default_profiles():
                if builtin.id not in seen_ids:
                    loaded_profiles.append(builtin)
            cfg.profiles = loaded_profiles

        merged_mode_settings = default_mode_settings()
        if isinstance(mode_settings_raw, dict):
            for m in ("all_in_one", "image", "video"):
                entry = mode_settings_raw.get(m)
                if isinstance(entry, dict):
                    merged_mode_settings[m] = ModeCaptureSettings.from_dict(entry)
        else:
            active_m = (
                cfg.last_mode if cfg.last_mode in ("all_in_one", "image", "video") else "all_in_one"
            )
            merged_mode_settings[active_m] = ModeCaptureSettings(
                selection=cfg.last_selection,
                delay_seconds=int(cfg.delay_seconds),
                include_cursor=bool(cfg.include_cursor),
                preview_in_editor=bool(cfg.preview_in_editor),
                copy_to_clipboard=bool(cfg.copy_to_clipboard),
                record_mic=bool(cfg.record_mic),
                active_profile_id="",
            )
        if merged_mode_settings["video"].selection == "scrolling":
            merged_mode_settings["video"].selection = "region"
        cfg.mode_settings = merged_mode_settings
        return cfg
