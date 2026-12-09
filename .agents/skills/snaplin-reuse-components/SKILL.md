---
name: snaplin-reuse-components
description: >-
  Enforces component and utility reuse across SnapLin UI, models, storage, and
  media modules. Use when building new views, dialogs, file operations, naming
  logic, or geometry helpers in SnapLin.
---

# SnapLin Component & Function Reuse

Avoid duplicating GTK4 UI builders, file naming logic, rendering, or geometry math across modules.

## 1. Search Before Create
Before implementing a helper or widget pattern, check SnapLin's shared modules:
- **UI Factories & Menus** (`snaplin/ui/widgets.py`):
  - `create_action_button`, `create_toggle_button`
  - `show_popover_menu` (used by tray thumbnails, image canvas, video stage)
  - `build_media_filter_buttons` (shared by `LibraryView` and `ImportedFilesView`)
- **Naming & Filesystem Integration** (`snaplin/system.py`):
  - `sanitize_ascii_filename`, `copy_suffix_word`, `strip_copy_suffix`, `next_copy_name`
  - `default_capture_title`, `unique_capture_filepath`
  - `save_image_to_captures_dir`, `save_video_to_captures_dir`
- **Persistence** (`snaplin/library/store.py`):
  - `LibraryStore` (`insert_image`, `insert_video`, `save_video_scene`, `load_video_scene`, `import_file`, `import_folder`, `sort_records`, `group_records_by_date`)
- **Vector Rendering** (`snaplin/editor/renderer.py`):
  - `draw_annotation`, `render_scene_to_surface`, `render_scene_to_pil`, `render_annotations_overlay_to_surface`, `render_annotations_overlay_to_pil`
- **Media & Geometry** (`snaplin/video/recorder.py`, `snaplin/capture/window_pos.py`, `snaplin/capture/hotkeys.py`):
  - `probe_video_info`, `trim_video`, `cut_video_segment`, `compress_video`, `render_annotated_video`, `export_video_to_gif`
  - `get_window_position`, `get_window_geometry`, `compute_hud_orientation`
  - `normalize_hotkey`, `parse_hotkey`, `gdk_key_to_hotkey_spec`

## 2. Rule of Two (When to Extract)
Extract a shared helper immediately if the same pattern appears in two places:
1. GTK popover context menus -> use `show_popover_menu`.
2. Media type filter bars (All / Images / Videos) -> use `build_media_filter_buttons`.
3. Filename sanitization or `_copiaN` / `_copyN` suffix generation -> always use `snaplin/system.py`.
4. `Gtk.FileChooserNative` lifetime handling -> always keep a strong Python reference (`self._active_chooser = chooser`) until its `response` callback fires.

## 3. Keep Pure Logic Separate from GTK Widgets
Place math, coordinate transforms (`widget_to_scene_coords`, `widget_to_video_coords`), naming rules, timeline clamping, and edge-docking calculations (`compute_hud_orientation`) in top-level pure functions so they can be reused across UI components and tested headless without launching a display server.
