"""SnapLin Editor Window: resizable Gtk.Paned layouts, embedded Video Editor, and quick delete."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from snaplin.config import AppConfig
from snaplin.editor.canvas_widget import EditorCanvas
from snaplin.editor.stamps import get_builtin_stamps
from snaplin.export.still import copy_file_to_clipboard, copy_png_to_clipboard, encode_still, save_still
from snaplin.i18n import tr
from snaplin.library.store import CaptureRecord, LibraryStore
from snaplin.models.commands import EditTextCommand, RestyleAnnotationCommand, SetEffectsCommand
from snaplin.models.frame import CaptureFrame
from snaplin.models.scene import Annotation, ImageEffects, Scene
from snaplin.system import ensure_captures_dir
from snaplin.ui.exports_view import ExportJobStore, ExportsView, SnapLinSpinner
from snaplin.ui.library_view import LibraryView
from snaplin.ui.video_editor_widget import VideoEditorWidget
from snaplin.video.recorder import extract_video_frame


def _quick_colors() -> list[tuple[str, str, str]]:
    return [
        (tr("color_red"), "#E01B24FF", "swatch-red"),
        (tr("color_blue"), "#1C71D8FF", "swatch-blue"),
        (tr("color_green"), "#2EC27EFF", "swatch-green"),
        (tr("color_yellow"), "#F5C211FF", "swatch-yellow"),
        (tr("color_orange"), "#FF7800FF", "swatch-orange"),
        (tr("color_purple"), "#9141ACFF", "swatch-purple"),
        (tr("color_white"), "#FFFFFFFF", "swatch-white"),
        (tr("color_black"), "#1A1A1AFF", "swatch-black"),
    ]


def _editor_tools() -> list[tuple[str, str]]:
    return [
        ("select", tr("tool_select")),
        ("arrow", tr("tool_arrow")),
        ("callout", tr("tool_callout")),
        ("text", tr("tool_text")),
        ("shape", tr("tool_shape")),
        ("line", tr("tool_line")),
        ("highlight", tr("tool_highlight")),
        ("blur", tr("tool_blur")),
        ("pen", tr("tool_pen")),
        ("step", tr("tool_step")),
        ("stamp", tr("tool_stamp")),
        ("magnify", tr("tool_magnify")),
        ("crop", tr("tool_crop")),
    ]


class EditorWindow(Adw.ApplicationWindow):
    """Main Editor & Library window with resizable splitters, embedded video editor, and tray deletion."""

    def __init__(
        self,
        app: Adw.Application,
        config: AppConfig,
        store: LibraryStore,
        on_new_capture: Callable[[], None],
        on_toggle_theme: Callable[[], None],
        on_open_settings: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(application=app, title=tr("window_title_editor"))
        self.set_default_size(1280, 820)
        self.set_resizable(True)

        self._config = config
        self._store = store
        self._on_new_capture = on_new_capture
        self._on_toggle_theme = on_toggle_theme
        self._on_open_settings = on_open_settings

        self._current_record: Optional[CaptureRecord] = None
        self._dirty = False
        self._tool_buttons: dict[str, Gtk.ToggleButton] = {}
        self._sidebar_user_visible: bool = bool(config.editor_sidebar_visible)
        self._layout_initialized = False
        self._tray_refresh_scheduled = False
        self._active_chooser = None
        self._export_store = ExportJobStore()
        self._tab_buttons: dict[str, Gtk.ToggleButton] = {}
        self._syncing_tabs = False

        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        self.connect("notify::default-width", lambda *_: None)
        self.connect("hide", lambda *_: self._on_window_hide())

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_ctrl.connect("key-pressed", self._on_window_key_pressed)
        self.add_controller(key_ctrl)

        self._build_ui()

    def _build_ui(self) -> None:
        self.set_title(tr("window_title_editor"))
        self._tool_buttons.clear()
        self._layout_initialized = False

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # --- Top HeaderBar ---
        header = Adw.HeaderBar()

        btn_new = Gtk.Button(label=tr("btn_new_capture"))
        btn_new.add_css_class("destructive-action")
        btn_new.connect("clicked", lambda _b: self._on_new_capture())
        header.pack_start(btn_new)

        self._view_stack = Gtk.Stack()
        self._view_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._view_stack.connect("notify::visible-child-name", self._on_view_stack_changed)

        self._tab_buttons.clear()
        switcher_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        switcher_box.add_css_class("linked")

        btn_tab_ed = Gtk.ToggleButton(label=tr("tab_editor"))
        btn_tab_ed.set_active(True)
        btn_tab_ed.connect("toggled", self._on_tab_toggled, "editor")

        btn_tab_lib = Gtk.ToggleButton(label=tr("tab_library"))
        btn_tab_lib.set_group(btn_tab_ed)
        btn_tab_lib.connect("toggled", self._on_tab_toggled, "library")

        btn_tab_exp = Gtk.ToggleButton()
        btn_tab_exp.set_group(btn_tab_ed)
        exp_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        exp_box.set_halign(Gtk.Align.CENTER)
        self._tab_export_spinner = SnapLinSpinner(size=15)
        self._tab_export_spinner.set_visible(False)
        exp_lbl = Gtk.Label(label=tr("tab_exports"))
        exp_box.append(self._tab_export_spinner)
        exp_box.append(exp_lbl)
        btn_tab_exp.set_child(exp_box)
        btn_tab_exp.connect("toggled", self._on_tab_toggled, "exports")

        for tid, tbtn in (("editor", btn_tab_ed), ("library", btn_tab_lib), ("exports", btn_tab_exp)):
            self._tab_buttons[tid] = tbtn
            switcher_box.append(tbtn)
        self._btn_tab_exports = btn_tab_exp

        header.set_title_widget(switcher_box)

        self._btn_undo = Gtk.Button(label="↶")
        self._btn_undo.set_tooltip_text(tr("tooltip_undo"))
        self._btn_undo.connect("clicked", lambda _b: self._undo())

        self._btn_redo = Gtk.Button(label="↷")
        self._btn_redo.set_tooltip_text(tr("tooltip_redo"))
        self._btn_redo.connect("clicked", lambda _b: self._redo())

        self._btn_delete_cur = Gtk.Button(label=tr("btn_delete_cur"))
        self._btn_delete_cur.add_css_class("destructive-action")
        self._btn_delete_cur.set_tooltip_text(tr("tooltip_delete_cur"))
        self._btn_delete_cur.set_sensitive(False)
        self._btn_delete_cur.connect("clicked", lambda _b: self._delete_current_record())

        self._btn_copy = Gtk.Button(label=tr("btn_copy"))
        self._btn_copy.add_css_class("suggested-action")
        self._btn_copy.set_tooltip_text(tr("tooltip_copy"))
        self._btn_copy.connect("clicked", lambda _b: self._copy_to_clipboard())

        self._btn_export = Gtk.Button(label=tr("btn_export"))
        self._btn_export.connect("clicked", lambda _b: self._open_export_dialog())

        self._btn_sidebar = Gtk.ToggleButton(label=tr("btn_sidebar"))
        self._btn_sidebar.set_tooltip_text(tr("tooltip_sidebar"))
        self._btn_sidebar.set_active(self._sidebar_user_visible)
        self._btn_sidebar.connect("toggled", self._on_sidebar_toggle)

        btn_theme = Gtk.Button(label="◐")
        btn_theme.set_tooltip_text(tr("tooltip_theme"))
        btn_theme.connect("clicked", lambda _b: self._on_toggle_theme())

        end_widgets: list[Gtk.Widget] = []
        if self._on_open_settings is not None:
            btn_settings = Gtk.Button.new_from_icon_name("emblem-system-symbolic")
            btn_settings.set_tooltip_text(tr("settings_tooltip"))
            btn_settings.connect("clicked", lambda _b: self._on_open_settings())
            end_widgets.append(btn_settings)

        end_widgets.extend([
            btn_theme,
            self._btn_sidebar,
            self._btn_export,
            self._btn_copy,
            self._btn_delete_cur,
            self._btn_redo,
            self._btn_undo,
        ])
        for w in end_widgets:
            header.pack_end(w)

        root.append(header)

        # --- View 1: Image/Video Editor wrapped in Vertical Gtk.Paned (Workspace / Recent Tray) ---
        self._vpaned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        self._vpaned.set_wide_handle(True)
        self._vpaned.set_resize_start_child(True)
        self._vpaned.set_shrink_start_child(True)
        self._vpaned.set_resize_end_child(False)
        self._vpaned.set_shrink_end_child(True)
        self._vpaned.set_hexpand(True)
        self._vpaned.set_vexpand(True)

        workspace = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Image Tool Ribbon (hidden automatically when viewing a Video)
        self._tool_ribbon = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        tool_scroll = Gtk.ScrolledWindow()
        tool_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        tool_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        tool_bar.set_margin_top(6)
        tool_bar.set_margin_bottom(6)
        tool_bar.set_margin_start(8)
        tool_bar.set_margin_end(8)

        first_tb: Optional[Gtk.ToggleButton] = None
        for tid, tlabel in _editor_tools():
            tb = Gtk.ToggleButton(label=tlabel)
            tb.add_css_class("tool-btn")
            if first_tb is None:
                first_tb = tb
            else:
                tb.set_group(first_tb)
            if tid == "arrow":
                tb.set_active(True)
            tb.connect("toggled", self._on_tool_toggled, tid)
            self._tool_buttons[tid] = tb
            tool_bar.append(tb)

        tool_scroll.set_child(tool_bar)
        self._tool_ribbon.append(tool_scroll)
        self._tool_ribbon.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        workspace.append(self._tool_ribbon)

        # Horizontal Gtk.Paned: MediaStack (Image/Video/Empty) <-> Right Sidebar (Properties/Effects)
        self._hpaned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self._hpaned.set_wide_handle(True)
        self._hpaned.set_resize_start_child(True)
        self._hpaned.set_shrink_start_child(True)
        self._hpaned.set_resize_end_child(False)
        self._hpaned.set_shrink_end_child(True)
        self._hpaned.set_hexpand(True)
        self._hpaned.set_vexpand(True)

        self._media_stack = Gtk.Stack()
        self._media_stack.set_hexpand(True)
        self._media_stack.set_vexpand(True)

        # Empty state
        empty_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        empty_box.set_halign(Gtk.Align.CENTER)
        empty_box.set_valign(Gtk.Align.CENTER)
        elbl = Gtk.Label(label=tr("empty_title"))
        elbl.add_css_class("title-3")
        esub = Gtk.Label(label=tr("empty_subtitle"))
        esub.add_css_class("dim-label")
        empty_box.append(elbl)
        empty_box.append(esub)
        self._media_stack.add_named(empty_box, "empty")

        # Image canvas
        self._canvas = EditorCanvas(
            on_scene_changed=self._on_scene_changed,
            on_selection_changed=self._on_selection_changed,
            on_request_text=self._open_text_dialog,
            on_context_menu=self._show_canvas_context_menu,
        )
        self._canvas_scroll = Gtk.ScrolledWindow()
        self._canvas_scroll.set_hexpand(True)
        self._canvas_scroll.set_vexpand(True)
        self._canvas_scroll.set_child(self._canvas)
        self._media_stack.add_named(self._canvas_scroll, "image")

        # Embedded GStreamer Video Player & Timeline Editor
        self._video_editor = VideoEditorWidget(
            on_toast=self.show_toast,
            on_frame_grabbed=self._on_video_frame_grabbed,
            on_new_video_created=self._on_video_edited_created,
            on_duplicate_video=self._duplicate_current_record,
            on_copy_video=self._copy_to_clipboard,
            get_default_export_dir=self._config.resolved_captures_dir,
            on_export_started=self._on_export_started,
            on_export_finished=self._on_export_finished,
            on_export_failed=self._on_export_failed,
        )
        self._media_stack.add_named(self._video_editor, "video")
        self._media_stack.set_visible_child_name("empty")

        self._sidebar = self._build_sidebar()
        self._sidebar.set_visible(self._sidebar_user_visible)

        self._hpaned.set_start_child(self._media_stack)
        self._hpaned.set_end_child(self._sidebar)
        workspace.append(self._hpaned)

        # Status & Zoom bar
        status_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        status_bar.set_margin_top(4)
        status_bar.set_margin_bottom(4)
        status_bar.set_margin_start(10)
        status_bar.set_margin_end(10)
        self._status_lbl = Gtk.Label(
            label=tr("status_ready"),
            xalign=0,
            hexpand=True,
        )
        self._status_lbl.add_css_class("caption")
        status_bar.append(self._status_lbl)

        self._zoom_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        for lbl, fn in (
            ("−", lambda: self._set_zoom(self._canvas.zoom / 1.25)),
            ("100%", lambda: self._set_zoom(1.0)),
            (tr("zoom_fit"), self._fit_canvas),
            ("+", lambda: self._set_zoom(self._canvas.zoom * 1.25)),
        ):
            zb = Gtk.Button(label=lbl)
            zb.add_css_class("flat")
            zb.connect("clicked", lambda _b, f=fn: f())
            self._zoom_box.append(zb)
        self._zoom_lbl = Gtk.Label(label="100%")
        self._zoom_lbl.set_width_chars(5)
        self._zoom_box.append(self._zoom_lbl)
        status_bar.append(self._zoom_box)
        workspace.append(status_bar)

        # Recent Captures Tray (resizable bottom pane!)
        tray_scroll = Gtk.ScrolledWindow()
        tray_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        tray_scroll.set_min_content_height(72)
        tray_scroll.add_css_class("recent-tray")
        self._tray_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._tray_box.set_valign(Gtk.Align.FILL)
        tray_scroll.set_child(self._tray_box)

        self._vpaned.set_start_child(workspace)
        self._vpaned.set_end_child(tray_scroll)

        self._view_stack.add_titled(self._vpaned, "editor", tr("tab_editor"))

        # --- View 2: Library ---
        self._library_view = LibraryView(
            store=self._store,
            on_open_record=self.open_record,
            on_library_changed=self._on_library_external_change,
            config=self._config,
        )
        self._view_stack.add_titled(self._library_view, "library", tr("tab_library"))

        # --- View 3: Exports & Compression ---
        self._exports_view = ExportsView(store=self._export_store, on_toast=self.show_toast)
        self._view_stack.add_titled(self._exports_view, "exports", tr("tab_exports"))

        root.append(self._view_stack)
        self._toast_overlay.set_child(root)

        self._hpaned.connect("notify::position", self._on_hpaned_moved)
        self._vpaned.connect("notify::position", self._on_vpaned_moved)

        self.refresh_recent_tray()
        self._library_view.refresh()
        self._sync_export_tab_indicator()
        GLib.idle_add(self._apply_initial_paned_positions)

    def _on_tab_toggled(self, btn: Gtk.ToggleButton, tab_name: str) -> None:
        if self._syncing_tabs or not btn.get_active():
            return
        self._syncing_tabs = True
        try:
            self._view_stack.set_visible_child_name(tab_name)
        finally:
            self._syncing_tabs = False

    def _on_view_stack_changed(self, stack: Gtk.Stack, _pspec) -> None:
        if self._syncing_tabs:
            return
        name = stack.get_visible_child_name()
        btn = self._tab_buttons.get(name or "")
        if btn is not None and not btn.get_active():
            self._syncing_tabs = True
            try:
                btn.set_active(True)
            finally:
                self._syncing_tabs = False

    def _on_export_started(
        self,
        title: str,
        output_path: Path,
        kind: str,
        preset_label: str,
        orig_bytes: int,
    ) -> int:
        job = self._export_store.start_job(title, output_path, kind, preset_label, orig_bytes=orig_bytes)
        self._sync_export_tab_indicator()
        return job.job_id

    def _on_export_finished(self, job_id: int, output_path: Path, final_bytes: int) -> None:
        self._export_store.complete_job(job_id, output_path=output_path, final_bytes=final_bytes)
        self._sync_export_tab_indicator()

    def _on_export_failed(self, job_id: int, error_message: str) -> None:
        self._export_store.fail_job(job_id, error_message)
        self._sync_export_tab_indicator()

    def _sync_export_tab_indicator(self) -> None:
        active = self._export_store.active_count()
        if hasattr(self, "_tab_export_spinner"):
            if active > 0:
                self._tab_export_spinner.set_visible(True)
                self._tab_export_spinner.set_spinning(True)
                self._btn_tab_exports.add_css_class("export-tab-running")
                self._btn_tab_exports.set_tooltip_text(tr("exports_active_badge", count=active))
            else:
                self._tab_export_spinner.set_spinning(False)
                self._tab_export_spinner.set_visible(False)
                self._btn_tab_exports.remove_css_class("export-tab-running")
                self._btn_tab_exports.set_tooltip_text(tr("exports_title"))
        if hasattr(self, "_exports_view"):
            self._exports_view.refresh()

    def refresh_language(self) -> None:
        """Rebuild EditorWindow UI in-place to apply a new language without closing the window."""
        cur_rec = self._current_record
        active_tab = self._view_stack.get_visible_child_name() if hasattr(self, "_view_stack") else "editor"
        if hasattr(self, "_video_editor"):
            self._video_editor.unload()
        self._current_record = None
        self._build_ui()
        if cur_rec is not None:
            try:
                self.open_record(self._store.get(cur_rec.id), force=True)
            except KeyError:
                pass
        if active_tab in ("library", "exports"):
            self._view_stack.set_visible_child_name(active_tab)

    def _apply_initial_paned_positions(self) -> bool:
        w = self.get_width() or self.get_default_size()[0] or 1280
        h = self.get_height() or self.get_default_size()[1] or 820
        sb_w = max(180, min(w - 300, int(self._config.editor_sidebar_width)))
        tr_h = max(84, min(h - 240, int(self._config.editor_tray_height)))
        self._hpaned.set_position(w - sb_w)
        self._vpaned.set_position(h - tr_h - 48)
        self._layout_initialized = True
        return False

    def _on_hpaned_moved(self, paned: Gtk.Paned, _pspec) -> None:
        if not self._layout_initialized or not self._sidebar.get_visible():
            return
        total = paned.get_width()
        pos = paned.get_position()
        if total > 300 and 160 <= (total - pos) <= total - 240:
            self._config.editor_sidebar_width = int(total - pos)

    def _on_vpaned_moved(self, paned: Gtk.Paned, _pspec) -> None:
        if not self._layout_initialized:
            return
        total = paned.get_height()
        pos = paned.get_position()
        if total > 240 and 72 <= (total - pos) <= total - 180:
            self._config.editor_tray_height = int(total - pos)

    def _is_text_input_focused(self) -> bool:
        focus = self.get_focus()
        if focus is None:
            return False
        return isinstance(focus, (Gtk.Editable, Gtk.Text, Gtk.Entry, Gtk.TextView, Gtk.SpinButton))

    def _on_window_key_pressed(self, _ctrl, keyval: int, _keycode: int, state) -> bool:
        if self._view_stack.get_visible_child_name() != "editor":
            return False
        if self._is_text_input_focused():
            return False
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        alt = bool(state & Gdk.ModifierType.ALT_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        if ctrl and not alt and not shift and keyval in (Gdk.KEY_c, Gdk.KEY_C):
            if self._current_record is not None:
                self._copy_to_clipboard()
                return True
        if ctrl and not alt and not shift and self._current_record is not None and self._current_record.media_type == "image":
            if keyval in (Gdk.KEY_z, Gdk.KEY_Z):
                self._undo()
                return True
            if keyval in (Gdk.KEY_y, Gdk.KEY_Y):
                self._redo()
                return True
        return False

    def _on_window_hide(self) -> None:
        self._video_editor.unload()
        self._config.save()

    def _on_sidebar_toggle(self, btn: Gtk.ToggleButton) -> None:
        self._sidebar_user_visible = btn.get_active()
        self._config.editor_sidebar_visible = self._sidebar_user_visible
        self._config.save()
        is_video = self._current_record is not None and self._current_record.media_type == "video"
        self._sidebar.set_visible(self._sidebar_user_visible and not is_video)

    def _build_sidebar(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_width(180)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(10)
        box.set_margin_bottom(12)
        box.set_margin_start(10)
        box.set_margin_end(10)

        lbl_qs = Gtk.Label(label=tr("sidebar_styles"), xalign=0)
        lbl_qs.add_css_class("heading")
        box.append(lbl_qs)

        grid = Gtk.FlowBox()
        grid.set_max_children_per_line(4)
        grid.set_min_children_per_line(4)
        grid.set_column_spacing(8)
        grid.set_row_spacing(8)
        grid.set_selection_mode(Gtk.SelectionMode.NONE)
        for cname, hexcol, css_cls in _quick_colors():
            b = Gtk.Button()
            b.add_css_class("swatch-btn")
            b.add_css_class(css_cls)
            b.set_tooltip_text(f"{cname} ({hexcol})")
            b.connect("clicked", self._set_active_color, hexcol)
            grid.append(b)
        box.append(grid)

        w_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        w_row.append(Gtk.Label(label=tr("sidebar_width"), xalign=0, hexpand=True))
        self._width_spin = Gtk.SpinButton.new_with_range(1, 24, 1)
        self._width_spin.set_value(4)
        self._width_spin.connect("value-changed", self._on_style_prop_changed)
        w_row.append(self._width_spin)
        box.append(w_row)

        f_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        f_row.append(Gtk.Label(label=tr("sidebar_font"), xalign=0, hexpand=True))
        self._font_spin = Gtk.SpinButton.new_with_range(10, 72, 2)
        self._font_spin.set_value(18)
        self._font_spin.connect("value-changed", self._on_style_prop_changed)
        f_row.append(self._font_spin)
        box.append(f_row)

        v_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        v_row.append(Gtk.Label(label=tr("sidebar_variant"), xalign=0, hexpand=True))
        self._variant_options = [
            "barbed", "equilateral", "line",
            "rectangle", "rounded", "ellipse",
            "pixelate", "smooth", "solid",
            "circle", "square",
        ]
        self._variant_drop = Gtk.DropDown(model=Gtk.StringList.new(self._variant_options))
        self._variant_drop.connect("notify::selected", self._on_style_prop_changed)
        v_row.append(self._variant_drop)
        box.append(v_row)

        st_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        st_row.append(Gtk.Label(label=tr("sidebar_stamp"), xalign=0, hexpand=True))
        self._stamps_list = get_builtin_stamps()
        self._stamp_drop = Gtk.DropDown(model=Gtk.StringList.new([lbl for _, lbl in self._stamps_list]))
        self._stamp_drop.connect("notify::selected", self._on_style_prop_changed)
        st_row.append(self._stamp_drop)
        box.append(st_row)

        self._del_obj_btn = Gtk.Button(label=tr("btn_delete_obj"))
        self._del_obj_btn.add_css_class("destructive-action")
        self._del_obj_btn.set_sensitive(False)
        self._del_obj_btn.connect("clicked", lambda _b: self._canvas.delete_selected())
        box.append(self._del_obj_btn)

        self._edit_txt_btn = Gtk.Button(label=tr("btn_edit_text"))
        self._edit_txt_btn.set_sensitive(False)
        self._edit_txt_btn.connect("clicked", self._edit_selected_text)
        box.append(self._edit_txt_btn)

        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        lbl_fx = Gtk.Label(label=tr("sidebar_effects"), xalign=0)
        lbl_fx.add_css_class("heading")
        box.append(lbl_fx)

        b_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        b_row.append(Gtk.Label(label=tr("sidebar_border"), xalign=0, hexpand=True))
        self._border_spin = Gtk.SpinButton.new_with_range(0, 32, 1)
        b_row.append(self._border_spin)
        box.append(b_row)

        self._shadow_chk = Gtk.CheckButton(label=tr("chk_shadow"))
        self._trim_chk = Gtk.CheckButton(label=tr("chk_autotrim"))
        box.append(self._shadow_chk)
        box.append(self._trim_chk)

        e_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        e_row.append(Gtk.Label(label=tr("sidebar_edge"), xalign=0, hexpand=True))
        self._edge_opts = ["none", "torn", "wave", "saw", "fade"]
        self._edge_drop = Gtk.DropDown(model=Gtk.StringList.new(self._edge_opts))
        e_row.append(self._edge_drop)
        box.append(e_row)

        flt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        flt_row.append(Gtk.Label(label=tr("sidebar_filter"), xalign=0, hexpand=True))
        self._flt_opts = ["none", "grayscale", "invert", "soften", "sharpen"]
        self._flt_drop = Gtk.DropDown(model=Gtk.StringList.new(self._flt_opts))
        flt_row.append(self._flt_drop)
        box.append(flt_row)

        fx_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_apply_fx = Gtk.Button(label=tr("btn_apply_effects"))
        btn_apply_fx.add_css_class("suggested-action")
        btn_apply_fx.connect("clicked", lambda _b: self._apply_effects_panel())
        btn_rot = Gtk.Button(label=tr("btn_rotate_90"))
        btn_rot.connect("clicked", lambda _b: self._rotate_90())
        fx_btns.append(btn_apply_fx)
        fx_btns.append(btn_rot)
        box.append(fx_btns)

        scroll.set_child(box)
        return scroll

    def show_toast(self, msg: str) -> None:
        self._toast_overlay.add_toast(Adw.Toast.new(msg))

    def _on_tool_toggled(self, btn: Gtk.ToggleButton, tool_id: str) -> None:
        if btn.get_active():
            self._canvas.style.tool = tool_id
            defaults = {
                "arrow": "barbed",
                "shape": "rectangle",
                "blur": "pixelate",
                "step": "circle",
            }
            if tool_id in defaults and defaults[tool_id] in self._variant_options:
                self._variant_drop.set_selected(self._variant_options.index(defaults[tool_id]))

    def _set_active_color(self, _btn, hexcol: str) -> None:
        self._canvas.style.stroke_color = hexcol
        self._canvas.style.fill_color = hexcol
        if self._canvas.selected_id is not None:
            ann = self._canvas.scene.get(self._canvas.selected_id)
            old = ann.clone()
            new = ann.clone()
            new.stroke.color = hexcol
            if new.kind in ("callout", "step"):
                new.fill = hexcol
            elif new.kind == "text":
                new.text_color = hexcol
            self._canvas.undo_stack.push(RestyleAnnotationCommand(ann.id, old, new), self._canvas.scene)
            self._on_scene_changed()
            self._canvas.queue_draw()

    def _on_style_prop_changed(self, *_args) -> None:
        self._canvas.style.stroke_width = float(self._width_spin.get_value())
        self._canvas.style.font_size = float(self._font_spin.get_value())
        v_idx = int(self._variant_drop.get_selected())
        if 0 <= v_idx < len(self._variant_options):
            self._canvas.style.variant = self._variant_options[v_idx]
        s_idx = int(self._stamp_drop.get_selected())
        if 0 <= s_idx < len(self._stamps_list):
            self._canvas.style.stamp_id = self._stamps_list[s_idx][0]

    def _apply_effects_panel(self) -> None:
        if self._canvas.frame is None:
            return
        old = self._canvas.scene.effects
        new = ImageEffects(
            border_width=int(self._border_spin.get_value()),
            border_color=old.border_color,
            shadow_enabled=self._shadow_chk.get_active(),
            edge_style=self._edge_opts[int(self._edge_drop.get_selected())],
            filter_style=self._flt_opts[int(self._flt_drop.get_selected())],
            rotate_deg=old.rotate_deg,
            auto_trim=self._trim_chk.get_active(),
        )
        self._canvas.undo_stack.push(SetEffectsCommand(old, new), self._canvas.scene)
        self._on_scene_changed()
        self._canvas.queue_draw()

    def _rotate_90(self) -> None:
        if self._canvas.frame is None:
            return
        old = self._canvas.scene.effects
        new = ImageEffects.from_dict(old.to_dict())
        new.rotate_deg = (old.rotate_deg + 90) % 360
        self._canvas.undo_stack.push(SetEffectsCommand(old, new), self._canvas.scene)
        self._on_scene_changed()
        self._canvas.queue_draw()

    def _sync_effects_controls(self, eff: ImageEffects) -> None:
        self._border_spin.set_value(eff.border_width)
        self._shadow_chk.set_active(eff.shadow_enabled)
        self._trim_chk.set_active(eff.auto_trim)
        if eff.edge_style in self._edge_opts:
            self._edge_drop.set_selected(self._edge_opts.index(eff.edge_style))
        if eff.filter_style in self._flt_opts:
            self._flt_drop.set_selected(self._flt_opts.index(eff.filter_style))

    def _on_selection_changed(self, ann_id: Optional[int]) -> None:
        self._del_obj_btn.set_sensitive(ann_id is not None)
        can_edit_txt = False
        if ann_id is not None:
            try:
                can_edit_txt = self._canvas.scene.get(ann_id).kind in ("text", "callout", "step")
            except KeyError:
                pass
        self._edit_txt_btn.set_sensitive(can_edit_txt)

    def _edit_selected_text(self, _btn) -> None:
        if self._canvas.selected_id is not None:
            try:
                self._open_text_dialog(self._canvas.scene.get(self._canvas.selected_id))
            except KeyError:
                pass

    def _open_text_dialog(self, ann: Annotation) -> None:
        dlg = Gtk.Dialog(title=tr("dlg_edit_text"), transient_for=self, modal=True)
        dlg.add_button(tr("btn_cancel"), Gtk.ResponseType.CANCEL)
        dlg.add_button(tr("btn_apply"), Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        entry = Gtk.Entry(text=ann.text)
        entry.set_activates_default(True)
        dlg.set_default_response(Gtk.ResponseType.OK)
        box.append(entry)

        def on_resp(d, resp):
            if resp == Gtk.ResponseType.OK:
                new_t = entry.get_text()
                if new_t != ann.text:
                    self._canvas.undo_stack.push(EditTextCommand(ann.id, ann.text, new_t), self._canvas.scene)
                    self._on_scene_changed()
                    self._canvas.queue_draw()
            d.destroy()

        dlg.connect("response", on_resp)
        dlg.present()

    def _on_scene_changed(self) -> None:
        self._dirty = True
        self._persist_current()

    def _persist_current(self) -> None:
        if self._current_record is None or self._current_record.media_type != "image" or self._canvas.frame is None:
            return
        try:
            self._store.update_scene(self._current_record.id, self._canvas.frame, self._canvas.scene)
            self._dirty = False
            self.schedule_refresh_tray()
        except Exception as exc:
            self.show_toast(tr("toast_save_project_error", error=exc))

    def _set_editor_mode_ui(self, mode: str) -> None:
        """Show/hide image-specific chrome cleanly depending on active media ('empty' | 'image' | 'video')."""
        is_image = mode == "image"
        has_rec = mode in ("image", "video")
        self._tool_ribbon.set_visible(is_image)
        self._sidebar.set_visible(is_image and self._sidebar_user_visible)
        self._btn_sidebar.set_sensitive(is_image)
        self._zoom_box.set_visible(is_image)
        self._btn_undo.set_sensitive(is_image)
        self._btn_redo.set_sensitive(is_image)
        self._btn_copy.set_sensitive(has_rec)
        self._btn_export.set_sensitive(is_image)
        self._btn_delete_cur.set_sensitive(has_rec)
        self._media_stack.set_visible_child_name(mode)

    def open_record(self, rec: CaptureRecord, *, force: bool = False) -> None:
        self._view_stack.set_visible_child_name("editor")
        if not force and self._current_record is not None and self._current_record.id == rec.id:
            return
        self._video_editor.unload()
        self._current_record = rec
        if rec.media_type == "video":
            vpath = self._store.capture_dir(rec.id) / (rec.video_filename or "recording.mp4")
            self._set_editor_mode_ui("video")
            self._video_editor.load_video(vpath, rec.title)
            self._status_lbl.set_text(f"🎥 {rec.title}  •  {vpath.name}")
        else:
            frame = self._store.load_frame(rec.id)
            scene = self._store.load_scene(rec.id)
            self._canvas.load_document(frame, scene)
            self._sync_effects_controls(scene.effects)
            self._set_editor_mode_ui("image")
            self._status_lbl.set_text(f"📷 {rec.title}  •  {frame.width} × {frame.height} px")
            GLib.idle_add(self._fit_canvas)
        self.schedule_refresh_tray()

    def _clear_open_document(self) -> None:
        self._video_editor.unload()
        self._current_record = None
        self._canvas.frame = None
        self._canvas.scene = Scene()
        self._set_editor_mode_ui("empty")
        self._status_lbl.set_text(tr("status_ready"))

    def _delete_record_by_id(self, rec: CaptureRecord) -> None:
        was_current = self._current_record is not None and self._current_record.id == rec.id
        if was_current:
            self._video_editor.unload()
        try:
            self._store.delete(rec.id)
        except Exception as exc:
            self.show_toast(tr("toast_delete_error", error=exc))
            return

        remaining = self._store.list(limit=25)
        if was_current:
            if remaining:
                self.open_record(remaining[0], force=True)
            else:
                self._clear_open_document()
        self.schedule_refresh_tray()
        self.show_toast(tr("toast_deleted", title=rec.title))

    def _duplicate_record(self, rec: CaptureRecord) -> None:
        copy_title = f"{rec.title} (cópia)"
        try:
            if rec.media_type == "video":
                vpath = self._store.capture_dir(rec.id) / (rec.video_filename or "recording.mp4")
                preview = None
                if self._store.source_path(rec.id).exists():
                    preview = CaptureFrame.from_png_bytes(
                        self._store.source_path(rec.id).read_bytes(), source_kind="library"
                    )
                else:
                    try:
                        preview = extract_video_frame(vpath, timestamp_sec=0.1)
                    except Exception:
                        pass
                new_rec = self._store.insert_video(vpath, preview_frame=preview, title=copy_title, tags=rec.tags)
            else:
                frame = self._store.load_frame(rec.id)
                scene = self._store.load_scene(rec.id)
                new_rec = self._store.insert_image(frame, scene, title=copy_title, tags=rec.tags)
            self.open_record(new_rec)
            self.show_toast(tr("toast_duplicated", title=new_rec.title))
        except Exception as exc:
            self.show_toast(tr("toast_duplicate_error", error=exc))

    def _duplicate_current_record(self) -> None:
        if self._current_record is not None:
            self._duplicate_record(self._current_record)

    def _delete_current_record(self) -> None:
        if self._current_record is not None:
            self._delete_record_by_id(self._current_record)

    def _on_library_external_change(self) -> None:
        if self._current_record is not None:
            try:
                latest = self._store.get(self._current_record.id)
                if latest.video_filename != self._current_record.video_filename or latest.title != self._current_record.title:
                    self.open_record(latest, force=True)
            except KeyError:
                remaining = self._store.list(limit=25)
                if remaining:
                    self.open_record(remaining[0], force=True)
                else:
                    self._clear_open_document()
        self.schedule_refresh_tray()

    def _on_video_frame_grabbed(self, frame: CaptureFrame, title: str) -> None:
        rec = self._store.insert_image(frame, Scene(), title=title)
        self.open_record(rec)
        self.show_toast(tr("toast_frame_grabbed"))

    def _on_video_edited_created(self, temp_mp4: Path, title: str) -> None:
        preview = None
        try:
            preview = extract_video_frame(temp_mp4, timestamp_sec=0.1)
        except Exception:
            pass
        rec = self._store.insert_video(temp_mp4, preview_frame=preview, title=title)
        temp_mp4.unlink(missing_ok=True)
        self.open_record(rec)
        self.show_toast(tr("toast_video_edited_saved"))

    def _prompt_rename_record(self, rec: CaptureRecord) -> None:
        dlg = Gtk.Dialog(title=tr("dlg_rename_title"), transient_for=self, modal=True)
        dlg.add_button(tr("btn_cancel"), Gtk.ResponseType.CANCEL)
        dlg.add_button(tr("btn_save"), Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        entry = Gtk.Entry(text=rec.title)
        entry.set_activates_default(True)
        dlg.set_default_response(Gtk.ResponseType.OK)
        box.append(entry)

        def on_resp(d, resp):
            if resp == Gtk.ResponseType.OK:
                nt = entry.get_text().strip()
                if nt:
                    is_open_video = (
                        self._current_record is not None
                        and self._current_record.id == rec.id
                        and self._current_record.media_type == "video"
                    )
                    if is_open_video:
                        self._video_editor.unload()
                    updated = self._store.rename(rec.id, nt)
                    if self._current_record and self._current_record.id == rec.id:
                        self.open_record(updated, force=is_open_video)
                        if not is_open_video:
                            self._current_record = updated
                            self._status_lbl.set_text(
                                f"📷 {updated.title}  •  {self._canvas.frame.width} × {self._canvas.frame.height} px"
                                if self._canvas.frame
                                else updated.title
                            )
                    self.schedule_refresh_tray()
            d.destroy()

        dlg.connect("response", on_resp)
        dlg.present()

    def _show_tray_context_menu(self, anchor: Gtk.Widget, rec: CaptureRecord) -> None:
        pop = Gtk.Popover()
        pop.set_parent(anchor)
        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        menu.set_margin_top(6)
        menu.set_margin_bottom(6)
        menu.set_margin_start(6)
        menu.set_margin_end(6)

        def add_item(label: str, cb: Callable[[], None], destructive: bool = False) -> None:
            b = Gtk.Button(label=label)
            b.add_css_class("flat")
            if destructive:
                b.add_css_class("destructive-action")

            def run(_btn):
                pop.popdown()
                cb()

            b.connect("clicked", run)
            menu.append(b)

        add_item(tr("ctx_open_editor"), lambda: self.open_record(rec))
        add_item(tr("ctx_copy"), lambda: self._copy_record_to_clipboard(rec))
        add_item(tr("ctx_duplicate"), lambda: self._duplicate_record(rec))
        add_item(tr("ctx_rename"), lambda: self._prompt_rename_record(rec))
        add_item(
            tr("ctx_open_folder"),
            lambda: subprocess.Popen(["xdg-open", str(self._store.capture_dir(rec.id))]),
        )
        add_item(tr("ctx_delete_capture"), lambda: self._delete_record_by_id(rec), destructive=True)

        pop.set_child(menu)
        pop.popup()

    def schedule_refresh_tray(self) -> None:
        """Defer tray/library widget rebuild to GLib idle so active click gestures never hit freed widgets."""
        if self._tray_refresh_scheduled:
            return
        self._tray_refresh_scheduled = True

        def _do_refresh() -> bool:
            self._tray_refresh_scheduled = False
            self.refresh_recent_tray()
            return False

        GLib.idle_add(_do_refresh)

    def refresh_recent_tray(self) -> None:
        while True:
            ch = self._tray_box.get_first_child()
            if ch is None:
                break
            self._tray_box.remove(ch)

        for rec in self._store.list(limit=30):
            ov = Gtk.Overlay()

            btn = Gtk.Button()
            btn.add_css_class("recent-thumb-btn")
            if self._current_record and rec.id == self._current_record.id:
                btn.add_css_class("tool-btn-active")
            btn.set_tooltip_text(tr("tray_thumb_tooltip", title=rec.title))

            preview = self._store.preview_path(rec.id)
            if preview.exists():
                pic = Gtk.Picture.new_for_filename(str(preview))
                pic.set_size_request(112, 72)
                pic.set_can_shrink(True)
                btn.set_child(pic)
            else:
                lbl = Gtk.Label(label=tr("tray_video_fallback") if rec.media_type == "video" else "📷")
                lbl.set_size_request(112, 72)
                btn.set_child(lbl)

            btn.connect("clicked", lambda _b, r=rec: self.open_record(r))

            # Right-click context menu on thumbnail
            rclick = Gtk.GestureClick()
            rclick.set_button(3)
            rclick.connect("pressed", lambda _g, _n, _x, _y, w=btn, r=rec: self._show_tray_context_menu(w, r))
            btn.add_controller(rclick)

            ov.set_child(btn)

            # Corner quick-delete ✕ button right on the thumbnail
            del_btn = Gtk.Button(label="✕")
            del_btn.add_css_class("tray-delete-btn")
            del_btn.set_tooltip_text(tr("tray_delete_tooltip", title=rec.title))
            del_btn.set_halign(Gtk.Align.END)
            del_btn.set_valign(Gtk.Align.START)
            del_btn.set_margin_top(2)
            del_btn.set_margin_end(2)
            del_btn.connect("clicked", lambda _b, r=rec: self._delete_record_by_id(r))
            ov.add_overlay(del_btn)

            self._tray_box.append(ov)

        self._library_view.refresh()

    def _undo(self) -> None:
        if self._canvas.undo_stack.undo(self._canvas.scene):
            self._sync_effects_controls(self._canvas.scene.effects)
            self._on_scene_changed()
            self._canvas.queue_draw()

    def _redo(self) -> None:
        if self._canvas.undo_stack.redo(self._canvas.scene):
            self._sync_effects_controls(self._canvas.scene.effects)
            self._on_scene_changed()
            self._canvas.queue_draw()

    def _set_zoom(self, zoom: float) -> None:
        self._canvas.set_zoom(zoom)
        self._zoom_lbl.set_text(f"{int(round(self._canvas.zoom * 100))}%")

    def _fit_canvas(self) -> bool:
        alloc = self._canvas_scroll.get_allocation()
        if alloc.width > 40 and alloc.height > 40:
            self._canvas.fit_to_viewport(alloc.width, alloc.height)
            self._zoom_lbl.set_text(f"{int(round(self._canvas.zoom * 100))}%")
        return False

    def _show_canvas_context_menu(self, x: float, y: float) -> None:
        if self._canvas.frame is None:
            return
        pop = Gtk.Popover()
        pop.set_parent(self._canvas)
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        pop.set_pointing_to(rect)

        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        menu.set_margin_top(6)
        menu.set_margin_bottom(6)
        menu.set_margin_start(6)
        menu.set_margin_end(6)

        def add_item(label: str, cb: Callable[[], None], destructive: bool = False) -> None:
            b = Gtk.Button(label=label)
            b.add_css_class("flat")
            if destructive:
                b.add_css_class("destructive-action")

            def run(_btn):
                pop.popdown()
                cb()

            b.connect("clicked", run)
            menu.append(b)

        add_item(tr("ctx_copy_image"), self._copy_to_clipboard)
        add_item(tr("ctx_export_image"), self._open_export_dialog)
        add_item(tr("ctx_duplicate_capture"), self._duplicate_current_record)
        if self._canvas.selected_id is not None:
            add_item(tr("ctx_delete_selected"), self._canvas.delete_selected, destructive=True)

        pop.set_child(menu)
        pop.connect("closed", lambda p: p.unparent())
        pop.popup()

    def _copy_record_to_clipboard(self, rec: CaptureRecord) -> None:
        if self._current_record is not None and self._current_record.id == rec.id:
            self._copy_to_clipboard()
            return
        if rec.media_type == "video":
            vpath = self._store.video_path(rec)
            if not vpath.exists():
                vpath = self._store.capture_dir(rec.id) / (rec.video_filename or "recording.mp4")
            if copy_file_to_clipboard(vpath):
                self.show_toast(tr("toast_video_copied", name=vpath.name))
            else:
                self.show_toast(tr("toast_video_copy_error"))
            return
        try:
            frame = self._store.load_frame(rec.id)
            scene = self._store.load_scene(rec.id)
            png = encode_still(frame, scene, "png")
            named_path = self._store.named_image_path(rec.id, rec.title)
            if named_path.name not in ("source.png", "preview.png"):
                tmp = named_path.with_name(named_path.name + ".tmp")
                tmp.write_bytes(png)
                tmp.replace(named_path)
            else:
                named_path = None
            if copy_png_to_clipboard(png, file_path=named_path):
                self.show_toast(tr("toast_image_copied", title=rec.title))
            else:
                self.show_toast(tr("vid_clipboard_unavailable"))
        except Exception as exc:
            self.show_toast(tr("toast_copy_error", error=exc))

    def _copy_to_clipboard(self) -> None:
        if self._current_record is None:
            return
        if self._current_record.media_type == "video":
            vpath = self._store.video_path(self._current_record)
            if not vpath.exists():
                vpath = self._store.capture_dir(self._current_record.id) / (
                    self._current_record.video_filename or "recording.mp4"
                )
            if copy_file_to_clipboard(vpath):
                self.show_toast(tr("toast_video_copied_paste", name=vpath.name))
            else:
                self.show_toast(tr("toast_video_copy_error"))
            return

        if self._canvas.frame is None:
            return
        png = encode_still(self._canvas.frame, self._canvas.scene, "png")
        named_path = self._store.named_image_path(self._current_record.id, self._current_record.title)
        try:
            if named_path.name not in ("source.png", "preview.png"):
                tmp = named_path.with_name(named_path.name + ".tmp")
                tmp.write_bytes(png)
                tmp.replace(named_path)
            else:
                named_path = None
        except Exception:
            named_path = None
        if copy_png_to_clipboard(png, file_path=named_path):
            self.show_toast(tr("toast_image_copied_edits"))
        else:
            self.show_toast(tr("vid_clipboard_unavailable"))

    def _open_export_dialog(self) -> None:
        if self._canvas.frame is None:
            return
        chooser = Gtk.FileChooserNative.new(
            tr("dlg_export_title"), self, Gtk.FileChooserAction.SAVE, tr("btn_save"), tr("btn_cancel")
        )
        preferred_dir = self._config.resolved_captures_dir()
        try:
            ensure_captures_dir(preferred_dir)
        except Exception:
            pass
        for cand in (preferred_dir, Path.home() / "Imagens", Path.home() / "Pictures", Path.home()):
            if cand.exists() and cand.is_dir():
                chooser.set_current_folder(Gio.File.new_for_path(str(cand)))
                break
        base_name = (self._current_record.title if self._current_record else "captura").replace("/", "-")
        chooser.set_current_name(f"{base_name}.png")
        self._active_chooser = chooser  # Keep strong Python ref until response!

        for name, pat in (("PNG (*.png)", "*.png"), ("JPEG (*.jpg)", "*.jpg"), ("GIF (*.gif)", "*.gif"), ("PDF (*.pdf)", "*.pdf")):
            ff = Gtk.FileFilter()
            ff.set_name(name)
            ff.add_pattern(pat)
            chooser.add_filter(ff)

        def on_resp(dlg, resp):
            self._active_chooser = None
            if resp == Gtk.ResponseType.ACCEPT:
                gfile = dlg.get_file()
                if gfile and gfile.get_path():
                    p = Path(gfile.get_path())
                    if p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".pdf"):
                        p = p.with_suffix(".png")
                    save_still(self._canvas.frame, self._canvas.scene, p)
                    img_title = self._current_record.title if self._current_record else p.stem
                    fmt = p.suffix.lstrip(".").upper() or "PNG"
                    job_id = self._on_export_started(img_title, p, "image", fmt, 0)
                    final_b = p.stat().st_size if p.exists() else 0
                    self._on_export_finished(job_id, p, final_b)
                    self.show_toast(tr("toast_exported", name=p.name))
            dlg.destroy()

        chooser.connect("response", on_resp)
        chooser.show()
