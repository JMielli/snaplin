"""SnapLin Settings Window (Adw.PreferencesWindow): autostart, captures folder, shortcuts, language, theme."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from snaplin import __version__
from snaplin.branding import create_brand_icon_widget
from snaplin.capture.hotkeys import gdk_key_to_hotkey_spec
from snaplin.config import CAPTURE_ACTION_IDS, AppConfig
from snaplin.i18n import SUPPORTED_LANGUAGES, tr
from snaplin.system import default_captures_dir, ensure_captures_dir, is_autostart_enabled


def _esc(text: str) -> str:
    """Escape plain text for AdwPreferencesGroup/Row titles & subtitles (parsed as Pango markup)."""
    return GLib.markup_escape_text(text)


class _ShortcutRecorderDialog(Gtk.Window):
    """Modal key-capture dialog for assigning a capture shortcut."""

    def __init__(
        self,
        parent: Gtk.Window,
        action_label: str,
        on_captured: Callable[[str], None],
    ) -> None:
        super().__init__(
            title=tr("shortcut_dialog_title"),
            transient_for=parent,
            modal=True,
            resizable=False,
        )
        self.set_default_size(420, 190)
        self._on_captured = on_captured

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(20)
        box.set_margin_bottom(18)
        box.set_margin_start(22)
        box.set_margin_end(22)

        prompt = Gtk.Label()
        prompt.set_markup(
            tr("shortcut_dialog_prompt", action=GLib.markup_escape_text(action_label))
        )
        prompt.set_justify(Gtk.Justification.CENTER)
        prompt.set_wrap(True)
        box.append(prompt)

        hint = Gtk.Label(label=tr("shortcut_dialog_hint"))
        hint.add_css_class("caption")
        hint.add_css_class("dim-label")
        hint.set_justify(Gtk.Justification.CENTER)
        hint.set_wrap(True)
        box.append(hint)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_row.set_halign(Gtk.Align.CENTER)
        btn_clear = Gtk.Button(label=tr("settings_btn_clear_shortcut"))
        btn_clear.connect("clicked", lambda _b: self._commit(""))
        btn_cancel = Gtk.Button(label=tr("btn_cancel"))
        btn_cancel.connect("clicked", lambda _b: self.close())
        btn_row.append(btn_clear)
        btn_row.append(btn_cancel)
        box.append(btn_row)

        self.set_child(box)

        ctrl = Gtk.EventControllerKey()
        ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(ctrl)

    def _on_key_pressed(self, _ctrl, keyval: int, keycode: int, state) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        if keyval in (Gdk.KEY_BackSpace, Gdk.KEY_Delete) and not (
            state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK)
        ):
            self._commit("")
            return True
        spec = gdk_key_to_hotkey_spec(keyval, keycode, state)
        if spec:
            self._commit(spec)
        return True

    def _commit(self, spec: str) -> None:
        self.close()
        self._on_captured(spec)


class SettingsWindow(Adw.PreferencesWindow):
    """Unified Settings window accessible via the gear button in SnapLin's main/editor headers."""

    def __init__(
        self,
        *,
        parent: Optional[Gtk.Window],
        config: AppConfig,
        session_kind: str,
        on_autostart_changed: Callable[[bool], None],
        on_background_changed: Callable[[bool], None],
        on_captures_dir_changed: Callable[[Path], None],
        on_language_changed: Callable[[str], None],
        on_theme_changed: Callable[[str], None],
        on_shortcuts_changed: Callable[[], None],
    ) -> None:
        super().__init__(
            title=tr("settings_title"),
            transient_for=parent,
            modal=False,
        )
        self.set_default_size(640, 700)
        self.set_search_enabled(False)

        self._config = config
        self._session_kind = session_kind
        self._on_autostart_changed = on_autostart_changed
        self._on_background_changed = on_background_changed
        self._on_captures_dir_changed = on_captures_dir_changed
        self._on_language_changed = on_language_changed
        self._on_theme_changed = on_theme_changed
        self._on_shortcuts_changed = on_shortcuts_changed

        self._page: Optional[Adw.PreferencesPage] = None
        self._building = False
        self._active_chooser = None
        self._shortcut_labels: dict[str, Gtk.Label] = {}
        self._folder_row: Optional[Adw.ActionRow] = None

        self.rebuild_ui()

    def rebuild_ui(self) -> None:
        """Rebuild preferences page in-place so live language switches update immediately."""
        self._building = True
        try:
            self.set_title(tr("settings_title"))
            if self._page is not None:
                self.remove(self._page)
            self._shortcut_labels.clear()

            page = Adw.PreferencesPage()

            # --- Brand Identity Banner ---
            brand_group = Adw.PreferencesGroup()
            brand_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            brand_card.add_css_class("settings-brand-card")
            brand_card.set_margin_top(4)
            brand_card.set_margin_bottom(4)

            logo = create_brand_icon_widget(48)
            logo.set_valign(Gtk.Align.CENTER)
            brand_card.append(logo)

            brand_txt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            brand_txt.set_hexpand(True)
            brand_txt.set_valign(Gtk.Align.CENTER)
            title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            b_title = Gtk.Label(label=tr("app_name"), xalign=0)
            b_title.add_css_class("snaplin-brand-title")
            b_ver = Gtk.Label(label=f"v{__version__}")
            b_ver.add_css_class("snaplin-session-badge")
            title_row.append(b_title)
            title_row.append(b_ver)

            b_sub = Gtk.Label(label=tr("brand_tagline"), xalign=0, wrap=True)
            b_sub.add_css_class("dim-label")
            b_sub.add_css_class("caption")
            brand_txt.append(title_row)
            brand_txt.append(b_sub)
            brand_card.append(brand_txt)

            brand_group.add(brand_card)
            page.add(brand_group)

            # --- Group 1: System / Autostart ---
            sys_group = Adw.PreferencesGroup(title=_esc(tr("settings_group_system")))

            auto_row = Adw.ActionRow(
                title=_esc(tr("settings_autostart")),
                subtitle=_esc(tr("settings_autostart_sub")),
            )
            auto_sw = Gtk.Switch()
            auto_sw.set_valign(Gtk.Align.CENTER)
            auto_sw.set_active(is_autostart_enabled())
            auto_sw.connect("notify::active", self._handle_autostart_switch)
            auto_row.add_suffix(auto_sw)
            auto_row.set_activatable_widget(auto_sw)
            sys_group.add(auto_row)

            bg_row = Adw.ActionRow(
                title=_esc(tr("settings_background")),
                subtitle=_esc(tr("settings_background_sub")),
            )
            bg_sw = Gtk.Switch()
            bg_sw.set_valign(Gtk.Align.CENTER)
            bg_sw.set_active(bool(self._config.run_in_background))
            bg_sw.connect("notify::active", self._handle_background_switch)
            bg_row.add_suffix(bg_sw)
            bg_row.set_activatable_widget(bg_sw)
            sys_group.add(bg_row)

            page.add(sys_group)

            # --- Group 2: Captures Folder ---
            storage_group = Adw.PreferencesGroup(title=_esc(tr("settings_group_storage")))
            resolved_dir = self._config.resolved_captures_dir()

            folder_row = Adw.ActionRow(
                title=_esc(tr("settings_captures_dir")),
                subtitle=_esc(str(resolved_dir)),
            )
            folder_row.set_tooltip_text(str(resolved_dir))
            self._folder_row = folder_row

            folder_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            folder_btns.set_valign(Gtk.Align.CENTER)

            btn_change = Gtk.Button(label=tr("settings_btn_change"))
            btn_change.connect("clicked", lambda _b: self._choose_captures_dir())

            btn_open = Gtk.Button.new_from_icon_name("folder-open-symbolic")
            btn_open.set_tooltip_text(tr("settings_btn_open"))
            btn_open.connect("clicked", lambda _b: self._open_captures_dir())

            btn_reset_dir = Gtk.Button.new_from_icon_name("edit-undo-symbolic")
            btn_reset_dir.set_tooltip_text(tr("settings_btn_reset"))
            btn_reset_dir.connect("clicked", lambda _b: self._reset_captures_dir())

            for b in (btn_change, btn_open, btn_reset_dir):
                folder_btns.append(b)
            folder_row.add_suffix(folder_btns)
            storage_group.add(folder_row)
            page.add(storage_group)

            # --- Group 3: Language & Theme ---
            app_group = Adw.PreferencesGroup(title=_esc(tr("settings_group_appearance")))

            lang_row = Adw.ComboRow(
                title=_esc(tr("settings_language")),
                subtitle=_esc(tr("settings_language_sub")),
            )
            lang_labels = [label for _, label in SUPPORTED_LANGUAGES]
            lang_row.set_model(Gtk.StringList.new(lang_labels))
            lang_codes = [code for code, _ in SUPPORTED_LANGUAGES]
            sel_lang = lang_codes.index(self._config.language) if self._config.language in lang_codes else 0
            lang_row.set_selected(sel_lang)
            lang_row.connect("notify::selected", self._handle_language_selected)
            app_group.add(lang_row)

            theme_row = Adw.ComboRow(
                title=_esc(tr("settings_theme")),
                subtitle=_esc(tr("settings_theme_sub")),
            )
            theme_row.set_model(Gtk.StringList.new([tr("theme_dark"), tr("theme_light")]))
            theme_row.set_selected(1 if self._config.theme == "light" else 0)
            theme_row.connect("notify::selected", self._handle_theme_selected)
            app_group.add(theme_row)

            page.add(app_group)

            # --- Group 4: Capture Shortcuts ---
            sc_desc = tr("settings_shortcuts_desc")
            if self._session_kind == "wayland":
                sc_desc = f"{sc_desc}\n{tr('settings_shortcuts_wayland_note')}"

            sc_group = Adw.PreferencesGroup(
                title=_esc(tr("settings_group_shortcuts")),
                description=_esc(sc_desc),
            )

            btn_reset_sc = Gtk.Button(label=tr("settings_btn_reset_shortcuts"))
            btn_reset_sc.add_css_class("flat")
            btn_reset_sc.connect("clicked", lambda _b: self._reset_all_shortcuts())
            sc_group.set_header_suffix(btn_reset_sc)

            for action_id in CAPTURE_ACTION_IDS:
                row = Adw.ActionRow(
                    title=_esc(tr(f"action_{action_id}")),
                    subtitle=_esc(tr(f"action_{action_id}_desc")),
                )
                suffix = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                suffix.set_valign(Gtk.Align.CENTER)

                spec = self._config.shortcuts.get(action_id, "")
                badge = Gtk.Label(label=spec if spec else tr("shortcut_not_set"))
                badge.add_css_class("shortcut-keycap")
                if not spec:
                    badge.add_css_class("dim-label")
                self._shortcut_labels[action_id] = badge

                btn_set = Gtk.Button(label=tr("settings_btn_set_shortcut"))
                btn_set.connect("clicked", lambda _b, aid=action_id: self._prompt_shortcut(aid))

                btn_clr = Gtk.Button.new_from_icon_name("edit-clear-symbolic")
                btn_clr.add_css_class("flat")
                btn_clr.set_tooltip_text(tr("settings_btn_clear_shortcut"))
                btn_clr.connect("clicked", lambda _b, aid=action_id: self._apply_shortcut(aid, ""))

                suffix.append(badge)
                suffix.append(btn_set)
                suffix.append(btn_clr)
                row.add_suffix(suffix)
                sc_group.add(row)

            page.add(sc_group)

            self._page = page
            self.add(page)
        finally:
            self._building = False

    def _handle_autostart_switch(self, sw: Gtk.Switch, _pspec) -> None:
        if self._building:
            return
        try:
            self._on_autostart_changed(bool(sw.get_active()))
        except Exception as exc:
            self.add_toast(Adw.Toast.new(tr("settings_autostart_error", error=exc)))

    def _handle_background_switch(self, sw: Gtk.Switch, _pspec) -> None:
        if self._building:
            return
        self._on_background_changed(bool(sw.get_active()))

    def _handle_language_selected(self, row: Adw.ComboRow, _pspec) -> None:
        if self._building:
            return
        idx = int(row.get_selected())
        if 0 <= idx < len(SUPPORTED_LANGUAGES):
            code = SUPPORTED_LANGUAGES[idx][0]
            if code != self._config.language:
                self._on_language_changed(code)

    def _handle_theme_selected(self, row: Adw.ComboRow, _pspec) -> None:
        if self._building:
            return
        theme = "light" if int(row.get_selected()) == 1 else "dark"
        if theme != self._config.theme:
            self._on_theme_changed(theme)

    def _choose_captures_dir(self) -> None:
        chooser = Gtk.FileChooserNative.new(
            tr("settings_choose_folder_title"),
            self,
            Gtk.FileChooserAction.SELECT_FOLDER,
            tr("btn_apply"),
            tr("btn_cancel"),
        )
        cur = self._config.resolved_captures_dir()
        try:
            ensure_captures_dir(cur)
            chooser.set_current_folder(Gio.File.new_for_path(str(cur)))
        except Exception:
            pass
        self._active_chooser = chooser  # Keep strong ref until response!

        def on_resp(dlg, resp):
            self._active_chooser = None
            if resp == Gtk.ResponseType.ACCEPT:
                gfile = dlg.get_file()
                if gfile and gfile.get_path():
                    new_path = Path(gfile.get_path())
                    try:
                        resolved = ensure_captures_dir(new_path)
                        self._on_captures_dir_changed(resolved)
                        if self._folder_row is not None:
                            self._folder_row.set_subtitle(_esc(str(resolved)))
                            self._folder_row.set_tooltip_text(str(resolved))
                        self.add_toast(Adw.Toast.new(tr("settings_folder_updated", path=str(resolved))))
                    except Exception as exc:
                        self.add_toast(Adw.Toast.new(tr("settings_folder_error", error=exc)))
            dlg.destroy()

        chooser.connect("response", on_resp)
        chooser.show()

    def _open_captures_dir(self) -> None:
        try:
            target = ensure_captures_dir(self._config.resolved_captures_dir())
            subprocess.Popen(["xdg-open", str(target)])
        except Exception as exc:
            self.add_toast(Adw.Toast.new(tr("settings_folder_error", error=exc)))

    def _reset_captures_dir(self) -> None:
        try:
            target = ensure_captures_dir(default_captures_dir())
            self._on_captures_dir_changed(target)
            if self._folder_row is not None:
                self._folder_row.set_subtitle(_esc(str(target)))
                self._folder_row.set_tooltip_text(str(target))
            self.add_toast(Adw.Toast.new(tr("settings_folder_reset", path=str(target))))
        except Exception as exc:
            self.add_toast(Adw.Toast.new(tr("settings_folder_error", error=exc)))

    def _prompt_shortcut(self, action_id: str) -> None:
        dlg = _ShortcutRecorderDialog(
            parent=self,
            action_label=tr(f"action_{action_id}"),
            on_captured=lambda spec: self._apply_shortcut(action_id, spec),
        )
        dlg.present()

    def _apply_shortcut(self, action_id: str, spec: str) -> None:
        displaced = self._config.set_shortcut(action_id, spec)
        self._config.save()
        self._refresh_shortcut_badges()
        self._on_shortcuts_changed()
        if displaced:
            self.add_toast(
                Adw.Toast.new(
                    tr(
                        "shortcut_conflict_notice",
                        spec=self._config.shortcuts.get(action_id, spec),
                        previous=tr(f"action_{displaced}"),
                        current=tr(f"action_{action_id}"),
                    )
                )
            )

    def _reset_all_shortcuts(self) -> None:
        self._config.reset_shortcuts()
        self._config.save()
        self._refresh_shortcut_badges()
        self._on_shortcuts_changed()

    def _refresh_shortcut_badges(self) -> None:
        for aid, lbl in self._shortcut_labels.items():
            spec = self._config.shortcuts.get(aid, "")
            if spec:
                lbl.set_text(spec)
                lbl.remove_css_class("dim-label")
            else:
                lbl.set_text(tr("shortcut_not_set"))
                lbl.add_css_class("dim-label")
