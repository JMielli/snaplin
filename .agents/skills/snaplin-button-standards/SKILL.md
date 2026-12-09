---
name: snaplin-button-standards
description: >-
  Governs creating and modifying GTK4/Adwaita buttons and actions in SnapLin.
  Use when adding new buttons, toolbar toggles, popover menus, or action triggers
  in any SnapLin UI module.
---

# SnapLin Button Standards

Follow these rules whenever adding or editing buttons in `snaplin/ui/`.

## 1. Mandatory Pre-Check (Prevent Toolbar Bloat)
Before adding a new `Gtk.Button` or `Gtk.ToggleButton`:
1. Search existing toolbars, `HeaderBar`, and `Popover` menus in `snaplin/ui/editor_window.py`, `snaplin/ui/video_editor_widget.py`, `snaplin/ui/capture_window.py`, `snaplin/ui/library_view.py`, and `snaplin/ui/imported_view.py`.
2. Reuse an existing action or place secondary/contextual actions inside a `show_popover_menu(...)` context menu instead of crowding primary toolbars.

## 2. Use Shared Button Factories
Always construct buttons with helpers from `snaplin/ui/widgets.py` instead of repeating boilerplate:
- `create_action_button(label=..., icon_name=..., tooltip=..., css_classes=..., on_clicked=..., sensitive=...)`
- `create_toggle_button(label=..., icon_name=..., tooltip=..., css_classes=..., group=..., active=..., on_toggled=...)`
- `show_popover_menu(anchor, items, pointing_to=...)`

## 3. Visual Hierarchy & CSS Classes
Match GTK4/Adwaita semantics from `snaplin/ui/style.css`:
- Primary / commit CTA: `suggested-action` (e.g., Copy, Apply Effects, Save MP4).
- Irreversible / recording CTA: `destructive-action` (e.g., Delete, Stop, New Capture).
- Secondary toolbar / inline card actions: `flat`.
- Editor tool buttons: `.tool-btn` inside linked or horizontal boxes.
- Mutually exclusive options (view mode, media filter, tabs): linked `Gtk.Box` (`.linked`) with grouped `Gtk.ToggleButton`s.

## 4. Accessibility, i18n, and Keyboard Behavior
- **i18n required**: Every visible label and tooltip MUST use `tr("...")` with matching keys in **both** `pt_BR` and `en_US` inside `snaplin/i18n.py`.
- **Tooltips required**: Every icon-only or compact button MUST have `set_tooltip_text(...)` (include keyboard shortcut hints like `(Ctrl+Z)` or `(Del)` when applicable).
- **Async state**: Disable buttons (`set_sensitive(False)`) while background FFmpeg/GStreamer/export threads run, and re-enable cleanly in both success and failure `GLib.idle_add` callbacks.
- **Spacebar safety**: Never rely on focused button activation for `Space` in the video editor; `EditorWindow._on_window_key_pressed` captures `Space` for Play/Pause when a video is active.

## 5. Verification Checklist
- [ ] Button uses `snaplin/ui/widgets.py` factory (`create_action_button` / `create_toggle_button`).
- [ ] All `tr(...)` keys exist in both `pt_BR` and `en_US`.
- [ ] Run `python3 -m unittest tests/test_settings_branding_i18n.py -v` to verify i18n key parity.
