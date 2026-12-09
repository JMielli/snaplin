"""Main Adw.Application orchestrator for SnapLin: CLI, background hold, dual backends, capture, editor & settings."""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import sys
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from typing import Optional


def _init_x11_threads() -> None:
    """Initialize Xlib multithreaded locking before GTK/GStreamer opens any X11 display."""
    try:
        x11 = ctypes.CDLL("libX11.so.6")
        x11.XInitThreads()
    except Exception:
        pass


_init_x11_threads()

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from snaplin import APP_ID
from snaplin.branding import ICON_THEME_DIR
from snaplin.capture.base import CaptureStateMachine
from snaplin.capture.detector import create_capture_backend, detect_session_kind
from snaplin.capture.hotkeys import X11HotkeyManager
from snaplin.capture.region_overlay import RegionSelectionOverlay
from snaplin.capture.window_pos import get_window_position, schedule_restore_window_position
from snaplin.config import CAPTURE_ACTION_IDS, AppConfig
from snaplin.export.still import copy_png_to_clipboard, encode_still
from snaplin.i18n import set_language, tr
from snaplin.library.store import LibraryStore
from snaplin.models.capture_spec import CaptureMode, CaptureRequest, SelectionMode
from snaplin.models.frame import CaptureFrame, Rect
from snaplin.models.scene import Scene
from snaplin.system import (
    ensure_captures_dir,
    is_autostart_enabled,
    save_image_to_captures_dir,
    save_video_to_captures_dir,
    set_autostart_enabled,
)
from snaplin.ui.capture_window import CaptureWindow, CountdownWindow, RecordingHudWindow
from snaplin.ui.editor_window import EditorWindow
from snaplin.ui.settings_window import SettingsWindow
from snaplin.ui.splash_window import SplashWindow
from snaplin.ui.tray import SnapLinTrayIcon
from snaplin.video.recorder import RecordingSpec, ScreenVideoRecorder, extract_video_frame

_ACTION_SPECS: dict[str, tuple[CaptureMode, SelectionMode]] = {
    "all_in_one": (CaptureMode.ALL_IN_ONE, SelectionMode.REGION),
    "image_region": (CaptureMode.IMAGE, SelectionMode.REGION),
    "image_window": (CaptureMode.IMAGE, SelectionMode.WINDOW),
    "image_fullscreen": (CaptureMode.IMAGE, SelectionMode.FULLSCREEN),
    "image_scrolling": (CaptureMode.IMAGE, SelectionMode.SCROLLING),
    "video_region": (CaptureMode.VIDEO, SelectionMode.REGION),
    "video_fullscreen": (CaptureMode.VIDEO, SelectionMode.FULLSCREEN),
}


def resolve_recording_shortcut_action(action_id: str, *, is_recording: bool) -> str:
    """Resolve what a global/CLI shortcut action should do given active recording state."""
    if action_id == "recording_pause":
        return "toggle_pause" if is_recording else "noop"
    if action_id == "recording_stop":
        return "stop_recording" if is_recording else "noop"
    if is_recording and action_id in ("video_region", "video_fullscreen", "all_in_one", "quick_capture"):
        return "toggle_pause"
    return "start_capture"


class SnapLinApplication(Adw.Application):
    def __init__(self, *, forced_backend: Optional[str] = None, start_mode: str = "capture") -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self._forced_backend = forced_backend
        self._start_mode = start_mode
        self._session_kind = forced_backend or detect_session_kind()
        self._config = AppConfig.load()
        set_language(self._config.language)
        try:
            ensure_captures_dir(self._config.resolved_captures_dir())
        except Exception:
            pass
        self._config.autostart = is_autostart_enabled()

        self._store = LibraryStore()
        self._fsm = CaptureStateMachine()
        self._backend = None
        self._hotkey: Optional[X11HotkeyManager] = None
        self._capture_win: Optional[CaptureWindow] = None
        self._editor_win: Optional[EditorWindow] = None
        self._settings_win: Optional[SettingsWindow] = None
        self._tray: Optional[SnapLinTrayIcon] = None
        self._splash_win: Optional[SplashWindow] = None
        self._splash_completed: bool = False
        self._active_recorder: Optional[ScreenVideoRecorder] = None
        self._active_hud: Optional[RecordingHudWindow] = None
        self._active_rec_tmpdir: Optional[Path] = None
        self._active_pw_session: Optional[dict] = None
        self._saved_capture_pos: Optional[tuple[int, int]] = None
        self._capture_win_was_visible: bool = False
        self._holding = False

        # Register app.capture action (for CLI / desktop shortcut fallback)
        act_cap = Gio.SimpleAction.new("capture", None)
        act_cap.connect("activate", lambda _a, _p: self.start_quick_capture())
        self.add_action(act_cap)

        act_quit = Gio.SimpleAction.new("quit", None)
        act_quit.connect("activate", lambda _a, _p: self._quit_cleanly())
        self.add_action(act_quit)

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        self._apply_theme()
        self._load_icons_and_css()
        try:
            self._backend = create_capture_backend(self._forced_backend)
        except Exception:
            self._backend = None

        if self._config.run_in_background and not self._holding:
            self.hold()
            self._holding = True

        self._start_hotkeys()

        self._tray = SnapLinTrayIcon(
            config=self._config,
            on_screenshot=lambda: self.start_capture_action("image_region"),
            on_video=lambda: self.start_capture_action("video_region"),
            on_settings=lambda: self.open_settings(None),
            on_open_app=self.show_capture_window,
            on_quit=self._quit_cleanly,
        )
        self._tray.start()
        if self._tray.is_registered and not self._holding:
            self.hold()
            self._holding = True

    def _start_hotkeys(self) -> None:
        if self._session_kind != "x11":
            return
        if self._hotkey is not None:
            self._hotkey.reload(self._config.shortcuts)
            return
        self._hotkey = X11HotkeyManager(
            self._config.shortcuts,
            lambda aid: GLib.idle_add(self.start_capture_action, aid),
        )
        self._hotkey.start()

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        argv = command_line.get_arguments()[1:]
        if "--quit" in argv:
            self._quit_cleanly()
        elif "--capture-action" in argv:
            idx = argv.index("--capture-action")
            action_id = argv[idx + 1] if idx + 1 < len(argv) else "all_in_one"
            self.start_capture_action(action_id)
        elif "--capture" in argv:
            self.start_quick_capture()
        elif "--editor" in argv:
            self.show_editor()
        elif "--settings" in argv:
            self._splash_completed = True
            self.open_settings(None)
        elif "--show" in argv:
            self._splash_completed = True
            self.show_capture_window()
        elif "--background" in argv:
            self._splash_completed = True
            if not self._holding:
                self.hold()
                self._holding = True
        else:
            self.activate()
        return 0

    def do_activate(self) -> None:
        if self._start_mode == "editor":
            self._splash_completed = True
            self.show_editor()
        elif self._start_mode == "background":
            self._splash_completed = True
            if not self._holding:
                self.hold()
                self._holding = True
        elif self._start_mode == "show":
            self._splash_completed = True
            self.show_capture_window()
        elif self._start_mode == "settings":
            self._splash_completed = True
            self.open_settings(None)
        elif not self._splash_completed:
            self._show_startup_splash()
        else:
            self.show_capture_window()

    def _show_startup_splash(self) -> None:
        if self._splash_win is not None:
            self._splash_win.present()
            return
        temp_hold = False
        if not self._holding:
            self.hold()
            self._holding = True
            temp_hold = True

        splash = SplashWindow(app=self)
        self._splash_win = splash
        splash.set_progress(0.22, tr("splash_loading_config"))
        splash.present()

        def step2() -> bool:
            splash.set_progress(0.55, tr("splash_loading_backend"))
            return False

        def step3() -> bool:
            splash.set_progress(0.84, tr("splash_loading_tray"))
            return False

        def step4() -> bool:
            tray_active = bool(self._tray is not None and self._tray.is_registered)
            splash.set_progress(
                1.0,
                tr("splash_ready_tray") if tray_active else tr("splash_opening"),
            )

            def on_done() -> None:
                self._splash_win = None
                self._splash_completed = True
                if not tray_active:
                    self.show_capture_window()
                if temp_hold and not self._config.run_in_background and not tray_active and self._holding:
                    self.release()
                    self._holding = False

            splash.finish_and_close(260, on_done)
            return False

        GLib.timeout_add(240, step2)
        GLib.timeout_add(520, step3)
        GLib.timeout_add(820, step4)

    def _apply_theme(self) -> None:
        sm = Adw.StyleManager.get_default()
        if self._config.theme == "light":
            sm.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        else:
            sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK)

    def _set_theme(self, theme: str) -> None:
        self._config.theme = "light" if theme == "light" else "dark"
        self._config.save()
        self._apply_theme()

    def _toggle_theme(self) -> None:
        self._set_theme("light" if self._config.theme == "dark" else "dark")

    def _set_language(self, lang_code: str) -> None:
        resolved = set_language(lang_code)
        self._config.language = resolved
        self._config.save()
        if self._capture_win is not None:
            self._capture_win.refresh_language()
        if self._editor_win is not None:
            self._editor_win.refresh_language()
        if self._settings_win is not None:
            self._settings_win.rebuild_ui()
        if self._tray is not None:
            self._tray.refresh()

    def _set_autostart(self, enabled: bool) -> None:
        set_autostart_enabled(enabled)
        self._config.autostart = bool(enabled)
        self._config.save()

    def _set_run_in_background(self, enabled: bool) -> None:
        self._config.run_in_background = bool(enabled)
        self._config.save()
        tray_active = bool(self._tray is not None and self._tray.is_registered)
        if enabled and not self._holding:
            self.hold()
            self._holding = True
        elif not enabled and not tray_active and self._holding:
            self.release()
            self._holding = False

    def _set_captures_dir(self, new_dir: Path) -> None:
        resolved = ensure_captures_dir(new_dir)
        self._config.captures_dir = str(resolved)
        self._config.save()

    def _on_shortcuts_changed(self) -> None:
        self._config.save()
        self._start_hotkeys()
        if self._capture_win is not None:
            self._capture_win.refresh_hotkey_hint()
        if self._tray is not None:
            self._tray.refresh()

    def _load_icons_and_css(self) -> None:
        display = Gdk.Display.get_default()
        if display is not None:
            try:
                theme = Gtk.IconTheme.get_for_display(display)
                theme.add_search_path(str(ICON_THEME_DIR))
                Gtk.Window.set_default_icon_name(APP_ID)
            except Exception:
                pass
            css_path = Path(__file__).parent / "ui" / "style.css"
            if css_path.exists():
                prov = Gtk.CssProvider()
                prov.load_from_path(str(css_path))
                Gtk.StyleContext.add_provider_for_display(
                    display, prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                )

    def show_capture_window(self) -> None:
        if self._capture_win is None:
            monitors = []
            if self._backend is not None:
                try:
                    monitors = self._backend.list_monitors()
                except Exception:
                    monitors = []
            self._capture_win = CaptureWindow(
                app=self,
                config=self._config,
                session_kind=self._session_kind,
                on_capture=self.run_capture_request,
                on_open_editor=self.show_editor,
                on_open_settings=lambda: self.open_settings(self._capture_win),
                monitors=monitors,
            )
            self._capture_win.connect("close-request", self._on_capture_win_close)
        self._capture_win.set_visible(True)
        self._capture_win.present()
        schedule_restore_window_position(self._capture_win, self._saved_capture_pos)

    def _capture_window_save_pos(self) -> None:
        if self._capture_win is not None and self._capture_win.get_visible():
            pos = get_window_position(self._capture_win)
            if pos is not None:
                self._saved_capture_pos = pos

    def _on_capture_win_close(self, win: Gtk.Window) -> bool:
        if self._capture_win is not None:
            self._capture_win.save_preferences()
        self._capture_window_save_pos()
        tray_active = bool(self._tray is not None and self._tray.is_registered)
        if self._config.run_in_background or tray_active:
            win.set_visible(False)
            return True
        return False

    def show_editor(self) -> EditorWindow:
        if self._editor_win is None:
            self._editor_win = EditorWindow(
                app=self,
                config=self._config,
                store=self._store,
                on_new_capture=self.show_capture_window,
                on_toggle_theme=self._toggle_theme,
                on_open_settings=lambda: self.open_settings(self._editor_win),
            )
            self._editor_win.connect("close-request", self._on_editor_win_close)
        self._editor_win.set_visible(True)
        self._editor_win.present()
        return self._editor_win

    def _on_editor_win_close(self, win: Gtk.Window) -> bool:
        tray_active = bool(self._tray is not None and self._tray.is_registered)
        if self._config.run_in_background or tray_active:
            win.set_visible(False)
            return True
        return False

    def open_settings(self, parent: Optional[Gtk.Window] = None) -> None:
        if self._settings_win is not None:
            self._settings_win.set_transient_for(parent)
            self._settings_win.rebuild_ui()
            self._settings_win.present()
            return

        win = SettingsWindow(
            parent=parent,
            config=self._config,
            session_kind=self._session_kind,
            on_autostart_changed=self._set_autostart,
            on_background_changed=self._set_run_in_background,
            on_captures_dir_changed=self._set_captures_dir,
            on_language_changed=self._set_language,
            on_theme_changed=self._set_theme,
            on_shortcuts_changed=self._on_shortcuts_changed,
        )

        def on_close(_w) -> bool:
            self._settings_win = None
            return False

        win.connect("close-request", on_close)
        self.add_window(win)
        self._settings_win = win
        win.present()

    def _dispatch_recording_shortcut(self, action_id: str) -> bool:
        """Handle recording-aware shortcuts; returns True if handled without starting a capture."""
        is_rec = self._active_recorder is not None and self._active_hud is not None
        decision = resolve_recording_shortcut_action(action_id, is_recording=is_rec)
        if decision == "toggle_pause" and self._active_hud is not None:
            self._active_hud.toggle_pause()
            return True
        if decision == "stop_recording" and self._active_hud is not None:
            self._active_hud.request_stop()
            return True
        if decision == "noop":
            return True
        return False

    def start_quick_capture(self) -> bool:
        if self._dispatch_recording_shortcut("quick_capture"):
            return False
        mode = (
            CaptureMode(self._config.last_mode)
            if self._config.last_mode in ("all_in_one", "image", "video")
            else CaptureMode.ALL_IN_ONE
        )
        ms = self._config.get_mode_settings(mode.value)
        try:
            selection = SelectionMode(ms.selection)
        except ValueError:
            selection = SelectionMode.REGION
        req = CaptureRequest(
            mode=mode,
            selection=selection,
            delay_seconds=ms.delay_seconds,
            include_cursor=ms.include_cursor,
            preview_in_editor=ms.preview_in_editor,
            copy_to_clipboard=ms.copy_to_clipboard,
            record_mic=ms.record_mic,
        )
        self.run_capture_request(req)
        return False

    def start_capture_action(self, action_id: str) -> bool:
        if self._dispatch_recording_shortcut(action_id):
            return False
        mode, selection = _ACTION_SPECS.get(action_id, (CaptureMode.ALL_IN_ONE, SelectionMode.REGION))
        ms = self._config.get_mode_settings(mode.value)
        req = CaptureRequest(
            mode=mode,
            selection=selection,
            delay_seconds=ms.delay_seconds,
            include_cursor=ms.include_cursor,
            preview_in_editor=ms.preview_in_editor,
            copy_to_clipboard=ms.copy_to_clipboard,
            record_mic=ms.record_mic,
        )
        self.run_capture_request(req)
        return False

    def _hide_own_windows(self) -> None:
        self._capture_win_was_visible = bool(self._capture_win and self._capture_win.get_visible())
        self._capture_window_save_pos()
        if self._capture_win:
            self._capture_win.set_visible(False)
        if self._editor_win:
            self._editor_win.set_visible(False)

    def _restore_windows(self, open_editor: bool = False) -> None:
        if open_editor:
            self.show_editor()
        elif self._capture_win and self._capture_win_was_visible:
            self._capture_win.set_visible(True)
            self._capture_win.present()
            schedule_restore_window_position(self._capture_win, self._saved_capture_pos)

    def _run_after_delay(
        self,
        delay_seconds: int,
        label: str,
        on_ready,
        on_cancel=None,
    ) -> None:
        if delay_seconds <= 0:
            on_ready()
            return
        cd = CountdownWindow(
            seconds=delay_seconds,
            label=label,
            on_finished=on_ready,
            on_cancelled=on_cancel or (lambda: self._restore_windows(open_editor=False)),
        )
        cd.present()

    def run_capture_request(self, req: CaptureRequest) -> None:
        if self._backend is None:
            ed = self.show_editor()
            ed.show_toast(tr("toast_no_backend"))
            return

        self._hide_own_windows()
        settle = max(120, int(self._config.settle_ms))

        def begin() -> bool:
            if self._session_kind == "wayland":
                self._execute_wayland_capture(req)
            else:
                self._execute_x11_capture(req)
            return False

        GLib.timeout_add(settle, begin)

    def _execute_x11_capture(self, req: CaptureRequest) -> None:
        assert self._backend is not None
        if req.selection == SelectionMode.FULLSCREEN:
            target_rect: Optional[Rect] = None
            if req.monitor_index is not None:
                monitors = self._backend.list_monitors()
                if 0 <= req.monitor_index < len(monitors):
                    target_rect = monitors[req.monitor_index].rect
            if req.mode == CaptureMode.VIDEO:
                self._run_after_delay(
                    req.delay_seconds,
                    tr("countdown_recording"),
                    lambda: self._start_video_recording(rect=target_rect, req=req),
                )
                return

            def take_fullscreen() -> None:
                assert self._backend is not None
                if target_rect is not None:
                    frame = self._backend.capture_region(target_rect, include_cursor=req.include_cursor)
                else:
                    frame = self._backend.capture_fullscreen(include_cursor=req.include_cursor)
                self._deliver_captured_frame(frame, req)

            self._run_after_delay(req.delay_seconds, tr("countdown_capture"), take_fullscreen)
            return

        # Freeze screen + enumerate windows for crosshair/loupe overlay
        frozen = self._backend.capture_fullscreen(include_cursor=req.include_cursor)
        windows = self._backend.list_windows()
        default_action = (
            "scrolling"
            if req.selection == SelectionMode.SCROLLING
            else (
                "video"
                if req.mode == CaptureMode.VIDEO
                else ("all_in_one" if req.mode == CaptureMode.ALL_IN_ONE else "image")
            )
        )

        def on_selected(rect: Rect, action: str) -> None:
            if action == "video":
                self._run_after_delay(
                    req.delay_seconds,
                    tr("countdown_recording"),
                    lambda: self._start_video_recording(rect=rect, req=req),
                )
            elif action == "scrolling":
                self._run_after_delay(
                    req.delay_seconds,
                    tr("countdown_scrolling"),
                    lambda: self._run_x11_scrolling(rect, req),
                )
            else:
                effective_req = req
                if action == "image_editor":
                    effective_req = replace(req, preview_in_editor=True)
                elif action == "image_copy":
                    effective_req = replace(req, preview_in_editor=False, copy_to_clipboard=True)

                if effective_req.delay_seconds > 0:
                    self._run_after_delay(
                        effective_req.delay_seconds,
                        tr("countdown_capture"),
                        lambda r=effective_req: self._capture_x11_region_now(rect, r),
                    )
                else:
                    frame = frozen.crop(rect)
                    self._deliver_captured_frame(frame, effective_req)

        def on_cancelled() -> None:
            self._restore_windows(open_editor=False)

        overlay = RegionSelectionOverlay(
            frozen_frame=frozen,
            windows=windows,
            on_selected=on_selected,
            on_cancelled=on_cancelled,
            allow_window_hover=(req.selection in (SelectionMode.WINDOW, SelectionMode.REGION) or req.mode == CaptureMode.ALL_IN_ONE),
            default_action=default_action,
        )
        overlay.present()

    def _capture_x11_region_now(self, rect: Rect, req: CaptureRequest) -> bool:
        assert self._backend is not None
        frame = self._backend.capture_region(rect, include_cursor=req.include_cursor)
        self._deliver_captured_frame(frame, req)
        return False

    def _execute_wayland_capture(self, req: CaptureRequest) -> None:
        assert self._backend is not None

        def worker():
            try:
                if req.mode == CaptureMode.VIDEO:
                    sess = self._backend.open_screencast_session(
                        cursor_mode=2 if req.include_cursor else 1,
                        restore_token=self._config.screencast_restore_token,
                    )
                    self._active_pw_session = sess
                    try:
                        if sess.get("restore_token"):
                            self._config.screencast_restore_token = sess["restore_token"]
                            self._config.save()
                    except Exception:
                        self._close_active_pw_session()
                        raise
                    GLib.idle_add(
                        self._run_after_delay,
                        req.delay_seconds,
                        tr("countdown_recording"),
                        lambda: self._start_video_recording(None, req),
                        self._cancel_wayland_video_session,
                    )
                    return

                if req.delay_seconds > 0:
                    sess = self._backend.open_screencast_session(
                        cursor_mode=2 if req.include_cursor else 1,
                        restore_token=self._config.screencast_restore_token,
                    )
                    try:
                        import time

                        time.sleep(req.delay_seconds)
                        frame = self._backend.grab_pipewire_frame(sess["pw_fd"], sess["node_id"])
                    finally:
                        self._backend.close_screencast_session(sess["session_handle"], sess["pw_fd"])
                else:
                    interactive = req.selection != SelectionMode.FULLSCREEN
                    frame = self._backend.capture_screenshot_portal(interactive=interactive)

                GLib.idle_add(self._deliver_captured_frame, frame, req)
            except Exception as exc:
                GLib.idle_add(self._on_capture_error, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _cleanup_recording_tmpdir(self, tmpdir: Optional[Path] = None) -> None:
        target = tmpdir if tmpdir is not None else self._active_rec_tmpdir
        if target is not None and target == self._active_rec_tmpdir:
            self._active_rec_tmpdir = None
        if target is not None:
            shutil.rmtree(target, ignore_errors=True)

    def _close_active_pw_session(self) -> None:
        sess = self._active_pw_session
        self._active_pw_session = None
        if sess and self._backend and hasattr(self._backend, "close_screencast_session"):
            try:
                self._backend.close_screencast_session(
                    sess["session_handle"],
                    sess.get("pw_fd"),
                )
            except Exception:
                pass

    def _cancel_wayland_video_session(self) -> None:
        self._close_active_pw_session()
        self._restore_windows(open_editor=False)

    def _run_x11_scrolling(self, rect: Rect, req: CaptureRequest) -> None:
        def worker():
            try:
                scroller = X11AutoScroller()
                stitched = scroller.capture_scrolling_region(self._backend, rect)
                GLib.idle_add(self._deliver_captured_frame, stitched, req)
            except Exception as exc:
                GLib.idle_add(self._on_capture_error, tr("toast_scrolling_failed", error=exc))

        threading.Thread(target=worker, daemon=True).start()

    def _start_video_recording(self, rect: Optional[Rect], req: CaptureRequest) -> bool:
        rec_tmpdir = Path(tempfile.mkdtemp(prefix="snaplin_rec_"))
        try:
            os.chmod(rec_tmpdir, 0o700)
        except OSError:
            pass
        tmp_mp4 = rec_tmpdir / "recording.mp4"
        pw = self._active_pw_session or {}
        spec = RecordingSpec(
            output_path=tmp_mp4,
            backend="wayland" if self._session_kind == "wayland" else "x11",
            region=rect,
            fps=30,
            include_cursor=req.include_cursor,
            record_mic=req.record_mic,
            pipewire_fd=pw.get("pw_fd"),
            pipewire_node_id=pw.get("node_id"),
        )
        try:
            recorder = ScreenVideoRecorder(spec)
            recorder.start()
            self._active_rec_tmpdir = rec_tmpdir
            self._active_recorder = recorder
        except Exception as exc:
            shutil.rmtree(rec_tmpdir, ignore_errors=True)
            self._close_active_pw_session()
            self._on_capture_error(tr("toast_rec_start_error", error=exc))
            return False

        monitors = []
        if self._backend is not None:
            try:
                monitors = self._backend.list_monitors()
            except Exception:
                monitors = []
        hud = RecordingHudWindow(
            on_pause_toggle=lambda p: recorder.pause() if p else recorder.resume(),
            on_stop=self._stop_video_recording,
            initial_mic_enabled=req.record_mic and recorder.has_audio_track,
            mic_available=recorder.has_audio_track,
            on_mic_toggle=lambda enabled: recorder.set_mic_muted(not enabled),
            monitors=monitors,
            session_kind=self._session_kind,
        )
        self._active_hud = hud
        hud.present()
        schedule_restore_window_position(hud, self._saved_capture_pos)
        return False

    def _stop_video_recording(self) -> None:
        rec_obj = self._active_recorder
        rec_tmpdir = self._active_rec_tmpdir
        self._active_recorder = None
        self._active_hud = None
        self._active_rec_tmpdir = None
        if rec_obj is None:
            self._cleanup_recording_tmpdir(rec_tmpdir)
            return

        def worker() -> None:
            try:
                mp4_path = rec_obj.stop()
                preview_frame = None
                try:
                    preview_frame = extract_video_frame(mp4_path, timestamp_sec=0.2)
                except Exception:
                    pass
                GLib.idle_add(
                    self._finish_stopped_video,
                    mp4_path,
                    preview_frame,
                    rec_obj.audio_fallback_reason,
                    None,
                    rec_tmpdir,
                )
            except Exception as exc:
                GLib.idle_add(
                    self._finish_stopped_video,
                    None,
                    None,
                    rec_obj.audio_fallback_reason,
                    str(exc),
                    rec_tmpdir,
                )

        threading.Thread(target=worker, daemon=True, name="snaplin-stop-rec").start()

    def _finish_stopped_video(
        self,
        mp4_path: Optional[Path],
        preview_frame: Optional[CaptureFrame],
        audio_fallback_reason: Optional[str],
        error_msg: Optional[str],
        rec_tmpdir: Optional[Path] = None,
    ) -> bool:
        self._close_active_pw_session()

        try:
            if error_msg or mp4_path is None:
                self._on_capture_error(tr("toast_rec_finish_error", error=error_msg or "unknown"))
                return False

            record = self._store.insert_video(mp4_path, preview_frame=preview_frame)
            saved_path = save_video_to_captures_dir(
                self._config.resolved_captures_dir(), record.title, mp4_path
            )
            ed = self.show_editor()
            ed.open_record(record)
            if audio_fallback_reason:
                ed.show_toast(tr("toast_video_saved_no_audio", path=str(saved_path)))
            else:
                ed.show_toast(tr("toast_video_saved", path=str(saved_path)))
        except Exception as exc:
            self._on_capture_error(tr("toast_rec_finish_error", error=exc))
        finally:
            if rec_tmpdir is not None:
                self._cleanup_recording_tmpdir(rec_tmpdir)
            elif mp4_path is not None:
                try:
                    mp4_path.unlink(missing_ok=True)
                except OSError:
                    pass
        return False

    def _deliver_captured_frame(self, frame: CaptureFrame, req: CaptureRequest) -> bool:
        scene = Scene()
        rec = self._store.insert_image(frame, scene)
        png_bytes = encode_still(frame, scene, "png")
        saved_path: Optional[Path] = None
        try:
            saved_path = save_image_to_captures_dir(
                self._config.resolved_captures_dir(), rec.title, png_bytes
            )
        except Exception:
            pass
        if req.copy_to_clipboard:
            copy_png_to_clipboard(png_bytes, file_path=saved_path)
        if req.preview_in_editor:
            ed = self.show_editor()
            ed.open_record(rec)
            dest_label = str(saved_path) if saved_path else rec.title
            if req.copy_to_clipboard:
                ed.show_toast(tr("toast_image_saved_clip", path=dest_label))
            else:
                ed.show_toast(tr("toast_image_saved", path=dest_label))
        else:
            if req.copy_to_clipboard:
                try:
                    notif = Gio.Notification.new(tr("notif_copied_title"))
                    notif.set_body(tr("notif_copied_body"))
                    self.send_notification("capture-copied", notif)
                except Exception:
                    pass
            self._restore_windows(open_editor=False)
        return False

    def _on_capture_error(self, message: str) -> bool:
        ed = self.show_editor()
        ed.show_toast(message)
        return False

    def _quit_cleanly(self) -> None:
        if self._active_recorder is not None:
            rec_obj = self._active_recorder
            self._active_recorder = None
            self._active_hud = None
            try:
                rec_obj.stop(timeout_sec=2.0)
            except Exception:
                pass
        self._cleanup_recording_tmpdir()
        self._close_active_pw_session()
        if self._capture_win is not None:
            self._capture_win.save_preferences()
        if self._hotkey:
            self._hotkey.stop()
        if self._tray:
            self._tray.stop()
        if self._holding:
            self.release()
            self._holding = False
        self._store.close()
        self.quit()


def main(argv: Optional[list[str]] = None) -> int:
    _init_x11_threads()
    parser = argparse.ArgumentParser(prog="snaplin", description="SnapLin — Linux screen capture & editor")
    parser.add_argument("--capture", action="store_true", help="Dispara uma captura imediatamente")
    parser.add_argument(
        "--capture-action",
        choices=list(CAPTURE_ACTION_IDS),
        default=None,
        help="Dispara uma função de captura específica",
    )
    parser.add_argument("--editor", action="store_true", help="Abre diretamente a janela do Editor")
    parser.add_argument("--settings", action="store_true", help="Abre diretamente a janela de Configurações")
    parser.add_argument("--show", action="store_true", help="Abre diretamente a janela principal do SnapLin")
    parser.add_argument("--background", action="store_true", help="Inicia em segundo plano aguardando atalhos")
    parser.add_argument("--quit", action="store_true", help="Encerra uma instância em execução na bandeja")
    parser.add_argument("--backend", choices=["x11", "wayland"], default=None, help="Força backend gráfico")
    args, unknown = parser.parse_known_args(argv)

    start_mode = (
        "editor"
        if args.editor
        else (
            "settings"
            if args.settings
            else ("show" if args.show else ("background" if args.background else "capture"))
        )
    )
    app = SnapLinApplication(forced_backend=args.backend, start_mode=start_mode)
    fwd = [sys.argv[0]]
    if args.quit:
        fwd.append("--quit")
    elif args.capture_action:
        fwd.extend(["--capture-action", args.capture_action])
    elif args.capture:
        fwd.append("--capture")
    elif args.editor:
        fwd.append("--editor")
    elif args.settings:
        fwd.append("--settings")
    elif args.show:
        fwd.append("--show")
    elif args.background:
        fwd.append("--background")
    fwd.extend(unknown)
    return app.run(fwd)


if __name__ == "__main__":
    raise SystemExit(main())
