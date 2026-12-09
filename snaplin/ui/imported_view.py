"""SnapLin Imported Files view: import local images/videos/folders without modifying originals."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk, Pango

from snaplin.config import AppConfig
from snaplin.i18n import tr
from snaplin.library.store import (
    SUPPORTED_IMAGE_EXTS,
    SUPPORTED_VIDEO_EXTS,
    ImportedFileRecord,
    LibraryStore,
)
from snaplin.ui.widgets import (
    MEDIA_ZOOM_LEVELS,
    attach_ctrl_scroll_zoom,
    build_item_zoom_controls,
    build_media_filter_buttons,
    build_view_mode_buttons,
    clamp_media_zoom,
    compute_grid_card_metrics,
    compute_list_row_metrics,
    create_action_button,
    format_media_zoom_pct,
    step_media_zoom,
)


class ImportedFilesView(Gtk.Box):
    """View for browsing computer-imported images and videos (non-destructive copy-on-edit)."""

    def __init__(
        self,
        store: LibraryStore,
        on_open_imported: Callable[[ImportedFileRecord], None],
        on_toast: Callable[[str], None],
        config: Optional[AppConfig] = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.set_margin_top(10)
        self.set_margin_bottom(10)
        self.set_margin_start(12)
        self.set_margin_end(12)

        self._store = store
        self._on_open_imported = on_open_imported
        self._on_toast = on_toast
        self._config = config
        self._filter_media: Optional[str] = None
        self._view_mode: str = (
            config.imported_view_mode
            if config and config.imported_view_mode in ("grid", "list")
            else "grid"
        )
        self._zoom: float = clamp_media_zoom(config.imported_zoom) if config else 1.0
        self._syncing_controls = True
        self._active_chooser = None

        # Top search + filter + view mode + zoom + import action bar
        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        self._search = Gtk.SearchEntry(placeholder_text=tr("lib_search_placeholder"))
        self._search.set_hexpand(True)
        self._search.connect("search-changed", lambda _e: self.refresh())
        top_bar.append(self._search)

        media_box, _ = build_media_filter_buttons(self._on_media_filter_changed)
        top_bar.append(media_box)

        view_box, self._btn_grid, self._btn_list = build_view_mode_buttons(
            self._view_mode, self._on_view_mode_changed
        )
        top_bar.append(view_box)

        zoom_box, self._btn_zoom_out, self._btn_zoom_reset, self._btn_zoom_in = (
            build_item_zoom_controls(
                self._zoom,
                on_zoom_out=lambda: self.step_zoom(-1),
                on_zoom_reset=lambda: self.set_zoom(1.0),
                on_zoom_in=lambda: self.step_zoom(1),
            )
        )
        top_bar.append(zoom_box)
        self._sync_zoom_buttons()

        btn_files = create_action_button(
            tr("imp_btn_files"),
            icon_name="document-open-symbolic",
            tooltip=tr("imp_btn_files"),
            css_classes=("suggested-action",),
            on_clicked=lambda _b: self.prompt_import_files(),
        )
        btn_folder = create_action_button(
            tr("imp_btn_folder"),
            icon_name="folder-open-symbolic",
            tooltip=tr("imp_btn_folder"),
            on_clicked=lambda _b: self.prompt_import_folder(),
        )
        top_bar.append(btn_files)
        top_bar.append(btn_folder)
        self.append(top_bar)

        # Informational note about non-destructive copy behavior
        hint_lbl = Gtk.Label(label=tr("imp_hint_copy"), xalign=0, wrap=True)
        hint_lbl.add_css_class("caption")
        hint_lbl.add_css_class("dim-label")
        self.append(hint_lbl)

        # Scrollable content container (Grid or List)
        scroll = Gtk.ScrolledWindow()
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        attach_ctrl_scroll_zoom(scroll, self.step_zoom)
        self._content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._content_box.set_margin_top(4)
        self._content_box.set_margin_bottom(8)
        scroll.set_child(self._content_box)
        self.append(scroll)

        self._empty_lbl = Gtk.Label(label=tr("imp_empty"), wrap=True, xalign=0.5)
        self._empty_lbl.add_css_class("dim-label")
        self._empty_lbl.set_justify(Gtk.Justification.CENTER)
        self._empty_lbl.set_visible(False)
        self.append(self._empty_lbl)

        self._syncing_controls = False
        self.refresh()

    def _save_preferences(self) -> None:
        if self._config is None:
            return
        self._config.imported_view_mode = self._view_mode
        self._config.imported_zoom = self._zoom
        self._config.save()

    def _sync_zoom_buttons(self) -> None:
        self._btn_zoom_reset.set_label(format_media_zoom_pct(self._zoom))
        self._btn_zoom_out.set_sensitive(self._zoom > MEDIA_ZOOM_LEVELS[0] + 1e-4)
        self._btn_zoom_in.set_sensitive(self._zoom < MEDIA_ZOOM_LEVELS[-1] - 1e-4)

    def set_zoom(self, zoom: float) -> None:
        new_zoom = clamp_media_zoom(zoom)
        if abs(new_zoom - self._zoom) < 1e-4:
            return
        self._zoom = new_zoom
        self._sync_zoom_buttons()
        self._save_preferences()
        self.refresh()

    def step_zoom(self, direction: int) -> None:
        self.set_zoom(step_media_zoom(self._zoom, direction))

    def _on_view_mode_changed(self, mode: str) -> None:
        if self._syncing_controls or mode == self._view_mode:
            return
        self._view_mode = mode
        self._save_preferences()
        self.refresh()

    def _on_media_filter_changed(self, mtype: Optional[str]) -> None:
        if self._syncing_controls:
            return
        self._filter_media = mtype
        self.refresh()

    def refresh(self) -> None:
        while (ch := self._content_box.get_first_child()) is not None:
            self._content_box.remove(ch)

        query = self._search.get_text().strip()
        items = self._store.list_imported(media_type=self._filter_media, query=query)
        self._empty_lbl.set_visible(len(items) == 0)
        if not items:
            return

        if self._view_mode == "list":
            list_metrics = compute_list_row_metrics(self._zoom)
            list_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=list_metrics["list_spacing"]
            )
            for rec in items:
                list_box.append(self._build_list_row(rec, list_metrics))
            self._content_box.append(list_box)
        else:
            grid_metrics = compute_grid_card_metrics(
                self._zoom, base_card_w=230, base_thumb_w=216, base_thumb_h=110, footer_h=105
            )
            flow = Gtk.FlowBox()
            flow.set_valign(Gtk.Align.START)
            flow.set_max_children_per_line(grid_metrics["max_per_line"])
            flow.set_min_children_per_line(1)
            flow.set_column_spacing(grid_metrics["spacing"])
            flow.set_row_spacing(grid_metrics["spacing"])
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            for rec in items:
                flow.append(self._build_card(rec, grid_metrics))
            self._content_box.append(flow)

    def _build_card(self, rec: ImportedFileRecord, metrics: dict[str, int]) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.set_size_request(metrics["card_w"], metrics["card_h"])
        card.add_css_class("card")
        card.set_margin_top(4)
        card.set_margin_bottom(4)
        card.set_margin_start(4)
        card.set_margin_end(4)

        exists = Path(rec.source_path).exists()
        preview_file = self._store.imported_preview_path(rec.id)
        if preview_file.exists():
            pic = Gtk.Picture.new_for_filename(str(preview_file))
            pic.set_size_request(metrics["thumb_w"], metrics["thumb_h"])
            pic.set_can_shrink(True)
            open_btn = create_action_button(
                css_classes=("flat",),
                on_clicked=lambda _b, r=rec: self._on_open_imported(r),
            )
            open_btn.set_child(pic)
        else:
            open_btn = create_action_button(
                tr("lib_video_badge") if rec.media_type == "video" else tr("lib_image_badge"),
                css_classes=("flat",),
                on_clicked=lambda _b, r=rec: self._on_open_imported(r),
            )
            open_btn.set_size_request(metrics["thumb_w"], metrics["thumb_h"])
        card.append(open_btn)

        icon = "🎥" if rec.media_type == "video" else "📷"
        title = Gtk.Label(label=f"{icon} {rec.title}", xalign=0, ellipsize=Pango.EllipsizeMode.END)
        title.add_css_class("heading")
        title.set_margin_start(6)
        title.set_margin_end(6)
        card.append(title)

        dim_part = f"  •  {rec.width}×{rec.height}" if (rec.width > 0 and rec.height > 0) else ""
        path_txt = rec.source_path if exists else f"{tr('imp_file_missing')} — {rec.source_path}"
        path_lbl = Gtk.Label(
            label=f"{path_txt}{dim_part}",
            xalign=0,
            ellipsize=Pango.EllipsizeMode.MIDDLE,
        )
        path_lbl.add_css_class("caption")
        path_lbl.add_css_class("imported-path-missing" if not exists else "dim-label")
        path_lbl.set_tooltip_text(rec.source_path)
        path_lbl.set_margin_start(6)
        path_lbl.set_margin_end(6)
        card.append(path_lbl)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        actions.set_margin_start(6)
        actions.set_margin_end(6)
        actions.set_margin_bottom(6)

        btn_open = create_action_button(
            tr("lib_btn_open"),
            css_classes=("suggested-action",),
            on_clicked=lambda _b, r=rec: self._on_open_imported(r),
            sensitive=exists,
        )
        btn_dir = create_action_button(
            tr("lib_btn_folder"),
            css_classes=("flat",),
            on_clicked=lambda _b, r=rec: self._reveal_source_dir(r),
        )
        btn_rem = create_action_button(
            tr("imp_btn_remove"),
            css_classes=("flat", "destructive-action"),
            on_clicked=lambda _b, r=rec: self._remove_entry(r),
        )
        for b in (btn_open, btn_dir, btn_rem):
            actions.append(b)
        card.append(actions)
        return card

    def _build_list_row(self, rec: ImportedFileRecord, metrics: dict[str, int]) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=metrics["row_spacing"])
        row.add_css_class("card")
        row.add_css_class("library-list-row")

        exists = Path(rec.source_path).exists()
        preview_file = self._store.imported_preview_path(rec.id)
        if preview_file.exists():
            pic = Gtk.Picture.new_for_filename(str(preview_file))
            pic.set_size_request(metrics["thumb_w"], metrics["thumb_h"])
            pic.set_can_shrink(True)
            thumb_btn = create_action_button(
                css_classes=("flat",),
                on_clicked=lambda _b, r=rec: self._on_open_imported(r),
                sensitive=exists,
            )
            thumb_btn.set_child(pic)
        else:
            thumb_btn = create_action_button(
                "🎥" if rec.media_type == "video" else "📷",
                css_classes=("flat",),
                on_clicked=lambda _b, r=rec: self._on_open_imported(r),
                sensitive=exists,
            )
            thumb_btn.set_size_request(metrics["thumb_w"], metrics["thumb_h"])
        row.append(thumb_btn)

        info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        info_box.set_hexpand(True)
        info_box.set_valign(Gtk.Align.CENTER)

        top_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon = "🎥" if rec.media_type == "video" else "📷"
        title = Gtk.Label(label=f"{icon} {rec.title}", xalign=0, ellipsize=Pango.EllipsizeMode.END)
        title.add_css_class("heading")
        top_line.append(title)

        type_lbl = Gtk.Label(
            label=tr("lib_type_video") if rec.media_type == "video" else tr("lib_type_image")
        )
        type_lbl.add_css_class("library-group-count")
        top_line.append(type_lbl)

        if rec.width > 0 and rec.height > 0:
            dim_lbl = Gtk.Label(label=f"{rec.width}×{rec.height}")
            dim_lbl.add_css_class("caption")
            dim_lbl.add_css_class("dim-label")
            top_line.append(dim_lbl)

        info_box.append(top_line)

        path_txt = rec.source_path if exists else f"{tr('imp_file_missing')} — {rec.source_path}"
        path_lbl = Gtk.Label(
            label=path_txt,
            xalign=0,
            ellipsize=Pango.EllipsizeMode.MIDDLE,
        )
        path_lbl.add_css_class("caption")
        path_lbl.add_css_class("imported-path-missing" if not exists else "dim-label")
        path_lbl.set_tooltip_text(rec.source_path)
        info_box.append(path_lbl)
        row.append(info_box)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        actions.set_valign(Gtk.Align.CENTER)

        btn_open = create_action_button(
            tr("lib_btn_open"),
            css_classes=("suggested-action",),
            on_clicked=lambda _b, r=rec: self._on_open_imported(r),
            sensitive=exists,
        )
        btn_dir = create_action_button(
            tr("lib_btn_folder"),
            css_classes=("flat",),
            on_clicked=lambda _b, r=rec: self._reveal_source_dir(r),
        )
        btn_rem = create_action_button(
            tr("imp_btn_remove"),
            css_classes=("flat", "destructive-action"),
            on_clicked=lambda _b, r=rec: self._remove_entry(r),
        )
        for b in (btn_open, btn_dir, btn_rem):
            actions.append(b)
        row.append(actions)
        return row

    def _reveal_source_dir(self, rec: ImportedFileRecord) -> None:
        parent = Path(rec.source_path).parent
        target = parent if parent.exists() else Path.home()
        try:
            subprocess.Popen(["xdg-open", str(target)])
        except Exception:
            pass

    def _remove_entry(self, rec: ImportedFileRecord) -> None:
        self._store.remove_imported(rec.id)
        GLib.idle_add(lambda: (self.refresh(), False)[1])

    def prompt_import_files(self) -> None:
        chooser = Gtk.FileChooserNative.new(
            tr("imp_dlg_files_title"),
            self.get_root(),
            Gtk.FileChooserAction.OPEN,
            tr("btn_apply"),
            tr("btn_cancel"),
        )
        chooser.set_select_multiple(True)

        all_filter = Gtk.FileFilter()
        all_filter.set_name(tr("imp_filter_all_media"))
        for ext in sorted(SUPPORTED_IMAGE_EXTS | SUPPORTED_VIDEO_EXTS):
            all_filter.add_pattern(f"*{ext}")
            all_filter.add_pattern(f"*{ext.upper()}")
        chooser.add_filter(all_filter)

        img_filter = Gtk.FileFilter()
        img_filter.set_name(tr("imp_filter_images"))
        for ext in sorted(SUPPORTED_IMAGE_EXTS):
            img_filter.add_pattern(f"*{ext}")
            img_filter.add_pattern(f"*{ext.upper()}")
        chooser.add_filter(img_filter)

        vid_filter = Gtk.FileFilter()
        vid_filter.set_name(tr("imp_filter_videos"))
        for ext in sorted(SUPPORTED_VIDEO_EXTS):
            vid_filter.add_pattern(f"*{ext}")
            vid_filter.add_pattern(f"*{ext.upper()}")
        chooser.add_filter(vid_filter)

        self._active_chooser = chooser  # Keep strong Python ref until response!

        def on_resp(dlg, resp):
            self._active_chooser = None
            if resp == Gtk.ResponseType.ACCEPT:
                files_model = dlg.get_files()
                imported_count = 0
                last_rec: Optional[ImportedFileRecord] = None
                if files_model is not None:
                    n = files_model.get_n_items()
                    for i in range(n):
                        gf = files_model.get_item(i)
                        if gf and gf.get_path():
                            try:
                                last_rec = self._store.import_file(Path(gf.get_path()))
                                imported_count += 1
                            except Exception:
                                pass
                self.refresh()
                if imported_count > 0:
                    self._on_toast(tr("imp_imported_count", count=imported_count))
                    if imported_count == 1 and last_rec is not None:
                        self._on_open_imported(last_rec)
                else:
                    self._on_toast(tr("imp_none_found"))
            dlg.destroy()

        chooser.connect("response", on_resp)
        chooser.show()

    def prompt_import_folder(self) -> None:
        chooser = Gtk.FileChooserNative.new(
            tr("imp_dlg_folder_title"),
            self.get_root(),
            Gtk.FileChooserAction.SELECT_FOLDER,
            tr("btn_apply"),
            tr("btn_cancel"),
        )
        self._active_chooser = chooser  # Keep strong Python ref until response!

        def on_resp(dlg, resp):
            self._active_chooser = None
            if resp == Gtk.ResponseType.ACCEPT:
                gfile = dlg.get_file()
                if gfile and gfile.get_path():
                    try:
                        recs = self._store.import_folder(Path(gfile.get_path()))
                    except Exception:
                        recs = []
                    self.refresh()
                    if recs:
                        self._on_toast(tr("imp_imported_count", count=len(recs)))
                    else:
                        self._on_toast(tr("imp_none_found"))
            dlg.destroy()

        chooser.connect("response", on_resp)
        chooser.show()
