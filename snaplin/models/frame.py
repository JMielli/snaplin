"""Immutable RGBA8 CaptureFrame model with Pillow and Cairo conversions."""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from typing import Any

from PIL import Image


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    def normalized(self) -> "Rect":
        x, y, w, h = self.x, self.y, self.width, self.height
        if w < 0:
            x += w
            w = -w
        if h < 0:
            y += h
            h = -h
        return Rect(x, y, w, h)

    def clamped(self, max_w: int, max_h: int) -> "Rect":
        r = self.normalized()
        x1 = max(0, min(r.x, max_w))
        y1 = max(0, min(r.y, max_h))
        x2 = max(x1, min(r.x + r.width, max_w))
        y2 = max(y1, min(r.y + r.height, max_h))
        return Rect(x1, y1, x2 - x1, y2 - y1)

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px <= self.x + self.width and self.y <= py <= self.y + self.height

    def is_empty(self) -> bool:
        return self.width <= 0 or self.height <= 0


@dataclass(frozen=True)
class CaptureFrame:
    """Straight-alpha RGBA8 frame in physical pixel coordinates."""

    width: int
    height: int
    rgba: bytes
    scale_factor: float = 1.0
    source_kind: str = "unknown"  # x11 | wayland-screenshot | wayland-screencast | file | scrolling
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        expected = self.width * self.height * 4
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"Invalid frame dimensions: {self.width}x{self.height}")
        if len(self.rgba) != expected:
            raise ValueError(
                f"RGBA buffer length mismatch: got {len(self.rgba)}, expected {expected}"
            )

    def to_pil(self) -> Image.Image:
        return Image.frombytes("RGBA", (self.width, self.height), self.rgba)

    @classmethod
    def from_pil(
        cls,
        img: Image.Image,
        *,
        scale_factor: float = 1.0,
        source_kind: str = "pil",
        metadata: dict[str, Any] | None = None,
    ) -> "CaptureFrame":
        rgba_img = img.convert("RGBA")
        return cls(
            width=rgba_img.width,
            height=rgba_img.height,
            rgba=rgba_img.tobytes(),
            scale_factor=scale_factor,
            source_kind=source_kind,
            metadata=dict(metadata or {}),
        )

    @classmethod
    def from_png_bytes(
        cls,
        data: bytes,
        *,
        source_kind: str = "file",
        metadata: dict[str, Any] | None = None,
    ) -> "CaptureFrame":
        with Image.open(io.BytesIO(data)) as img:
            return cls.from_pil(img, source_kind=source_kind, metadata=metadata)

    def to_png_bytes(self) -> bytes:
        buf = io.BytesIO()
        self.to_pil().save(buf, format="PNG")
        return buf.getvalue()

    def crop(self, rect: Rect) -> "CaptureFrame":
        c = rect.clamped(self.width, self.height)
        if c.is_empty():
            raise ValueError(f"Empty crop region: {rect}")
        cropped = self.to_pil().crop((c.x, c.y, c.x + c.width, c.y + c.height))
        return CaptureFrame.from_pil(
            cropped,
            scale_factor=self.scale_factor,
            source_kind=self.source_kind,
            metadata=self.metadata,
        )

    def to_cairo_surface(self):
        """Convert straight RGBA8 to Cairo FORMAT_ARGB32 (premultiplied BGRA on little-endian)."""
        import cairo

        # PIL's 'BGRa' encoder produces premultiplied BGRA bytes directly!
        pil_img = self.to_pil()
        premul_bgra = bytearray(pil_img.tobytes("raw", "BGRa"))
        stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, self.width)
        if stride != self.width * 4:
            padded = bytearray(stride * self.height)
            row_bytes = self.width * 4
            for y in range(self.height):
                padded[y * stride : y * stride + row_bytes] = premul_bgra[
                    y * row_bytes : (y + 1) * row_bytes
                ]
            premul_bgra = padded
        return cairo.ImageSurface.create_for_data(
            premul_bgra, cairo.FORMAT_ARGB32, self.width, self.height, stride
        )
