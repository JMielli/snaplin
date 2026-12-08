"""SnapLin Library view with search, media filter, sort, date grouping, and Grid/List modes."""

from __future__ import annotations

import subprocess
from datetime import date, datetime, timedelta
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from snaplin.config import AppConfig
from snaplin.i18n import get_language, tr
from snaplin.library.store import (
    CaptureRecord,
    LibraryStore,
    group_records_by_date,
)

_SORT_OPTIONS: tuple[tuple[str, str], ...] = (
    ("created", "lib_sort_created"),
    ("updated", "lib_sort_updated"),
    ("name", "lib_sort_name"),
)

_GROUP_OPTIONS: tuple[tuple[str, str], ...] = (
    ("none", "lib_group_none"),
    ("created", "lib_group_created"),
    ("updated", "lib_group_updated"),
)


_EN_MONTHS = ("", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def format_group_date_label(day: date, *, today: Optional[date] = None) -> str:
    """Format a date bucket header cleanly for the active UI language."""
    ref = today or date.today()
    if get_language() == "en_US":
        date_str = f"{_EN_MONTHS[day.month]} {day.day:02d}, {day.year:04d}"
    else:
        date_str = day.strftime("%d/%m/%Y")
    if day == ref:
        return tr("lib_group_today", date=date_str)
    if day == ref - timedelta(days=1):
        return tr("lib_group_yesterday", date=date_str)
    return date_str


class LibraryView(Gtk.Box):
    def __init__(
        self,
        store: LibraryStore,
        on_open_record: Callable[[CaptureRecord], None],
        on_library_changed: Callable[[], None],
        config: Optional[AppConfig] = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.set_margin_top(10)
        self.set_margin_bottom(10)
        self.set_margin_start(12)
        self.set_margin_end(12)

        self._store = store
        self._on_open_record = on_open_record
        self._on_library_changed = on_library_changed
        self._config = config

        self._filter_media: Optional[str] = None
        self._sort_by: str = (
            config.library_sort_by
            if config and config.library_sort_by in ("created", "updated", "name")
            else "created"
        )
        self._sort_desc: bool = bool(config.library_sort_desc) if config else True
        self._group_by: str = (
            config.library_group_by
            if config and config.library_group_by in ("none", "created", "updated")
            else "none"
        )
        self._view_mode: str = (
            config.library_view_mode
            if config and config.library_view_mode in ("grid", "list")
            else "grid"
        )
        self._syncing_controls = True

        # --- Row 1: Search + Media Type Filter + Grid/List View Mode ---
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._search = Gtk.SearchEntry(placeholder_text=tr("lib_search_placeholder"))
        self._search.set_hexpand(True)
        self._search.connect("search-changed", lambda _e: self.refresh())
        bar.append(self._search)

        media_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        media_box.add_css_class("linked")
        first_media_tb: Optional[Gtk.ToggleButton] = None
        for label, mtype in (
            (tr("lib_filter_all"), None),
            (tr("lib_filter_images"), "image"),
            (tr("lib_filter_videos"), "video"),
        ):
            tb = Gtk.ToggleButton(label=label)
            if first_media_tb is None:
                first_media_tb = tb
                tb.set_active(True)
            else:
                tb.set_group(first_media_tb)
            tb.connect("toggled", self._on_media_filter_toggled, mtype)
            media_box.append(tb)
        bar.append(media_box)

        view_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        view_box.add_css_class("linked")
        self._btn_grid = Gtk.ToggleButton()
        self._btn_grid.set_child(Gtk.Image.new_from_icon_name("view-grid-symbolic"))
        self._btn_grid.set_tooltip_text(tr("lib_view_grid_tooltip"))
        self._btn_grid.set_active(self._view_mode == "grid")
        self._btn_grid.connect("toggled", self._on_view_mode_toggled, "grid")

        self._btn_list = Gtk.ToggleButton()
        self._btn_list.set_group(self._btn_grid)
        self._btn_list.set_child(Gtk.Image.new_from_icon_name("view-list-symbolic"))
        self._btn_list.set_tooltip_text(tr("lib_view_list_tooltip"))
        self._btn_list.set_active(self._view_mode == "list")
        self._btn_list.connect("toggled", self._on_view_mode_toggled, "list")

        view_box.append(self._btn_grid)
        view_box.append(self._btn_list)
        bar.append(view_box)
        self.append(bar)

        # --- Row 2: Sort & Group Controls ---
        org_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)

        sort_lbl = Gtk.Label(label=tr("lib_sort_label"), xalign=0)
        sort_lbl.add_css_class("caption")
        sort_lbl.add_css_class("dim-label")
        org_bar.append(sort_lbl)

        self._sort_drop = Gtk.DropDown(
            model=Gtk.StringList.new([tr(k) for _, k in _SORT_OPTIONS])
        )
        sort_codes = [code for code, _ in _SORT_OPTIONS]
        self._sort_drop.set_selected(sort_codes.index(self._sort_by))
        self._sort_drop.connect("notify::selected", self._on_sort_changed)
        org_bar.append(self._sort_drop)

        self._sort_dir_btn = Gtk.Button()
        self._sync_sort_dir_button()
        self._sort_dir_btn.connect("clicked", self._on_toggle_sort_dir)
        org_bar.append(self._sort_dir_btn)

        sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        sep.set_margin_start(4)
        sep.set_margin_end(4)
        org_bar.append(sep)

        group_lbl = Gtk.Label(label=tr("lib_group_label"), xalign=0)
        group_lbl.add_css_class("caption")
        group_lbl.add_css_class("dim-label")
        org_bar.append(group_lbl)

        self._group_drop = Gtk.DropDown(
            model=Gtk.StringList.new([tr(k) for _, k in _GROUP_OPTIONS])
        )
        group_codes = [code for code, _ in _GROUP_OPTIONS]
        self._group_drop.set_selected(group_codes.index(self._group_by))
        self._group_drop.connect("notify::selected", self._on_group_changed)
        org_bar.append(self._group_drop)

        self.append(org_bar)

        # --- Scrollable Content Area (supports grouped/ungrouped Grid & List) ---
        scroll = Gtk.ScrolledWindow()
        scroll.set_hexpand(True)
        scroll.set_vexpand(True)
        self._content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self._content_box.set_margin_top(4)
        self._content_box.set_margin_bottom(8)
        scroll.set_child(self._content_box)
        self.append(scroll)

        self._empty_lbl = Gtk.Label(label=tr("lib_empty"))
        self._empty_lbl.add_css_class("dim-label")
        self._empty_lbl.set_visible(False)
        self.append(self._empty_lbl)

        self._syncing_controls = False

    def _save_preferences(self) -> None:
        if self._config is None:
            return
        self._config.library_sort_by = self._sort_by
        self._config.library_sort_desc = self._sort_desc
        self._config.library_group_by = self._group_by
        self._config.library_view_mode = self._view_mode
        self._config.save()

    def _sync_sort_dir_button(self) -> None:
        if self._sort_desc:
            self._sort_dir_btn.set_label("↓")
            self._sort_dir_btn.set_tooltip_text(tr("lib_sort_dir_desc_tooltip"))
        else:
            self._sort_dir_btn.set_label("↑")
            self._sort_dir_btn.set_tooltip_text(tr("lib_sort_dir_asc_tooltip"))

    def _on_media_filter_toggled(self, btn: Gtk.ToggleButton, mtype: Optional[str]) -> None:
        if self._syncing_controls or not btn.get_active():
            return
        self._filter_media = mtype
        self.refresh()

    def _on_view_mode_toggled(self, btn: Gtk.ToggleButton, mode: str) -> None:
        if self._syncing_controls or not btn.get_active():
            return
        self._view_mode = mode
        self._save_preferences()
        self.refresh()

    def _on_sort_changed(self, drop: Gtk.DropDown, _pspec) -> None:
        if self._syncing_controls:
            return
        idx = int(drop.get_selected())
        if 0 <= idx < len(_SORT_OPTIONS):
            new_sort = _SORT_OPTIONS[idx][0]
            if new_sort != self._sort_by:
                self._sort_by = new_sort
                self._sort_desc = new_sort != "name"
                self._sync_sort_dir_button()
                self._save_preferences()
                self.refresh()

    def _on_toggle_sort_dir(self, _btn) -> None:
        self._sort_desc = not self._sort_desc
        self._sync_sort_dir_button()
        self._save_preferences()
        self.refresh()

    def _on_group_changed(self, drop: Gtk.DropDown, _pspec) -> None:
        if self._syncing_controls:
            return
        idx = int(drop.get_selected())
        if 0 <= idx < len(_GROUP_OPTIONS):
            new_group = _GROUP_OPTIONS[idx][0]
            if new_group != self._group_by:
                self._group_by = new_group
                self._save_preferences()
                self.refresh()

    def refresh(self) -> None:
        while True:
            child = self._content_box.get_first_child()
            if child is None:
                break
            self._content_box.remove(child)

        query = self._search.get_text().strip()
        if query:
            records = self._store.search(query, limit=500)
            if self._filter_media:
                records = [r for r in records if r.media_type == self._filter_media]
        else:
            records = self._store.list(limit=500, media_type=self._filter_media)

        self._empty_lbl.set_visible(len(records) == 0)
        if not records:
            return

        groups = group_records_by_date(
            records,
            group_by=self._group_by,
            sort_by=self._sort_by,
            descending=self._sort_desc,
        )

        for day, items in groups:
            if day is not None:
                self._content_box.append(self._build_group_header(day, len(items)))
            if self._view_mode == "list":
                list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                for rec in items:
                    list_box.append(self._build_list_row(rec))
                self._content_box.append(list_box)
            else:
                flow = Gtk.FlowBox()
                flow.set_valign(Gtk.Align.START)
                flow.set_max_children_per_line(6)
                flow.set_min_children_per_line(2)
                flow.set_column_spacing(12)
                flow.set_row_spacing(12)
                flow.set_selection_mode(Gtk.SelectionMode.NONE)
                for rec in items:
                    flow.append(self._build_grid_card(rec))
                self._content_box.append(flow)

    def _build_group_header(self, day: date, count: int) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.add_css_class("library-group-header")

        title = Gtk.Label(label=format_group_date_label(day), xalign=0)
        title.add_css_class("heading")
        row.append(title)

        count_txt = (
            tr("lib_group_count", count=count)
            if count == 1
            else tr("lib_group_count_plural", count=count)
        )
        badge = Gtk.Label(label=count_txt)
        badge.add_css_class("library-group-count")
        row.append(badge)

        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        sep.set_hexpand(True)
        sep.set_valign(Gtk.Align.CENTER)
        row.append(sep)
        return row

    def _format_meta_line(self, rec: CaptureRecord) -> str:
        created_ts = datetime.fromtimestamp(rec.created_unix).strftime("%d/%m/%Y %H:%M")
        updated_ts = datetime.fromtimestamp(rec.updated_unix or rec.created_unix).strftime("%d/%m/%Y %H:%M")
        show_updated = (
            self._sort_by == "updated"
            or self._group_by == "updated"
            or ((rec.updated_unix or rec.created_unix) > rec.created_unix)
        )
        if show_updated and self._view_mode == "list":
            parts = [tr("lib_meta_created", ts=created_ts), tr("lib_meta_updated", ts=updated_ts)]
        elif self._sort_by == "updated" or self._group_by == "updated":
            parts = [tr("lib_meta_updated", ts=updated_ts)]
        else:
            parts = [created_ts]
        if rec.tags:
            parts.append(", ".join(rec.tags))
        return "  •  ".join(parts)

    def _build_grid_card(self, rec: CaptureRecord) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.set_size_request(210, 195)
        card.add_css_class("card")
        card.set_margin_top(4)
        card.set_margin_bottom(4)
        card.set_margin_start(4)
        card.set_margin_end(4)

        preview_file = self._store.preview_path(rec.id)
        if preview_file.exists():
            pic = Gtk.Picture.new_for_filename(str(preview_file))
            pic.set_size_request(196, 110)
            pic.set_can_shrink(True)
            open_btn = Gtk.Button()
            open_btn.add_css_class("flat")
            open_btn.set_child(pic)
        else:
            open_btn = Gtk.Button(
                label=tr("lib_video_badge") if rec.media_type == "video" else tr("lib_image_badge")
            )
            open_btn.set_size_request(196, 110)
        open_btn.connect("clicked", lambda _b, r=rec: self._on_open_record(r))
        card.append(open_btn)

        icon = "🎥" if rec.media_type == "video" else "📷"
        title = Gtk.Label(label=f"{icon} {rec.title}", xalign=0, ellipsize=3)
        title.add_css_class("heading")
        title.set_margin_start(6)
        title.set_margin_end(6)
        card.append(title)

        meta = Gtk.Label(label=self._format_meta_line(rec), xalign=0, ellipsize=3)
        meta.add_css_class("caption")
        meta.add_css_class("dim-label")
        meta.set_margin_start(6)
        meta.set_margin_end(6)
        card.append(meta)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        actions.set_margin_start(6)
        actions.set_margin_end(6)
        actions.set_margin_bottom(6)

        btn_ren = Gtk.Button(label=tr("lib_btn_rename"))
        btn_ren.add_css_class("flat")
        btn_ren.connect("clicked", lambda _b, r=rec: self._prompt_rename(r))

        btn_dir = Gtk.Button(label=tr("lib_btn_folder"))
        btn_dir.add_css_class("flat")
        btn_dir.connect("clicked", lambda _b, r=rec: self._reveal_dir(r))

        btn_del = Gtk.Button(label=tr("lib_btn_delete"))
        btn_del.add_css_class("flat")
        btn_del.add_css_class("destructive-action")
        btn_del.connect("clicked", lambda _b, r=rec: self._delete_record(r))

        for b in (btn_ren, btn_dir, btn_del):
            actions.append(b)
        card.append(actions)
        return card

    def _build_list_row(self, rec: CaptureRecord) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.add_css_class("card")
        row.add_css_class("library-list-row")

        preview_file = self._store.preview_path(rec.id)
        if preview_file.exists():
            pic = Gtk.Picture.new_for_filename(str(preview_file))
            pic.set_size_request(88, 52)
            pic.set_can_shrink(True)
            thumb_btn = Gtk.Button()
            thumb_btn.add_css_class("flat")
            thumb_btn.set_child(pic)
        else:
            thumb_btn = Gtk.Button(label="🎥" if rec.media_type == "video" else "📷")
            thumb_btn.set_size_request(88, 52)
        thumb_btn.connect("clicked", lambda _b, r=rec: self._on_open_record(r))
        row.append(thumb_btn)

        info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        info_box.set_hexpand(True)
        info_box.set_valign(Gtk.Align.CENTER)

        top_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon = "🎥" if rec.media_type == "video" else "📷"
        title = Gtk.Label(label=f"{icon} {rec.title}", xalign=0, ellipsize=3)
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

        meta = Gtk.Label(label=self._format_meta_line(rec), xalign=0, ellipsize=3)
        meta.add_css_class("caption")
        meta.add_css_class("dim-label")
        info_box.append(meta)
        row.append(info_box)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        actions.set_valign(Gtk.Align.CENTER)

        btn_open = Gtk.Button(label=tr("lib_btn_open"))
        btn_open.add_css_class("suggested-action")
        btn_open.connect("clicked", lambda _b, r=rec: self._on_open_record(r))

        btn_ren = Gtk.Button(label=tr("lib_btn_rename"))
        btn_ren.add_css_class("flat")
        btn_ren.connect("clicked", lambda _b, r=rec: self._prompt_rename(r))

        btn_dir = Gtk.Button(label=tr("lib_btn_folder"))
        btn_dir.add_css_class("flat")
        btn_dir.connect("clicked", lambda _b, r=rec: self._reveal_dir(r))

        btn_del = Gtk.Button(label=tr("lib_btn_delete"))
        btn_del.add_css_class("flat")
        btn_del.add_css_class("destructive-action")
        btn_del.connect("clicked", lambda _b, r=rec: self._delete_record(r))

        for b in (btn_open, btn_ren, btn_dir, btn_del):
            actions.append(b)
        row.append(actions)
        return row

    def _prompt_rename(self, rec: CaptureRecord) -> None:
        dlg = Gtk.Dialog(title=tr("dlg_rename_title"), transient_for=self.get_root(), modal=True)
        dlg.add_button(tr("btn_cancel"), Gtk.ResponseType.CANCEL)
        dlg.add_button(tr("btn_save"), Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        title_entry = Gtk.Entry(text=rec.title)
        tags_entry = Gtk.Entry(text=", ".join(rec.tags), placeholder_text=tr("lib_tags_placeholder"))
        box.append(Gtk.Label(label=tr("lib_label_title"), xalign=0))
        box.append(title_entry)
        box.append(Gtk.Label(label=tr("lib_label_tags"), xalign=0))
        box.append(tags_entry)

        def on_resp(d, resp):
            if resp == Gtk.ResponseType.OK:
                new_t = title_entry.get_text().strip()
                if new_t:
                    self._store.rename(rec.id, new_t)
                new_tags = [t.strip() for t in tags_entry.get_text().split(",") if t.strip()]
                self._store.set_tags(rec.id, new_tags)
                self.refresh()
                self._on_library_changed()
            d.destroy()

        dlg.connect("response", on_resp)
        dlg.present()

    def _reveal_dir(self, rec: CaptureRecord) -> None:
        cdir = self._store.capture_dir(rec.id)
        try:
            subprocess.Popen(["xdg-open", str(cdir)])
        except Exception:
            pass

    def _delete_record(self, rec: CaptureRecord) -> None:
        self._store.delete(rec.id)

        def _post_delete() -> bool:
            self.refresh()
            self._on_library_changed()
            return False

        GLib.idle_add(_post_delete)
