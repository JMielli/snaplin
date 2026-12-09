---
name: snaplin-tdd-testing
description: >-
  Guides Test-Driven Development (Red-Green-Refactor) and automated unittest
  generation for SnapLin. Use when implementing new features, fixing bugs, or
  writing tests in tests/.
---

# SnapLin TDD & Automated Testing

SnapLin uses Python's standard `unittest` framework (`python3 -m unittest discover -s tests -v`).

## 1. TDD Workflow (Red -> Green -> Refactor)
1. **Red**: Write or update a failing test in `tests/test_*.py` specifying the exact contract and edge cases before (or alongside) production code.
2. **Green**: Implement the minimal clean production code to pass the test.
3. **Refactor**: Extract duplicated logic into `snaplin/system.py` or `snaplin/ui/widgets.py` and re-run the full suite.

## 2. Test Organization & Isolation
Match existing test modules by domain:
- `tests/test_library_store.py`: SQLite schema migrations, CRUD, search, ASCII naming, imported files.
- `tests/test_video_editor.py`: timeline math, coordinate transforms, GStreamer playback/preroll, FFmpeg trim/cut/compression/annotated rendering.
- `tests/test_settings_branding_i18n.py`: `AppConfig`, shortcuts, atomic saves, `pt_BR`/`en_US` parity, CSS checks.
- `tests/test_capture_state_machine.py`: capture FSM, multi-monitor, portal/X11 backends.
- `tests/test_recording_hud_and_shortcuts.py`: HUD edge docking, live mic mute, recording shortcut dispatch.
- `tests/test_security_fixes.py`: temp file safety, `-protocol_whitelist file`, permissions, escaping.

Rules for test isolation:
- Always use `tempfile.TemporaryDirectory()` for files, `LibraryStore`, and `AppConfig` paths.
- Reset `set_language("pt_BR")` in `tearDown()` whenever a test switches language.
- Never alter production code solely to satisfy a test; fix the real root cause or contract.

## 3. Headless & Environment Constraints
- **GStreamer test pipelines**: Do NOT hardcode `h264parse` in `videotestsrc` test pipelines because it may not be installed; use `x264enc tune=zerolatency speed-preset=veryfast key-int-max=30 bitrate=2000 ! video/x-h264,profile=constrained-baseline ! queue ! mux.` (and `avenc_aac ! aacparse` for audio).
- **UI logic**: Test pure functions (`choose_ruler_step`, `compute_hud_orientation`, `next_copy_name`, `widget_to_video_coords`) directly without requiring an active display server.
- **Security invariants**: Never weaken `-protocol_whitelist file`, `0o600`/`0o700` file permissions, or `location` property binding.

## 4. Verification Command
Run the complete suite after every logical milestone and before finishing:
```bash
python3 -m unittest discover -s tests -v
```
