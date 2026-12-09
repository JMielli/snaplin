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
from snaplin.ui.widgets import (
    MEDIA_ZOOM_LEVELS,
    attach_ctrl_scroll_zoom,
    build_item_zoom_controls,
    build_media_filter_buttons,
    build_view_mode_buttons,
    clamp_media_zoom,
    compute_grid_card_metrics,
    compute_list_row_metrics,
    format_media_zoom_pct,
    step_media_zoom,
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
        self._zoom: float = clamp_media_zoom(config.library_zoom) if config else 1.0
        self._syncing_controls = True

        # --- Row 1: Search + Media Type Filter + Grid/List View Mode + Item Zoom ---
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._search = Gtk.SearchEntry(placeholder_text=tr("lib_search_placeholder"))
        self._search.set_hexpand(True)
        self._search.connect("search-changed", lambda _e: self.refresh())
        bar.append(self._search)

        media_box, _ = build_media_filter_buttons(self._on_media_filter_changed)
        bar.append(media_box)

        view_box, self._btn_grid, self._btn_list = build_view_mode_buttons(
            self._view_mode, self._on_view_mode_changed
        )
        bar.append(view_box)

        zoom_box, self._btn_zoom_out, self._btn_zoom_reset, self._btn_zoom_in = (
            build_item_zoom_controls(
                self._zoom,
                on_zoom_out=lambda: self.step_zoom(-1),
                on_zoom_reset=lambda: self.set_zoom(1.0),
                on_zoom_in=lambda: self.step_zoom(1),
            )
        )
        bar.append(zoom_box)
        self._sync_zoom_buttons()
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
        attach_ctrl_scroll_zoom(scroll, self.step_zoom)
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
        self._config.library_zoom = self._zoom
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

    def _sync_sort_dir_button(self) -> None:
        if self._sort_desc:
            self._sort_dir_btn.set_label("↓")
            self._sort_dir_btn.set_tooltip_text(tr("lib_sort_dir_desc_tooltip"))
        else:
            self._sort_dir_btn.set_label("↑")
            self._sort_dir_btn.set_tooltip_text(tr("lib_sort_dir_asc_tooltip"))

    def _on_media_filter_changed(self, mtype: Optional[str]) -> None:
        if self._syncing_controls:
            return
        self._filter_media = mtype
        self.refresh()

    def _on_view_mode_changed(self, mode: str) -> None:
        if self._syncing_controls or mode == self._view_mode:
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

        grid_metrics = compute_grid_card_metrics(
            self._zoom, base_card_w=210, base_thumb_w=196, base_thumb_h=110, footer_h=85
        )
        list_metrics = compute_list_row_metrics(self._zoom)

        for day, items in groups:
            if day is not None:
                self._content_box.append(self._build_group_header(day, len(items)))
            if self._view_mode == "list":
                list_box = Gtk.Box(
                    orientation=Gtk.Orientation.VERTICAL, spacing=list_metrics["list_spacing"]
                )
                for rec in items:
                    list_box.append(self._build_list_row(rec, list_metrics))
                self._content_box.append(list_box)
            else:
                flow = Gtk.FlowBox()
                flow.set_valign(Gtk.Align.START)
                flow.set_max_children_per_line(grid_metrics["max_per_line"])
                flow.set_min_children_per_line(1)
                flow.set_column_spacing(grid_metrics["spacing"])
                flow.set_row_spacing(grid_metrics["spacing"])
                flow.set_selection_mode(Gtk.SelectionMode.NONE)
                for rec in items:
                    flow.append(self._build_grid_card(rec, grid_metrics))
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

    def _build_grid_card(self, rec: CaptureRecord, metrics: dict[str, int]) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.set_size_request(metrics["card_w"], metrics["card_h"])
        card.add_css_class("card")
        card.set_margin_top(4)
        card.set_margin_bottom(4)
        card.set_margin_start(4)
        card.set_margin_end(4)

        preview_file = self._store.preview_path(rec.id)
        if preview_file.exists():
            pic = Gtk.Picture.new_for_filename(str(preview_file))
            pic.set_size_request(metrics["thumb_w"], metrics["thumb_h"])
            pic.set_can_shrink(True)
            open_btn = Gtk.Button()
            open_btn.add_css_class("flat")
            open_btn.set_child(pic)
        else:
            open_btn = Gtk.Button(
                label=tr("lib_video_badge") if rec.media_type == "video" else tr("lib_image_badge")
            )
            open_btn.set_size_request(metrics["thumb_w"], metrics["thumb_h"])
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

    def _build_list_row(self, rec: CaptureRecord, metrics: dict[str, int]) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=metrics["row_spacing"])
        row.add_css_class("card")
        row.add_css_class("library-list-row")

        preview_file = self._store.preview_path(rec.id)
        if preview_file.exists():
            pic = Gtk.Picture.new_for_filename(str(preview_file))
            pic.set_size_request(metrics["thumb_w"], metrics["thumb_h"])
            pic.set_can_shrink(True)
            thumb_btn = Gtk.Button()
            thumb_btn.add_css_class("flat")
            thumb_btn.set_child(pic)
        else:
            thumb_btn = Gtk.Button(label="🎥" if rec.media_type == "video" else "📷")
            thumb_btn.set_size_request(metrics["thumb_w"], metrics["thumb_h"])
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
