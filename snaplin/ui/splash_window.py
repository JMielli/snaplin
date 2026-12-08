"""SnapLin branded splash / loading window shown during startup."""

from __future__ import annotations

from typing import Callable, Optional

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk

from snaplin.branding import create_brand_icon_widget
from snaplin.i18n import tr


class SplashWindow(Gtk.Window):
    """Frameless branded loading card with the SnapLin SVG mark and animated brand progress bar."""

    def __init__(self, *, app: Optional[Gtk.Application] = None) -> None:
        super().__init__(title=tr("splash_title"))
        if app is not None:
            self.set_application(app)
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_default_size(380, 240)

        self._pulse_id: int = 0
        self._closed = False

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("snaplin-splash-card")
        card.set_halign(Gtk.Align.FILL)
        card.set_valign(Gtk.Align.FILL)

        logo = create_brand_icon_widget(76)
        logo.set_halign(Gtk.Align.CENTER)
        card.append(logo)

        title = Gtk.Label(label=tr("app_name"))
        title.add_css_class("snaplin-splash-title")
        card.append(title)

        tagline = Gtk.Label(label=tr("brand_tagline"), wrap=True)
        tagline.set_justify(Gtk.Justification.CENTER)
        tagline.add_css_class("snaplin-splash-tagline")
        card.append(tagline)

        self._progress = Gtk.ProgressBar()
        self._progress.add_css_class("snaplin-progress")
        self._progress.set_fraction(0.08)
        self._progress.set_margin_top(6)
        card.append(self._progress)

        self._status = Gtk.Label(label=tr("splash_loading_config"))
        self._status.add_css_class("snaplin-splash-status")
        card.append(self._status)

        self.set_child(card)
        self.connect("close-request", self._on_close_request)

    def _on_close_request(self, _win) -> bool:
        self._stop_pulse()
        self._closed = True
        return False

    def _stop_pulse(self) -> None:
        if self._pulse_id:
            GLib.source_remove(self._pulse_id)
            self._pulse_id = 0

    def set_progress(self, fraction: float, status_text: str) -> None:
        if self._closed:
            return
        self._stop_pulse()
        self._progress.set_fraction(max(0.0, min(1.0, float(fraction))))
        self._status.set_text(status_text)

    def start_indeterminate_pulse(self, status_text: Optional[str] = None) -> None:
        if self._closed:
            return
        if status_text:
            self._status.set_text(status_text)
        if not self._pulse_id:
            self._pulse_id = GLib.timeout_add(65, self._on_pulse_tick)

    def _on_pulse_tick(self) -> bool:
        if self._closed:
            self._pulse_id = 0
            return False
        self._progress.pulse()
        return True

    def finish_and_close(self, delay_ms: int, on_closed: Callable[[], None]) -> None:
        if self._closed:
            on_closed()
            return
        self._stop_pulse()
        self._progress.set_fraction(1.0)

        def _do_close() -> bool:
            if not self._closed:
                self._closed = True
                self.set_visible(False)
                self.close()
            on_closed()
            return False

        GLib.timeout_add(max(80, int(delay_ms)), _do_close)
