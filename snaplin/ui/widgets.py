"""Reusable GTK4 widget factories and shared UI patterns for SnapLin."""

from __future__ import annotations

from typing import Callable, Iterable, Optional, Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk

from snaplin.i18n import tr


def _apply_button_common(
    btn: Gtk.Button,
    *,
    label: Optional[str] = None,
    icon_name: Optional[str] = None,
    tooltip: Optional[str] = None,
    css_classes: Iterable[str] = (),
    sensitive: bool = True,
) -> None:
    if icon_name and label:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.set_halign(Gtk.Align.CENTER)
        box.append(Gtk.Image.new_from_icon_name(icon_name))
        box.append(Gtk.Label(label=label))
        btn.set_child(box)
    elif icon_name:
        btn.set_icon_name(icon_name)
    elif label is not None:
        btn.set_label(label)
    if tooltip:
        btn.set_tooltip_text(tooltip)
    for cls in css_classes:
        if cls:
            btn.add_css_class(cls)
    btn.set_sensitive(bool(sensitive))


def create_action_button(
    label: Optional[str] = None,
    *,
    icon_name: Optional[str] = None,
    tooltip: Optional[str] = None,
    css_classes: Iterable[str] = (),
    on_clicked: Optional[Callable[[Gtk.Button], None]] = None,
    sensitive: bool = True,
) -> Gtk.Button:
    """Create a standard SnapLin Gtk.Button with consistent styling, tooltip, and click handler."""
    btn = Gtk.Button()
    _apply_button_common(
        btn,
        label=label,
        icon_name=icon_name,
        tooltip=tooltip,
        css_classes=css_classes,
        sensitive=sensitive,
    )
    if on_clicked is not None:
        btn.connect("clicked", on_clicked)
    return btn


def create_toggle_button(
    label: Optional[str] = None,
    *,
    icon_name: Optional[str] = None,
    tooltip: Optional[str] = None,
    css_classes: Iterable[str] = (),
    group: Optional[Gtk.ToggleButton] = None,
    active: bool = False,
    on_toggled: Optional[Callable[[Gtk.ToggleButton], None]] = None,
    sensitive: bool = True,
) -> Gtk.ToggleButton:
    """Create a standard SnapLin Gtk.ToggleButton with optional group, active state, and handler."""
    btn = Gtk.ToggleButton()
    _apply_button_common(
        btn,
        label=label,
        icon_name=icon_name,
        tooltip=tooltip,
        css_classes=css_classes,
        sensitive=sensitive,
    )
    if group is not None:
        btn.set_group(group)
    btn.set_active(bool(active))
    if on_toggled is not None:
        btn.connect("toggled", on_toggled)
    return btn


def show_popover_menu(
    anchor: Gtk.Widget,
    items: Sequence[tuple[str, Callable[[], None], bool]],
    *,
    pointing_to: Optional[tuple[float, float]] = None,
    unparent_on_close: bool = True,
) -> Gtk.Popover:
    """Display a vertical Gtk.Popover menu anchored to a widget or canvas point."""
    pop = Gtk.Popover()
    pop.set_parent(anchor)
    if pointing_to is not None:
        rect = Gdk.Rectangle()
        rect.x = int(pointing_to[0])
        rect.y = int(pointing_to[1])
        rect.width = 1
        rect.height = 1
        pop.set_pointing_to(rect)

    menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    menu.set_margin_top(6)
    menu.set_margin_bottom(6)
    menu.set_margin_start(6)
    menu.set_margin_end(6)

    for label, callback, destructive in items:
        css = ("flat", "destructive-action") if destructive else ("flat",)

        def _make_handler(cb: Callable[[], None]):
            def _run(_btn: Gtk.Button) -> None:
                pop.popdown()
                cb()

            return _run

        menu.append(create_action_button(label, css_classes=css, on_clicked=_make_handler(callback)))

    pop.set_child(menu)
    if unparent_on_close:
        pop.connect("closed", lambda p: p.unparent())
    pop.popup()
    return pop


def build_media_filter_buttons(
    on_changed: Callable[[Optional[str]], None],
) -> tuple[Gtk.Box, list[Gtk.ToggleButton]]:
    """Build a linked All / Images / Videos toggle filter bar shared across library views."""
    media_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
    media_box.add_css_class("linked")
    buttons: list[Gtk.ToggleButton] = []
    first_tb: Optional[Gtk.ToggleButton] = None

    for label, mtype in (
        (tr("lib_filter_all"), None),
        (tr("lib_filter_images"), "image"),
        (tr("lib_filter_videos"), "video"),
    ):
        def _make_toggle(media_filter: Optional[str]):
            def _on_toggled(btn: Gtk.ToggleButton) -> None:
                if btn.get_active():
                    on_changed(media_filter)

            return _on_toggled

        tb = create_toggle_button(
            label,
            group=first_tb,
            active=(first_tb is None),
            on_toggled=_make_toggle(mtype),
        )
        if first_tb is None:
            first_tb = tb
        buttons.append(tb)
        media_box.append(tb)

    return media_box, buttons


MEDIA_ZOOM_LEVELS: tuple[float, ...] = (0.65, 0.80, 1.0, 1.25, 1.50, 1.85, 2.25)


def clamp_media_zoom(zoom: float) -> float:
    """Clamp media browser item zoom scale within supported OS-style bounds."""
    try:
        z = float(zoom)
    except (TypeError, ValueError):
        return 1.0
    return max(MEDIA_ZOOM_LEVELS[0], min(MEDIA_ZOOM_LEVELS[-1], z))


def step_media_zoom(current: float, direction: int) -> float:
    """Step media browser item zoom to the next discrete preset up (>0) or down (<0)."""
    cur = clamp_media_zoom(current)
    if direction > 0:
        for lvl in MEDIA_ZOOM_LEVELS:
            if lvl > cur + 1e-4:
                return lvl
        return MEDIA_ZOOM_LEVELS[-1]
    if direction < 0:
        for lvl in reversed(MEDIA_ZOOM_LEVELS):
            if lvl < cur - 1e-4:
                return lvl
        return MEDIA_ZOOM_LEVELS[0]
    return cur


def format_media_zoom_pct(zoom: float) -> str:
    """Format a media item zoom scale as a clean integer percentage string."""
    return f"{int(round(clamp_media_zoom(zoom) * 100))}%"


def compute_grid_card_metrics(
    zoom: float,
    *,
    base_card_w: int = 216,
    base_thumb_w: int = 196,
    base_thumb_h: int = 110,
    footer_h: int = 86,
) -> dict[str, int]:
    """Compute scaled grid card & thumbnail dimensions for Library / Imported views."""
    z = clamp_media_zoom(zoom)
    thumb_w = max(96, int(round(base_thumb_w * z)))
    thumb_h = max(56, int(round(base_thumb_h * z)))
    pad_w = max(12, base_card_w - base_thumb_w)
    card_w = thumb_w + pad_w
    card_h = thumb_h + max(72, int(round(footer_h * (0.85 + 0.15 * z))))
    spacing = max(8, min(20, int(round(12 * z))))
    max_per_line = max(2, min(12, int(round(6.5 / z))))
    return {
        "card_w": card_w,
        "card_h": card_h,
        "thumb_w": thumb_w,
        "thumb_h": thumb_h,
        "spacing": spacing,
        "max_per_line": max_per_line,
    }


def compute_list_row_metrics(zoom: float) -> dict[str, int]:
    """Compute scaled list row thumbnail & spacing dimensions for Library / Imported views."""
    z = clamp_media_zoom(zoom)
    thumb_w = max(48, int(round(88 * z)))
    thumb_h = max(30, int(round(52 * z)))
    row_spacing = max(8, min(18, int(round(12 * z))))
    list_spacing = max(4, min(12, int(round(6 * z))))
    return {
        "thumb_w": thumb_w,
        "thumb_h": thumb_h,
        "row_spacing": row_spacing,
        "list_spacing": list_spacing,
    }


def build_view_mode_buttons(
    initial_mode: str,
    on_changed: Callable[[str], None],
) -> tuple[Gtk.Box, Gtk.ToggleButton, Gtk.ToggleButton]:
    """Build a linked Grid / List toggle button group shared by Library and Imported views."""
    mode = "list" if initial_mode == "list" else "grid"
    view_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
    view_box.add_css_class("linked")

    def _make_handler(target: str):
        def _on_toggled(btn: Gtk.ToggleButton) -> None:
            if btn.get_active():
                on_changed(target)

        return _on_toggled

    btn_grid = create_toggle_button(
        icon_name="view-grid-symbolic",
        tooltip=tr("lib_view_grid_tooltip"),
        active=(mode == "grid"),
        on_toggled=_make_handler("grid"),
    )
    btn_list = create_toggle_button(
        icon_name="view-list-symbolic",
        tooltip=tr("lib_view_list_tooltip"),
        group=btn_grid,
        active=(mode == "list"),
        on_toggled=_make_handler("list"),
    )
    view_box.append(btn_grid)
    view_box.append(btn_list)
    return view_box, btn_grid, btn_list


def build_item_zoom_controls(
    initial_zoom: float,
    on_zoom_out: Callable[[], None],
    on_zoom_reset: Callable[[], None],
    on_zoom_in: Callable[[], None],
) -> tuple[Gtk.Box, Gtk.Button, Gtk.Button, Gtk.Button]:
    """Build a linked (− / 100% / +) item-size zoom bar shared by Library and Imported views."""
    zoom_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
    zoom_box.add_css_class("linked")

    btn_out = create_action_button(
        icon_name="zoom-out-symbolic",
        tooltip=tr("lib_zoom_out_tooltip"),
        on_clicked=lambda _b: on_zoom_out(),
    )
    btn_reset = create_action_button(
        format_media_zoom_pct(initial_zoom),
        tooltip=tr("lib_zoom_reset_tooltip"),
        on_clicked=lambda _b: on_zoom_reset(),
    )
    btn_in = create_action_button(
        icon_name="zoom-in-symbolic",
        tooltip=tr("lib_zoom_in_tooltip"),
        on_clicked=lambda _b: on_zoom_in(),
    )
    zoom_box.append(btn_out)
    zoom_box.append(btn_reset)
    zoom_box.append(btn_in)
    return zoom_box, btn_out, btn_reset, btn_in


def attach_ctrl_scroll_zoom(
    widget: Gtk.Widget,
    on_step: Callable[[int], None],
) -> Gtk.EventControllerScroll:
    """Attach a CAPTURE-phase Ctrl+Scroll controller to zoom item sizes like OS file folders."""
    ctrl = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
    ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

    def _on_scroll(c: Gtk.EventControllerScroll, _dx: float, dy: float) -> bool:
        state = c.get_current_event_state()
        if not (state & Gdk.ModifierType.CONTROL_MASK):
            return False
        if dy < 0.0:
            on_step(1)
            return True
        if dy > 0.0:
            on_step(-1)
            return True
        return False

    ctrl.connect("scroll", _on_scroll)
    widget.add_controller(ctrl)
    return ctrl
