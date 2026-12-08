"""SnapLin Exports & Compression Queue View with themed animated loading spinner."""

from __future__ import annotations

import math
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import cairo
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk, Pango

from snaplin.export.still import copy_file_to_clipboard
from snaplin.i18n import tr
from snaplin.video.recorder import format_file_size


@dataclass
class ExportJob:
    """Tracks an export or video compression task for the Exportações tab."""

    job_id: int
    title: str
    output_path: Path
    kind: str  # "mp4" | "gif" | "image"
    preset_label: str
    status: str = "running"  # "running" | "done" | "error"
    orig_bytes: int = 0
    final_bytes: int = 0
    started_unix: float = 0.0
    finished_unix: float = 0.0
    error_message: str = ""


class ExportJobStore:
    """In-memory job tracker preserving export history across UI rebuilds."""

    def __init__(self) -> None:
        self._jobs: list[ExportJob] = []
        self._next_id: int = 1

    def start_job(
        self,
        title: str,
        output_path: Path,
        kind: str,
        preset_label: str,
        orig_bytes: int = 0,
    ) -> ExportJob:
        job = ExportJob(
            job_id=self._next_id,
            title=title,
            output_path=Path(output_path),
            kind=kind,
            preset_label=preset_label,
            status="running",
            orig_bytes=max(0, int(orig_bytes)),
            started_unix=time.time(),
        )
        self._next_id += 1
        self._jobs.insert(0, job)
        return job

    def complete_job(
        self,
        job_id: int,
        *,
        output_path: Optional[Path] = None,
        final_bytes: int = 0,
    ) -> Optional[ExportJob]:
        for job in self._jobs:
            if job.job_id == job_id:
                if output_path is not None:
                    job.output_path = Path(output_path)
                job.status = "done"
                job.final_bytes = max(0, int(final_bytes))
                job.finished_unix = time.time()
                return job
        return None

    def fail_job(self, job_id: int, error_message: str) -> Optional[ExportJob]:
        for job in self._jobs:
            if job.job_id == job_id:
                job.status = "error"
                job.error_message = str(error_message)
                job.finished_unix = time.time()
                return job
        return None

    def clear_finished(self) -> int:
        before = len(self._jobs)
        self._jobs = [j for j in self._jobs if j.status == "running"]
        return before - len(self._jobs)

    def list_jobs(self) -> list[ExportJob]:
        return list(self._jobs)

    def active_count(self) -> int:
        return sum(1 for j in self._jobs if j.status == "running")

    def has_active_jobs(self) -> bool:
        return any(j.status == "running" for j in self._jobs)


class SnapLinSpinner(Gtk.DrawingArea):
    """Animated circular loading indicator styled in SnapLin's coral-orange to cyan gradient."""

    def __init__(self, size: int = 16) -> None:
        super().__init__()
        self._size = max(12, int(size))
        self._angle = 0.0
        self._spinning = False
        self._timer_id = 0
        self.set_content_width(self._size)
        self.set_content_height(self._size)
        self.set_valign(Gtk.Align.CENTER)
        self.set_draw_func(self._on_draw)
        self.connect("unrealize", lambda _w: self._stop_timer())

    def set_spinning(self, active: bool) -> None:
        active = bool(active)
        if active == self._spinning:
            return
        self._spinning = active
        if active:
            self._start_timer()
        else:
            self._stop_timer()
        self.queue_draw()

    def _start_timer(self) -> None:
        if self._timer_id == 0:
            self._timer_id = GLib.timeout_add(33, self._tick)

    def _stop_timer(self) -> None:
        if self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = 0

    def _tick(self) -> bool:
        if not self._spinning:
            self._timer_id = 0
            return False
        self._angle = (self._angle + 0.24) % math.tau
        self.queue_draw()
        return True

    def _on_draw(self, _area, cr: cairo.Context, width: int, height: int) -> None:
        cx = width / 2.0
        cy = height / 2.0
        radius = max(3.0, (min(width, height) / 2.0) - 2.2)
        stroke_w = max(2.2, min(width, height) * 0.17)

        # Subtle background track
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_width(stroke_w)
        cr.set_source_rgba(0.13, 0.83, 0.93, 0.20)
        cr.arc(cx, cy, radius, 0, math.tau)
        cr.stroke()

        # Brand gradient sweeping arc (#f04438 -> #ff8a00 -> #22d3ee)
        pat = cairo.LinearGradient(0, 0, width, height)
        pat.add_color_stop_rgba(0.0, 0.94, 0.27, 0.22, 1.0)
        pat.add_color_stop_rgba(0.5, 1.00, 0.54, 0.00, 1.0)
        pat.add_color_stop_rgba(1.0, 0.13, 0.83, 0.93, 1.0)
        cr.set_source(pat)
        cr.arc(cx, cy, radius, self._angle, self._angle + math.pi * 1.35)
        cr.stroke()


class ExportsView(Gtk.Box):
    """View displaying running and completed export/compression jobs."""

    def __init__(
        self,
        store: ExportJobStore,
        on_toast: Callable[[str], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.set_margin_top(14)
        self.set_margin_bottom(14)
        self.set_margin_start(18)
        self.set_margin_end(18)
        self._store = store
        self._on_toast = on_toast
        self._pulse_bars: list[Gtk.ProgressBar] = []
        self._pulse_timer_id: int = 0

        self.connect("unrealize", lambda _w: self._stop_pulse_timer())

        # Header row
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        title_lbl = Gtk.Label(label=tr("exports_title"), xalign=0)
        title_lbl.add_css_class("title-3")
        header.append(title_lbl)

        self._active_badge = Gtk.Label(label="")
        self._active_badge.add_css_class("library-group-count")
        self._active_badge.set_valign(Gtk.Align.CENTER)
        self._active_badge.set_visible(False)
        header.append(self._active_badge)

        spacer = Gtk.Box(hexpand=True)
        header.append(spacer)

        self._btn_clear = Gtk.Button(label=tr("exports_clear_done"))
        self._btn_clear.connect("clicked", self._on_clear_clicked)
        header.append(self._btn_clear)
        self.append(header)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)

        self._list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        scroll.set_child(self._list_box)
        self.append(scroll)

        self.refresh()

    def _stop_pulse_timer(self) -> None:
        if self._pulse_timer_id:
            GLib.source_remove(self._pulse_timer_id)
            self._pulse_timer_id = 0

    def _ensure_pulse_timer(self) -> None:
        if self._pulse_bars and self._pulse_timer_id == 0:
            self._pulse_timer_id = GLib.timeout_add(90, self._on_pulse_tick)
        elif not self._pulse_bars:
            self._stop_pulse_timer()

    def _on_pulse_tick(self) -> bool:
        if not self._pulse_bars:
            self._pulse_timer_id = 0
            return False
        for pb in self._pulse_bars:
            pb.pulse()
        return True

    def _on_clear_clicked(self, _btn) -> None:
        self._store.clear_finished()
        self.refresh()

    def refresh(self) -> None:
        self._pulse_bars.clear()
        while (ch := self._list_box.get_first_child()) is not None:
            self._list_box.remove(ch)

        jobs = self._store.list_jobs()
        active = self._store.active_count()
        self._active_badge.set_text(tr("exports_active_badge", count=active))
        self._active_badge.set_visible(active > 0)
        self._btn_clear.set_sensitive(any(j.status != "running" for j in jobs))

        if not jobs:
            empty = Gtk.Label(label=tr("exports_empty"), wrap=True, xalign=0.5)
            empty.add_css_class("dim-label")
            empty.set_margin_top(48)
            empty.set_justify(Gtk.Justification.CENTER)
            self._list_box.append(empty)
            self._ensure_pulse_timer()
            return

        for job in jobs:
            self._list_box.append(self._build_job_card(job))

        self._ensure_pulse_timer()

    def _build_job_card(self, job: ExportJob) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("exports-job-card")
        if job.status == "running":
            card.add_css_class("exports-job-card-running")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        if job.status == "running":
            sp = SnapLinSpinner(size=20)
            sp.set_spinning(True)
            top.append(sp)
        elif job.status == "done":
            icon_lbl = Gtk.Label(label="✅")
            top.append(icon_lbl)
        else:
            icon_lbl = Gtk.Label(label="⚠️")
            top.append(icon_lbl)

        title_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_col.set_hexpand(True)
        name_lbl = Gtk.Label(label=f"{job.output_path.name}  —  {job.title}", xalign=0)
        name_lbl.add_css_class("heading")
        name_lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        sub_lbl = Gtk.Label(label=f"{job.kind.upper()} • {job.preset_label}", xalign=0)
        sub_lbl.add_css_class("caption")
        sub_lbl.add_css_class("dim-label")
        title_col.append(name_lbl)
        title_col.append(sub_lbl)
        top.append(title_col)

        if job.status == "running":
            st_lbl = Gtk.Label(label=tr("exports_status_running"))
            st_lbl.add_css_class("snaplin-splash-status")
            top.append(st_lbl)
        elif job.status == "done":
            size_txt = self._format_result_size(job)
            st_lbl = Gtk.Label(label=f"{tr('exports_status_done')}  •  {size_txt}")
            st_lbl.add_css_class("caption")
            top.append(st_lbl)
        else:
            st_lbl = Gtk.Label(label=tr("exports_status_error", error=job.error_message))
            st_lbl.add_css_class("error")
            st_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            top.append(st_lbl)

        card.append(top)

        if job.status == "running":
            pb = Gtk.ProgressBar()
            pb.add_css_class("snaplin-progress")
            pb.set_pulse_step(0.12)
            pb.pulse()
            self._pulse_bars.append(pb)
            card.append(pb)
        elif job.status == "done":
            actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            path_lbl = Gtk.Label(label=str(job.output_path), xalign=0, hexpand=True)
            path_lbl.add_css_class("caption")
            path_lbl.add_css_class("dim-label")
            path_lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            actions.append(path_lbl)

            if job.output_path.exists():
                btn_copy = Gtk.Button(label=tr("exports_btn_copy_file"))
                btn_copy.connect("clicked", self._copy_exported_file, job.output_path)
                actions.append(btn_copy)

            btn_dir = Gtk.Button(label=tr("exports_btn_open_folder"))
            btn_dir.connect("clicked", self._open_output_folder, job.output_path)
            actions.append(btn_dir)
            card.append(actions)

        return card

    @staticmethod
    def _format_result_size(job: ExportJob) -> str:
        if job.orig_bytes > 0 and 0 < job.final_bytes < job.orig_bytes:
            pct = int(round((1.0 - (job.final_bytes / job.orig_bytes)) * 100))
            return f"{format_file_size(job.orig_bytes)} → {format_file_size(job.final_bytes)} (-{pct}%)"
        if job.final_bytes > 0:
            return format_file_size(job.final_bytes)
        return "—"

    def _copy_exported_file(self, _btn, path: Path) -> None:
        if copy_file_to_clipboard(path):
            self._on_toast(tr("exports_copied_toast", name=path.name))
        else:
            self._on_toast(tr("vid_clipboard_unavailable"))

    @staticmethod
    def _open_output_folder(_btn, path: Path) -> None:
        target = path.parent if path.parent.exists() else Path.home()
        subprocess.Popen(["xdg-open", str(target)])
