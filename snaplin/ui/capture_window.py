"""SnapLin fixed-size minimalist Capture Window and floating Recording HUD."""

from __future__ import annotations

import time
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from snaplin.branding import create_brand_icon_widget
from snaplin.capture.base import MonitorInfo
from snaplin.capture.window_pos import compute_hud_orientation, get_window_geometry, move_window
from snaplin.config import AppConfig, CaptureProfile, ModeCaptureSettings
from snaplin.i18n import tr
from snaplin.models.capture_spec import CaptureMode, CaptureRequest, SelectionMode
from snaplin.ui.widgets import create_action_button, create_toggle_button

_DEFAULT_PROFILE_KEYS: dict[str, tuple[frozenset[str], str]] = {
    "all_in_one": (frozenset({"All-in-One", "Região Inteligente", "Smart Region"}), "profile_all_in_one"),
    "all_in_one_window": (frozenset({"Janela Inteligente", "Smart Window"}), "profile_all_in_one_window"),
    "all_in_one_delay": (frozenset({"Região com Atraso (3s)", "Region with Delay (3s)"}), "profile_all_in_one_delay"),
    "all_in_one_fullscreen": (frozenset({"Tela Cheia Rápida", "Quick Fullscreen"}), "profile_all_in_one_fullscreen"),
    "image_region_clip": (frozenset({"Região para Clipboard", "Region to Clipboard"}), "profile_image_region_clip"),
    "image_window": (frozenset({"Janela para Editor", "Window to Editor"}), "profile_image_window"),
    "fullscreen_delay": (frozenset({"Tela Cheia (3s)", "Fullscreen (3s)"}), "profile_fullscreen_delay"),
    "scrolling_page": (frozenset({"Página Longa (Auto-Scroll)", "Scrolling Page (Auto-Scroll)"}), "profile_scrolling_page"),
    "video_region": (frozenset({"Vídeo MP4", "Região MP4 (Com Áudio)", "MP4 Region (With Audio)"}), "profile_video_region"),
    "video_region_mute": (frozenset({"Região MP4 (Sem Áudio)", "MP4 Region (No Audio)"}), "profile_video_region_mute"),
    "video_window": (frozenset({"Janela MP4", "MP4 Window"}), "profile_video_window"),
    "video_fullscreen": (frozenset({"Tela Cheia MP4 (3s)", "MP4 Fullscreen (3s)"}), "profile_video_fullscreen"),
}


class CountdownWindow(Gtk.Window):
    """Compact visual countdown (3... 2... 1...) before capture/recording starts; Esc cancels."""

    def __init__(
        self,
        seconds: int,
        label: str,
        on_finished: Callable[[], None],
        on_cancelled: Callable[[], None],
    ) -> None:
        super().__init__(title=tr("window_title_countdown"))
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_default_size(240, 150)

        self._remaining = max(1, int(seconds))
        self._on_finished = on_finished
        self._on_cancelled = on_cancelled
        self._done = False

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("countdown-card")
        card.set_halign(Gtk.Align.CENTER)
        card.set_valign(Gtk.Align.CENTER)

        hdr = Gtk.Label(label=label)
        hdr.add_css_class("heading")
        self._num_lbl = Gtk.Label(label=str(self._remaining))
        self._num_lbl.add_css_class("countdown-num")
        cancel_btn = Gtk.Button(label=tr("btn_cancel_esc"))
        cancel_btn.add_css_class("destructive-action")
        cancel_btn.connect("clicked", lambda _b: self._cancel())

        for w in (hdr, self._num_lbl, cancel_btn):
            card.append(w)
        self.set_child(card)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key)
        self.connect("close-request", self._on_close_request)

        self._timer_id = GLib.timeout_add(1000, self._tick)

    def _on_key_pressed(self, _ctrl, keyval: int, _kc: int, _state) -> bool:
        if keyval == Gdk.KEY_Escape:
            self._cancel()
            return True
        return False

    def _on_close_request(self, _win) -> bool:
        if not self._done:
            self._cancel()
        return False

    def _tick(self) -> bool:
        if self._done:
            return False
        self._remaining -= 1
        if self._remaining <= 0:
            self._done = True
            self._timer_id = 0
            self.set_visible(False)
            self.close()
            # Brief settle so the countdown window is fully unmapped before capture/recording starts
            GLib.timeout_add(160, self._fire_finished)
            return False
        self._num_lbl.set_text(str(self._remaining))
        return True

    def _fire_finished(self) -> bool:
        self._on_finished()
        return False

    def _cancel(self) -> None:
        if self._done:
            return
        self._done = True
        if self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = 0
        self.close()
        self._on_cancelled()


class RecordingHudWindow(Gtk.Window):
    """Floating compact recording control bar (Timer, Mic toggle, Pause/Resume, Stop, Auto-Vertical)."""

    def __init__(
        self,
        on_pause_toggle: Callable[[bool], None],
        on_stop: Callable[[], None],
        *,
        initial_mic_enabled: bool = True,
        mic_available: bool = True,
        on_mic_toggle: Optional[Callable[[bool], None]] = None,
        monitors: Optional[list[MonitorInfo]] = None,
        session_kind: str = "x11",
    ) -> None:
        super().__init__(title=tr("window_title_recording"))
        self.set_resizable(False)
        self.set_default_size(340, 56)
        self._on_pause_toggle = on_pause_toggle
        self._on_stop = on_stop
        self._on_mic_toggle = on_mic_toggle
        self._monitors: list[MonitorInfo] = list(monitors or [])
        self._session_kind = session_kind
        self._stopped = False
        self._paused = False
        self._mic_available = bool(mic_available)
        self._mic_enabled = bool(initial_mic_enabled and mic_available)
        self._syncing_mic = False
        self._orientation = "horizontal"
        self._dock_side: Optional[str] = None
        self._elapsed_sec = 0.0
        self._last_tick = time.monotonic()

        self.connect("close-request", self._on_close_request)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.add_css_class("recording-hud")
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(10)
        box.set_margin_end(10)
        self._box = box

        self._dot = Gtk.Label(label=tr("hud_rec"))
        self._dot.add_css_class("rec-dot")
        self._timer_lbl = Gtk.Label(label="00:00")
        self._timer_lbl.set_width_chars(6)

        self._mic_btn = create_toggle_button(
            "🎙" if self._mic_enabled else "🔇",
            active=self._mic_enabled,
            sensitive=self._mic_available,
            on_toggled=self._handle_mic_toggled,
        )
        self._sync_mic_button_ui()

        self._pause_btn = create_action_button(
            tr("hud_pause"),
            on_clicked=self._toggle_pause,
        )
        self._stop_btn = create_action_button(
            tr("hud_stop"),
            css_classes=("destructive-action",),
            on_clicked=self._handle_stop,
        )
        self._orient_btn = create_action_button(
            "⇅",
            tooltip=tr("hud_toggle_orientation"),
            css_classes=("flat",),
            on_clicked=self._manual_toggle_orientation,
        )
        self._orient_btn.set_visible(self._session_kind == "wayland" or not self._monitors)

        for w in (self._dot, self._timer_lbl, self._mic_btn, self._pause_btn, self._stop_btn, self._orient_btn):
            box.append(w)
        self.set_child(box)
        self._timer_id = GLib.timeout_add(250, self._tick)

    def _sync_mic_button_ui(self) -> None:
        self._mic_btn.remove_css_class("hud-mic-active")
        self._mic_btn.remove_css_class("hud-mic-muted")
        if not self._mic_available:
            self._mic_btn.set_label("🔇")
            self._mic_btn.set_tooltip_text(tr("hud_mic_unavailable"))
            self._mic_btn.add_css_class("hud-mic-muted")
            return
        if self._mic_enabled:
            self._mic_btn.set_label("🎙")
            self._mic_btn.set_tooltip_text(tr("hud_mic_on"))
            self._mic_btn.add_css_class("hud-mic-active")
        else:
            self._mic_btn.set_label("🔇")
            self._mic_btn.set_tooltip_text(tr("hud_mic_off"))
            self._mic_btn.add_css_class("hud-mic-muted")

    def _handle_mic_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._syncing_mic or not self._mic_available or self._stopped:
            return
        self._mic_enabled = bool(btn.get_active())
        self._sync_mic_button_ui()
        if self._on_mic_toggle is not None:
            self._on_mic_toggle(self._mic_enabled)

    def set_mic_enabled(self, enabled: bool) -> None:
        if not self._mic_available or self._stopped:
            return
        self._mic_enabled = bool(enabled)
        self._syncing_mic = True
        try:
            self._mic_btn.set_active(self._mic_enabled)
        finally:
            self._syncing_mic = False
        self._sync_mic_button_ui()
        if self._on_mic_toggle is not None:
            self._on_mic_toggle(self._mic_enabled)

    def _sync_hud_labels(self) -> None:
        if self._orientation == "vertical":
            self._dot.set_text("❚❚" if self._paused else "●")
            self._pause_btn.set_label("▶" if self._paused else "❚❚")
            self._pause_btn.set_tooltip_text(tr("hud_resume") if self._paused else tr("hud_pause"))
            self._stop_btn.set_label("■")
            self._stop_btn.set_tooltip_text(tr("hud_stop"))
            self._orient_btn.set_label("⇄")
        else:
            self._dot.set_text(tr("hud_paused") if self._paused else tr("hud_rec"))
            self._pause_btn.set_label(tr("hud_resume") if self._paused else tr("hud_pause"))
            self._pause_btn.set_tooltip_text(tr("hud_resume") if self._paused else tr("hud_pause"))
            self._stop_btn.set_label(tr("hud_stop"))
            self._stop_btn.set_tooltip_text(tr("hud_stop"))
            self._orient_btn.set_label("⇅")

    def _manual_toggle_orientation(self, _btn) -> None:
        new_orient = "vertical" if self._orientation == "horizontal" else "horizontal"
        self._apply_orientation(new_orient, None)

    def _apply_orientation(
        self,
        orientation: str,
        dock_side: Optional[str],
        *,
        geom: Optional[tuple[int, int, int, int]] = None,
    ) -> None:
        if orientation == self._orientation and dock_side == self._dock_side:
            return
        self._orientation = orientation
        self._dock_side = dock_side
        is_vert = orientation == "vertical"
        self._box.set_orientation(Gtk.Orientation.VERTICAL if is_vert else Gtk.Orientation.HORIZONTAL)
        self._box.set_spacing(6 if is_vert else 10)
        if is_vert:
            self._box.add_css_class("recording-hud-vertical")
        else:
            self._box.remove_css_class("recording-hud-vertical")
        self._sync_hud_labels()
        self.set_default_size(1, 1)
        self.queue_resize()

        if is_vert and dock_side == "right" and geom is not None and self._monitors:
            cx = geom[0] + geom[2] / 2.0
            cy = geom[1] + geom[3] / 2.0
            target_mon = self._monitors[0]
            for m in self._monitors:
                if m.rect.x <= cx <= m.rect.x + m.rect.width and m.rect.y <= cy <= m.rect.y + m.rect.height:
                    target_mon = m
                    break
            mon_right = target_mon.rect.x + target_mon.rect.width

            def _snap_right() -> bool:
                if self._stopped or self._orientation != "vertical":
                    return False
                g_now = get_window_geometry(self)
                if g_now is not None:
                    move_window(self, max(target_mon.rect.x, mon_right - g_now[2]), g_now[1])
                return False

            GLib.timeout_add(35, _snap_right)

    def _tick(self) -> bool:
        now = time.monotonic()
        if not self._paused:
            self._elapsed_sec += now - self._last_tick
        self._last_tick = now
        total = int(self._elapsed_sec)
        self._timer_lbl.set_text(f"{total // 60:02d}:{total % 60:02d}")

        if not self._stopped and self._session_kind == "x11" and self._monitors:
            geom = get_window_geometry(self)
            if geom is not None:
                orient, side = compute_hud_orientation(
                    geom[0],
                    geom[1],
                    geom[2],
                    geom[3],
                    self._monitors,
                    current_orientation=self._orientation,
                )
                if orient != self._orientation or side != self._dock_side:
                    self._apply_orientation(orient, side, geom=geom)
        return True

    def toggle_pause(self) -> None:
        if not self._stopped:
            self._toggle_pause(self._pause_btn)

    def request_stop(self) -> None:
        self._finish_stop(close_window=True)

    def _toggle_pause(self, _btn) -> None:
        if self._stopped:
            return
        self._paused = not self._paused
        self._sync_hud_labels()
        self._on_pause_toggle(self._paused)

    def _fire_stop(self) -> bool:
        self._on_stop()
        return False

    def _finish_stop(self, *, close_window: bool) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._mic_btn.set_sensitive(False)
        self._pause_btn.set_sensitive(False)
        self._stop_btn.set_sensitive(False)
        self._orient_btn.set_sensitive(False)
        if self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = 0
        if close_window:
            self.set_visible(False)
            self.close()
        GLib.idle_add(self._fire_stop)

    def _on_close_request(self, _win) -> bool:
        self._finish_stop(close_window=False)
        return False

    def _handle_stop(self, _btn) -> None:
        self._finish_stop(close_window=True)


class CaptureWindow(Adw.ApplicationWindow):
    """Fixed-size minimalist capture launcher modeled for SnapLin (All-in-One / Image / Video)."""

    WINDOW_WIDTH = 640
    WINDOW_HEIGHT = 448

    def __init__(
        self,
        app: Adw.Application,
        config: AppConfig,
        session_kind: str,
        on_capture: Callable[[CaptureRequest], None],
        on_open_editor: Callable[[], None],
        on_open_settings: Optional[Callable[[], None]] = None,
        monitors: Optional[list[MonitorInfo]] = None,
    ) -> None:
        super().__init__(application=app, title=tr("window_title_capture"))
        self.set_default_size(self.WINDOW_WIDTH, self.WINDOW_HEIGHT)
        self.set_size_request(self.WINDOW_WIDTH, self.WINDOW_HEIGHT)
        self.set_resizable(False)
        self._config = config
        self._session_kind = session_kind
        self._on_capture = on_capture
        self._on_open_editor = on_open_editor
        self._on_open_settings = on_open_settings
        self._monitors: list[MonitorInfo] = list(monitors or [])
        self._mode = (
            CaptureMode(config.last_mode)
            if config.last_mode in ("all_in_one", "image", "video")
            else CaptureMode.ALL_IN_ONE
        )
        self._hk_hint: Optional[Gtk.Label] = None
        self._syncing_ui: bool = False
        self._active_profile_id: str = ""
        self._profile_buttons: dict[str, Gtk.Button] = {}
        self._build_ui()

    def _profile_label(self, prof: CaptureProfile) -> str:
        pair = _DEFAULT_PROFILE_KEYS.get(prof.id)
        if pair and prof.name in pair[0]:
            return tr(pair[1])
        return prof.name

    def _selection_options_for_mode(self, mode: CaptureMode) -> list[tuple[SelectionMode, str]]:
        opts = [
            (SelectionMode.REGION, tr("sel_region")),
            (SelectionMode.WINDOW, tr("sel_window")),
            (SelectionMode.FULLSCREEN, tr("sel_fullscreen")),
        ]
        if mode != CaptureMode.VIDEO:
            opts.append((SelectionMode.SCROLLING, tr("sel_scrolling")))
        return opts

    def _build_ui(self) -> None:
        self.set_title(tr("window_title_capture"))
        self._syncing_ui = True
        try:
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

            # Header bar with SnapLin Brand Mark on the left, colored Open Editor CTA & Settings on the right
            header = Adw.HeaderBar()
            header.set_title_widget(Gtk.Box())
            title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            title_box.set_valign(Gtk.Align.CENTER)
            title_box.set_margin_start(4)
            icon_w = create_brand_icon_widget(22)
            icon_w.set_valign(Gtk.Align.CENTER)
            title_lbl = Gtk.Label(label=tr("app_name"))
            title_lbl.add_css_class("snaplin-brand-title")
            title_lbl.set_valign(Gtk.Align.CENTER)
            badge = Gtk.Label(label=self._session_kind.upper())
            badge.add_css_class("snaplin-session-badge")
            badge.set_valign(Gtk.Align.CENTER)
            title_box.append(icon_w)
            title_box.append(title_lbl)
            title_box.append(badge)
            header.pack_start(title_box)

            if self._on_open_settings is not None:
                settings_btn = Gtk.Button.new_from_icon_name("emblem-system-symbolic")
                settings_btn.set_tooltip_text(tr("settings_tooltip"))
                settings_btn.set_valign(Gtk.Align.CENTER)
                settings_btn.connect("clicked", lambda _b: self._on_open_settings())
                header.pack_end(settings_btn)

            open_ed_btn = Gtk.Button(label=tr("open_editor"))
            open_ed_btn.add_css_class("capture-editor-btn")
            open_ed_btn.set_margin_end(4)
            open_ed_btn.set_valign(Gtk.Align.CENTER)
            open_ed_btn.connect("clicked", lambda _b: self._on_open_editor())
            header.pack_end(open_ed_btn)
            root.append(header)

            # Minimalist 2-column fixed layout (no Gtk.Paned clipping)
            body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            body.set_hexpand(True)
            body.set_vexpand(True)
            body.set_margin_top(14)
            body.set_margin_bottom(14)
            body.set_margin_start(14)
            body.set_margin_end(14)

            # Left column card: Capture modes & per-mode quick profiles
            left_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            left_card.add_css_class("capture-sidebar-card")
            left_card.set_size_request(210, -1)
            left_card.set_hexpand(False)
            left_card.set_vexpand(True)

            self._mode_buttons: dict[CaptureMode, Gtk.ToggleButton] = {}
            mode_defs = [
                (CaptureMode.ALL_IN_ONE, tr("mode_all_in_one"), tr("mode_all_in_one_tooltip")),
                (CaptureMode.IMAGE, tr("mode_image"), tr("mode_image_tooltip")),
                (CaptureMode.VIDEO, tr("mode_video"), tr("mode_video_tooltip")),
            ]
            first_btn: Optional[Gtk.ToggleButton] = None
            for mode, label, tooltip in mode_defs:
                tb = Gtk.ToggleButton()
                tb.add_css_class("capture-mode-btn")
                tb.set_tooltip_text(tooltip)
                tb_lbl = Gtk.Label(label=label, xalign=0)
                tb_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                tb.set_child(tb_lbl)
                tb.set_halign(Gtk.Align.FILL)
                if first_btn is None:
                    first_btn = tb
                else:
                    tb.set_group(first_btn)
                if mode == self._mode:
                    tb.set_active(True)
                tb.connect("toggled", self._on_mode_toggled, mode)
                self._mode_buttons[mode] = tb
                left_card.append(tb)

            sep_left = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            sep_left.set_margin_top(4)
            sep_left.set_margin_bottom(2)
            left_card.append(sep_left)

            pres_lbl = Gtk.Label(label=tr("quick_profiles"), xalign=0)
            pres_lbl.add_css_class("caption")
            pres_lbl.add_css_class("dim-label")
            pres_lbl.set_margin_start(4)
            left_card.append(pres_lbl)

            self._profiles_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            left_card.append(self._profiles_box)

            body.append(left_card)

            # Right column: Minimalist options card + Capture CTA
            right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            right.set_hexpand(True)
            right.set_vexpand(True)

            opts_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            opts_card.add_css_class("capture-options-card")
            opts_card.set_hexpand(True)
            opts_card.set_vexpand(True)

            # Selection dropdown
            sel_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            sel_lbl = Gtk.Label(label=tr("label_selection"), xalign=0, hexpand=True)
            sel_row.append(sel_lbl)
            self._sel_options = self._selection_options_for_mode(self._mode)
            sel_strings = Gtk.StringList.new([lbl for _, lbl in self._sel_options])
            self._sel_drop = Gtk.DropDown(model=sel_strings)
            self._sel_drop.connect("notify::selected", self._on_option_changed)
            sel_row.append(self._sel_drop)
            opts_card.append(sel_row)

            # Monitor selector (shown ONLY when Selection == Fullscreen and >1 monitor exists)
            self._mon_options: list[tuple[Optional[int], str]] = []
            for i, mon in enumerate(self._monitors):
                tag = " ★" if mon.primary else ""
                self._mon_options.append((i, f"{mon.name} ({mon.rect.width}×{mon.rect.height}){tag}"))
            self._mon_options.append((None, tr("all_monitors")))

            self._mon_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            self._mon_row.append(Gtk.Label(label=tr("label_monitor"), xalign=0, hexpand=True))
            self._mon_drop = Gtk.DropDown(model=Gtk.StringList.new([lbl for _, lbl in self._mon_options]))
            self._mon_drop.connect("notify::selected", self._on_option_changed)
            self._mon_row.append(self._mon_drop)
            self._mon_row.set_visible(False)
            opts_card.append(self._mon_row)

            # Delay seconds
            delay_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            delay_row.append(Gtk.Label(label=tr("label_delay"), xalign=0, hexpand=True))
            self._delay_spin = Gtk.SpinButton.new_with_range(0, 15, 1)
            self._delay_spin.connect("value-changed", self._on_option_changed)
            delay_row.append(self._delay_spin)
            opts_card.append(delay_row)

            opts_card.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

            # Switches
            self._cursor_chk = Gtk.CheckButton(label=tr("chk_include_cursor"))
            self._editor_chk = Gtk.CheckButton(label=tr("chk_open_editor"))
            self._clip_chk = Gtk.CheckButton(label=tr("chk_copy_clipboard"))
            self._mic_chk = Gtk.CheckButton(label=tr("chk_record_mic"))

            for chk in (self._cursor_chk, self._editor_chk, self._clip_chk, self._mic_chk):
                chk.connect("toggled", self._on_option_changed)
                opts_card.append(chk)

            right.append(opts_card)

            # Primary SnapLin Capture button
            cap_btn = Gtk.Button(label=tr("btn_capture"))
            cap_btn.add_css_class("capture-primary-btn")
            cap_btn.set_hexpand(True)
            cap_btn.connect("clicked", self._trigger_capture)
            right.append(cap_btn)

            self._hk_hint = Gtk.Label(
                label=tr("hotkey_hint", hotkey=self._primary_hotkey_display()),
                xalign=0.5,
            )
            self._hk_hint.add_css_class("caption")
            self._hk_hint.add_css_class("dim-label")
            self._hk_hint.set_ellipsize(Pango.EllipsizeMode.END)
            right.append(self._hk_hint)

            body.append(right)
            root.append(body)
            self.set_content(root)
        finally:
            self._syncing_ui = False

        self._load_mode_into_ui()

    def _primary_hotkey_display(self) -> str:
        hk = self._config.shortcuts.get("all_in_one") or self._config.global_hotkey
        return hk if hk else tr("shortcut_not_set")

    def refresh_hotkey_hint(self) -> None:
        if self._hk_hint is not None:
            self._hk_hint.set_text(tr("hotkey_hint", hotkey=self._primary_hotkey_display()))

    def refresh_language(self) -> None:
        """Rebuild CaptureWindow UI in-place to apply the new language."""
        self._persist_current_fields(make_active=True)
        self._build_ui()

    def _current_selection_mode(self) -> SelectionMode:
        sel_idx = int(self._sel_drop.get_selected())
        return (
            self._sel_options[sel_idx][0]
            if 0 <= sel_idx < len(self._sel_options)
            else SelectionMode.REGION
        )

    def _current_monitor_name(self) -> str:
        mon_idx_pos = int(self._mon_drop.get_selected())
        if 0 <= mon_idx_pos < len(self._mon_options):
            mon_idx = self._mon_options[mon_idx_pos][0]
            if mon_idx is None:
                return "__all__"
            if 0 <= mon_idx < len(self._monitors):
                return self._monitors[mon_idx].name
        return ""

    def _find_matching_profile_id(self) -> str:
        sel_val = self._current_selection_mode().value
        delay = int(self._delay_spin.get_value())
        cursor = self._cursor_chk.get_active()
        editor = self._editor_chk.get_active()
        clip = self._clip_chk.get_active()
        mic = self._mic_chk.get_active()
        for prof in self._config.profiles_for_mode(self._mode.value):
            if (
                prof.selection == sel_val
                and int(prof.delay_seconds) == delay
                and bool(prof.include_cursor) == cursor
                and bool(prof.preview_in_editor) == editor
                and bool(prof.copy_to_clipboard) == clip
                and (
                    self._mode not in (CaptureMode.VIDEO, CaptureMode.ALL_IN_ONE)
                    or bool(prof.record_mic) == mic
                )
            ):
                return prof.id
        return ""

    def _refresh_profile_active_classes(self) -> None:
        for pid, btn in self._profile_buttons.items():
            if pid == self._active_profile_id:
                btn.add_css_class("capture-profile-btn-active")
            else:
                btn.remove_css_class("capture-profile-btn-active")

    def _rebuild_profiles_list(self) -> None:
        while (child := self._profiles_box.get_first_child()) is not None:
            self._profiles_box.remove(child)
        self._profile_buttons.clear()
        for prof in self._config.profiles_for_mode(self._mode.value)[:5]:
            plabel = self._profile_label(prof)
            pbtn = Gtk.Button()
            pbtn.add_css_class("flat")
            pbtn.add_css_class("capture-profile-btn")
            if prof.id == self._active_profile_id:
                pbtn.add_css_class("capture-profile-btn-active")
            pbtn_lbl = Gtk.Label(label=plabel, xalign=0)
            pbtn_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            pbtn.set_child(pbtn_lbl)
            pbtn.set_tooltip_text(plabel)
            pbtn.connect("clicked", self._apply_profile, prof)
            self._profile_buttons[prof.id] = pbtn
            self._profiles_box.append(pbtn)

    def _load_mode_into_ui(self) -> None:
        prev = self._syncing_ui
        self._syncing_ui = True
        try:
            ms = self._config.get_mode_settings(self._mode.value)
            self._sel_options = self._selection_options_for_mode(self._mode)
            self._sel_drop.set_model(Gtk.StringList.new([lbl for _, lbl in self._sel_options]))
            sel_idx = 0
            for idx, (sm, _) in enumerate(self._sel_options):
                if sm.value == ms.selection:
                    sel_idx = idx
                    break
            self._sel_drop.set_selected(sel_idx)

            primary_idx = 0
            for i, mon in enumerate(self._monitors):
                if mon.primary:
                    primary_idx = i
                    break
            mon_sel_idx = primary_idx if self._monitors else 0
            if ms.monitor_name == "__all__":
                for idx, (mid, _) in enumerate(self._mon_options):
                    if mid is None:
                        mon_sel_idx = idx
                        break
            elif ms.monitor_name:
                for idx, (mid, _) in enumerate(self._mon_options):
                    if mid is not None and 0 <= mid < len(self._monitors) and self._monitors[mid].name == ms.monitor_name:
                        mon_sel_idx = idx
                        break
            self._mon_drop.set_selected(mon_sel_idx)

            self._delay_spin.set_value(ms.delay_seconds)
            self._cursor_chk.set_active(ms.include_cursor)
            self._editor_chk.set_active(ms.preview_in_editor)
            self._clip_chk.set_active(ms.copy_to_clipboard)
            self._mic_chk.set_active(ms.record_mic)

            matched_id = self._find_matching_profile_id()
            mode_prof_ids = {p.id for p in self._config.profiles_for_mode(self._mode.value)}
            if ms.active_profile_id and ms.active_profile_id in mode_prof_ids and ms.active_profile_id == matched_id:
                self._active_profile_id = ms.active_profile_id
            else:
                self._active_profile_id = matched_id

            self._rebuild_profiles_list()
            self._sync_mode_visibility()
        finally:
            self._syncing_ui = prev

    def _persist_current_fields(self, *, make_active: bool = True) -> None:
        sel_mode = self._current_selection_mode()
        settings = ModeCaptureSettings(
            selection=sel_mode.value,
            delay_seconds=int(self._delay_spin.get_value()),
            include_cursor=self._cursor_chk.get_active(),
            preview_in_editor=self._editor_chk.get_active(),
            copy_to_clipboard=self._clip_chk.get_active(),
            record_mic=self._mic_chk.get_active(),
            active_profile_id=self._active_profile_id,
            monitor_name=self._current_monitor_name(),
        )
        self._config.set_mode_settings(self._mode.value, settings, make_active=make_active)

    def save_preferences(self) -> None:
        """Persist current UI selections to AppConfig and flush to disk."""
        self._persist_current_fields(make_active=True)
        self._config.save()

    def _on_option_changed(self, *_args) -> None:
        if self._syncing_ui:
            return
        self._active_profile_id = self._find_matching_profile_id()
        self._refresh_profile_active_classes()
        self._sync_mode_visibility()
        self.save_preferences()

    def _on_mode_toggled(self, btn: Gtk.ToggleButton, mode: CaptureMode) -> None:
        if self._syncing_ui or not btn.get_active() or mode == self._mode:
            return
        self._persist_current_fields(make_active=False)
        self._mode = mode
        self._load_mode_into_ui()
        self.save_preferences()

    def _sync_mode_visibility(self) -> None:
        self._mic_chk.set_visible(self._mode in (CaptureMode.VIDEO, CaptureMode.ALL_IN_ONE))
        sel_mode = self._current_selection_mode()
        self._mon_row.set_visible(len(self._monitors) > 1 and sel_mode == SelectionMode.FULLSCREEN)

    def _apply_profile(self, _btn, profile: CaptureProfile) -> None:
        prev = self._syncing_ui
        self._syncing_ui = True
        try:
            for idx, (sm, _) in enumerate(self._sel_options):
                if sm.value == profile.selection:
                    self._sel_drop.set_selected(idx)
                    break
            self._delay_spin.set_value(profile.delay_seconds)
            self._cursor_chk.set_active(profile.include_cursor)
            self._editor_chk.set_active(profile.preview_in_editor)
            self._clip_chk.set_active(profile.copy_to_clipboard)
            self._mic_chk.set_active(profile.record_mic)
            self._active_profile_id = profile.id
            self._refresh_profile_active_classes()
            self._sync_mode_visibility()
        finally:
            self._syncing_ui = prev
        self.save_preferences()

    def build_request(self) -> CaptureRequest:
        sel_mode = self._current_selection_mode()
        self.save_preferences()

        mon_idx_pos = int(self._mon_drop.get_selected())
        selected_monitor = (
            self._mon_options[mon_idx_pos][0]
            if 0 <= mon_idx_pos < len(self._mon_options)
            else None
        )

        return CaptureRequest(
            mode=self._mode,
            selection=sel_mode,
            delay_seconds=self._config.delay_seconds,
            include_cursor=self._config.include_cursor,
            preview_in_editor=self._config.preview_in_editor,
            copy_to_clipboard=self._config.copy_to_clipboard,
            monitor_index=selected_monitor,
            record_mic=self._config.record_mic,
        )

    def _trigger_capture(self, _btn) -> None:
        self._on_capture(self.build_request())
