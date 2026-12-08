"""Long-page (auto-scroll) capture & robust vertical strip stitching."""

from __future__ import annotations

import ctypes
import time
from ctypes import c_char_p, c_int, c_uint, c_ulong, c_void_p
from typing import Callable, Optional

from PIL import Image

from snaplin.models.frame import CaptureFrame, Rect


def _row_signatures(img: Image.Image, x_margin_ratio: float = 0.08) -> list[bytes]:
    """Compute compact horizontal-sampled grayscale row signatures ignoring side scrollbars."""
    gray = img.convert("L")
    w, h = gray.size
    mx = int(w * x_margin_ratio)
    x1 = min(w - 1, mx)
    x2 = max(x1 + 1, w - mx)
    cropped = gray.crop((x1, 0, x2, h))
    sw = min(96, cropped.width)
    if sw < cropped.width:
        cropped = cropped.resize((sw, h), Image.Resampling.BILINEAR)
    raw = cropped.tobytes()
    return [raw[y * sw : (y + 1) * sw] for y in range(h)]


def _row_diff(a: bytes, b: bytes) -> int:
    return sum(abs(x - y) for x, y in zip(a, b))


def _band_texture_score(rows: list[bytes]) -> float:
    """Measure combined horizontal + vertical pixel variation so flat solid-color strips are rejected."""
    if not rows:
        return 0.0
    score = 0
    for idx, row in enumerate(rows):
        for i in range(1, len(row)):
            score += abs(row[i] - row[i - 1])
        if idx > 0:
            score += _row_diff(row, rows[idx - 1])
    return score / max(1, len(rows) * len(rows[0]))


def _detect_static_margins(sig_a: list[bytes], sig_b: list[bytes]) -> tuple[int, int]:
    """Detect sticky top header / bottom footer rows that remained identical between frames."""
    n = len(sig_a)
    row_len = len(sig_a[0])
    max_margin = n // 4

    top = 0
    while top < max_margin and (_row_diff(sig_a[top], sig_b[top]) / row_len) < 0.8:
        top += 1

    bot = 0
    while bot < max_margin and (_row_diff(sig_a[n - 1 - bot], sig_b[n - 1 - bot]) / row_len) < 0.8:
        bot += 1

    # Only treat as sticky margin if there is actual motion inside the middle
    if top + bot >= n // 2:
        return (0, 0)
    return (top, bot)


def estimate_vertical_shift(
    prev_img: Image.Image,
    next_img: Image.Image,
    *,
    header_ignore: int = 0,
    footer_ignore: int = 0,
    min_overlap: int = 24,
) -> Optional[int]:
    """Estimate downward scroll shift (in pixels) between prev_img and next_img.

    Returns:
      - 0 if images did not scroll (reached end of page or non-scrollable window)
      - positive int `dy` if next_img moved down by `dy` pixels relative to prev_img
      - None if no reliable textured overlap was found
    """
    if prev_img.size != next_img.size:
        return None
    w, h = prev_img.size
    full_a = _row_signatures(prev_img)
    full_b = _row_signatures(next_img)
    row_len = len(full_a[0])

    # 1. Robust unchanged-frame check (75th percentile row error ignores blinking carets/clocks)
    row_errs = sorted(_row_diff(full_a[i], full_b[i]) / row_len for i in range(0, h, max(1, h // 64)))
    p75_zero = row_errs[int(len(row_errs) * 0.75)]
    mean_zero = sum(row_errs) / max(1, len(row_errs))
    if p75_zero < 1.2 or mean_zero < 1.0:
        return 0

    # Auto-skip sticky browser headers/footers when caller didn't specify explicit margins
    auto_top, auto_bot = _detect_static_margins(full_a, full_b)
    top = max(header_ignore, auto_top)
    bot = h - max(footer_ignore, auto_bot)
    usable_h = bot - top
    if usable_h < min_overlap + 16:
        top = max(0, header_ignore)
        bot = h - max(0, footer_ignore)
        usable_h = bot - top
    if usable_h < min_overlap + 8:
        return None

    sig_a = full_a[top:bot]
    sig_b = full_b[top:bot]
    n = len(sig_a)

    # 2. Pick the lowest sufficiently textured template band in prev_img
    #    (avoids false matches on blank margins while maximizing detectable downward shift!)
    band_h = min(40, max(16, usable_h // 5))
    best_tpl_start = n - band_h
    best_tex = -1.0
    search_lo = max(0, n // 3)
    for cand_start in range(n - band_h, search_lo - 1, -max(4, band_h // 4)):
        tex = _band_texture_score(sig_a[cand_start : cand_start + band_h])
        if tex > best_tex:
            best_tex = tex
            best_tpl_start = cand_start
        if tex >= 3.0:
            break

    # If the entire scrollable content is flat/featureless, refuse to guess a bogus shift
    if best_tex < 2.0:
        return 0

    template = sig_a[best_tpl_start : best_tpl_start + band_h]

    # 3. Search for downward shift dy > 0 where template appears higher up in sig_b
    best_shift: Optional[int] = None
    best_score = float("inf")
    for y_b in range(0, best_tpl_start):
        dy = best_tpl_start - y_b
        if dy < 4 or (n - dy) < min_overlap:
            continue
        err = 0
        steps = 0
        for k in range(0, band_h, 2):
            err += _row_diff(template[k], sig_b[y_b + k])
            steps += 1
        avg_err = err / (steps * row_len)
        if avg_err < best_score:
            best_score = avg_err
            best_shift = dy

    if best_shift is None or best_score > 12.0:
        return None

    # 4. Full-overlap verification & strictly better than zero-shift
    overlap = n - best_shift
    check_step = max(1, overlap // 24)
    verify_err = 0
    verify_cnt = 0
    for i in range(0, overlap, check_step):
        verify_err += _row_diff(sig_a[best_shift + i], sig_b[i])
        verify_cnt += 1
    verify_avg = verify_err / max(1, verify_cnt * row_len)
    if verify_avg > 14.0 or verify_avg >= mean_zero * 0.85:
        return None

    return best_shift


def stitch_vertical_frames(
    frames: list[CaptureFrame],
    *,
    header_ignore: int = 0,
    footer_ignore: int = 0,
) -> CaptureFrame:
    """Stitch a sequence of overlapping vertical scroll frames into one continuous CaptureFrame.

    Never duplicates an unmoved or unmatchable window: frames with shift <= 0 or None are skipped.
    """
    if not frames:
        raise ValueError("At least one frame is required for stitching.")
    if len(frames) == 1:
        return frames[0]

    pils = [f.to_pil() for f in frames]
    w, h = pils[0].size
    placements: list[tuple[Image.Image, int]] = [(pils[0], 0)]
    total_h = h

    for nxt in pils[1:]:
        prev = placements[-1][0]
        dy = estimate_vertical_shift(
            prev, nxt, header_ignore=header_ignore, footer_ignore=footer_ignore
        )
        # Never blindly append dy = h on unmatchable frames (prevents duplicating windows!)
        if dy is None or dy <= 0:
            continue
        placements.append((nxt, total_h - (h - dy)))
        total_h += dy

    if len(placements) == 1:
        return frames[0]

    canvas = Image.new("RGBA", (w, total_h), (255, 255, 255, 255))
    canvas.paste(placements[0][0], (0, 0))
    cur_bottom = h - footer_ignore
    for img, y_pos in placements[1:]:
        src_top = max(header_ignore, cur_bottom - y_pos)
        if src_top < h:
            strip = img.crop((0, src_top, w, h))
            canvas.paste(strip, (0, y_pos + src_top))
            cur_bottom = max(cur_bottom, y_pos + h - footer_ignore)

    return CaptureFrame.from_pil(
        canvas,
        scale_factor=frames[0].scale_factor,
        source_kind="scrolling",
        metadata={"stitched_frames": len(placements)},
    )


class X11AutoScroller:
    """Sends synthetic mouse-wheel-down events via libXtst to capture a long scrolling page on X11."""

    def __init__(self) -> None:
        self._x11 = ctypes.CDLL("libX11.so.6")
        self._xtst = ctypes.CDLL("libXtst.so.6")
        self._x11.XOpenDisplay.argtypes = [c_char_p]
        self._x11.XOpenDisplay.restype = c_void_p
        self._x11.XCloseDisplay.argtypes = [c_void_p]
        self._x11.XFlush.argtypes = [c_void_p]
        self._xtst.XTestFakeMotionEvent.argtypes = [c_void_p, c_int, c_int, c_int, c_ulong]
        self._xtst.XTestFakeButtonEvent.argtypes = [c_void_p, c_uint, c_int, c_ulong]

    def scroll_down_at(self, x: int, y: int, clicks: int = 5) -> None:
        dpy = self._x11.XOpenDisplay(None)
        if not dpy:
            raise RuntimeError("Could not open X11 display for auto-scroll.")
        try:
            self._xtst.XTestFakeMotionEvent(dpy, -1, int(x), int(y), 0)
            self._x11.XFlush(dpy)
            for _ in range(clicks):
                self._xtst.XTestFakeButtonEvent(dpy, 5, 1, 0)  # Button5 press (wheel down)
                self._xtst.XTestFakeButtonEvent(dpy, 5, 0, 0)  # Button5 release
                self._x11.XFlush(dpy)
                time.sleep(0.02)
        finally:
            self._x11.XCloseDisplay(dpy)

    def capture_scrolling_region(
        self,
        backend,
        rect: Rect,
        *,
        max_steps: int = 18,
        scroll_clicks: int = 5,
        settle_sec: float = 0.28,
        on_progress: Optional[Callable[[int, int], None]] = None,
    ) -> CaptureFrame:
        frames: list[CaptureFrame] = []
        cx = rect.x + rect.width // 2
        cy = rect.y + rect.height // 2
        stalled = 0

        for step in range(max_steps):
            frame = backend.capture_region(rect, include_cursor=False)
            if frames:
                shift = estimate_vertical_shift(frames[-1].to_pil(), frame.to_pil())
                if shift is None or shift <= 0:
                    stalled += 1
                    if stalled >= 2:
                        break
                else:
                    stalled = 0
                    frames.append(frame)
            else:
                frames.append(frame)

            if on_progress:
                on_progress(step + 1, max_steps)

            self.scroll_down_at(cx, cy, clicks=scroll_clicks)
            time.sleep(settle_sec)

        return stitch_vertical_frames(frames)
