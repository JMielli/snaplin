"""Non-destructive vector Scene model with strict JSON serialization (v1)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from snaplin.models.frame import Rect

PROJECT_FORMAT = "snaplin-project"
PROJECT_VERSION = 1
HEX_RGBA_RE = re.compile(r"^#[0-9A-Fa-f]{8}$")


class ProjectFormatError(ValueError):
    """Raised when project.json has invalid schema, unknown fields, or bad color/version."""


def validate_hex_rgba(color: str) -> str:
    if not isinstance(color, str) or not HEX_RGBA_RE.match(color):
        raise ProjectFormatError(f"Color must be #RRGGBBAA hex string, got {color!r}")
    return color.upper()


def hex_to_rgba_floats(color: str) -> tuple[float, float, float, float]:
    c = validate_hex_rgba(color)
    r = int(c[1:3], 16) / 255.0
    g = int(c[3:5], 16) / 255.0
    b = int(c[5:7], 16) / 255.0
    a = int(c[7:9], 16) / 255.0
    return (r, g, b, a)


def _check_keys(data: dict[str, Any], allowed: set[str], context: str) -> None:
    unknown = set(data.keys()) - allowed
    if unknown:
        raise ProjectFormatError(f"Unknown fields in {context}: {sorted(unknown)}")


@dataclass
class Stroke:
    color: str = "#E01B24FF"
    width: float = 4.0
    dash: str = "solid"  # solid | dash | dot

    def __post_init__(self) -> None:
        self.color = validate_hex_rgba(self.color)
        if self.dash not in ("solid", "dash", "dot"):
            raise ProjectFormatError(f"Invalid dash style: {self.dash!r}")

    def to_dict(self) -> dict[str, Any]:
        return {"color": self.color, "width": float(self.width), "dash": self.dash}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Stroke":
        _check_keys(data, {"color", "width", "dash"}, "Stroke")
        return cls(
            color=data["color"],
            width=float(data["width"]),
            dash=data.get("dash", "solid"),
        )


@dataclass
class ImageEffects:
    border_width: int = 0
    border_color: str = "#222222FF"
    shadow_enabled: bool = False
    shadow_blur: int = 12
    shadow_offset_x: int = 4
    shadow_offset_y: int = 6
    shadow_opacity: float = 0.45
    edge_style: str = "none"  # none | torn | wave | saw | fade
    filter_style: str = "none"  # none | grayscale | invert | soften | sharpen
    rotate_deg: int = 0  # 0 | 90 | 180 | 270
    auto_trim: bool = False

    def __post_init__(self) -> None:
        self.border_color = validate_hex_rgba(self.border_color)
        if self.edge_style not in ("none", "torn", "wave", "saw", "fade"):
            raise ProjectFormatError(f"Invalid edge_style: {self.edge_style!r}")
        if self.filter_style not in ("none", "grayscale", "invert", "soften", "sharpen"):
            raise ProjectFormatError(f"Invalid filter_style: {self.filter_style!r}")
        if self.rotate_deg not in (0, 90, 180, 270):
            raise ProjectFormatError(f"Invalid rotate_deg: {self.rotate_deg!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "border_width": int(self.border_width),
            "border_color": self.border_color,
            "shadow_enabled": bool(self.shadow_enabled),
            "shadow_blur": int(self.shadow_blur),
            "shadow_offset_x": int(self.shadow_offset_x),
            "shadow_offset_y": int(self.shadow_offset_y),
            "shadow_opacity": float(self.shadow_opacity),
            "edge_style": self.edge_style,
            "filter_style": self.filter_style,
            "rotate_deg": int(self.rotate_deg),
            "auto_trim": bool(self.auto_trim),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ImageEffects":
        _check_keys(data, set(cls.__dataclass_fields__.keys()), "ImageEffects")
        return cls(**data)


@dataclass
class Annotation:
    """Unified typed annotation record supporting SnapLin core vector tools."""

    id: int
    kind: str  # arrow | line | shape | callout | text | highlight | blur | pen | step | stamp | magnify
    # Geometry in source-image pixel space
    x: float = 0.0
    y: float = 0.0
    x2: float = 0.0
    y2: float = 0.0
    tail_x: Optional[float] = None
    tail_y: Optional[float] = None
    points: list[list[float]] = field(default_factory=list)
    # Styling
    stroke: Stroke = field(default_factory=Stroke)
    fill: Optional[str] = None
    shadow: bool = True
    # Tool-specific options
    variant: str = ""  # arrow: barbed/equilateral/line; shape: rectangle/rounded/ellipse; blur: pixelate/smooth/solid; step: circle/square
    text: str = ""
    font_family: str = "Sans"
    font_size: float = 18.0
    text_color: str = "#FFFFFFFF"
    halign: str = "center"  # left | center | right
    block_px: int = 12
    zoom_factor: float = 2.0
    asset_id: str = ""
    scale: float = 1.0
    start_sec: Optional[float] = None
    end_sec: Optional[float] = None

    VALID_KINDS = frozenset(
        {"arrow", "line", "shape", "callout", "text", "highlight", "blur", "pen", "step", "stamp", "magnify"}
    )

    def __post_init__(self) -> None:
        if self.kind not in self.VALID_KINDS:
            raise ProjectFormatError(f"Unknown annotation kind: {self.kind!r}")
        if self.fill is not None:
            self.fill = validate_hex_rgba(self.fill)
        self.text_color = validate_hex_rgba(self.text_color)
        if self.start_sec is not None:
            self.start_sec = max(0.0, float(self.start_sec))
        if self.end_sec is not None:
            self.end_sec = max(0.0, float(self.end_sec))
        if self.start_sec is not None and self.end_sec is not None:
            self.end_sec = max(self.start_sec, self.end_sec)

    def is_visible_at(self, t: float) -> bool:
        """Return True if this annotation should be visible at timestamp t (seconds)."""
        if self.start_sec is not None and t < self.start_sec - 1e-3:
            return False
        if self.end_sec is not None and t > self.end_sec + 1e-3:
            return False
        return True

    def bounding_box(self) -> tuple[float, float, float, float]:
        """Return (min_x, min_y, max_x, max_y) in source image coordinates."""
        if self.kind == "pen" and self.points:
            xs = [p[0] for p in self.points]
            ys = [p[1] for p in self.points]
            pad = max(4.0, self.stroke.width)
            return (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
        if self.kind == "step":
            r = max(14.0, self.font_size * 0.95)
            return (self.x - r, self.y - r, self.x + r, self.y + r)
        if self.kind == "stamp":
            half = 32.0 * self.scale
            return (self.x - half, self.y - half, self.x + half, self.y + half)
        if self.kind == "text":
            w = max(80.0, len(self.text or "Texto") * self.font_size * 0.62 + 16.0)
            lines = max(1, (self.text or "Texto").count("\n") + 1)
            h = max(28.0, lines * self.font_size * 1.4 + 12.0)
            x2 = self.x2 if self.x2 > self.x + 20 else self.x + w
            y2 = self.y2 if self.y2 > self.y + 16 else self.y + h
            return (self.x, self.y, x2, y2)
        min_x = min(self.x, self.x2)
        min_y = min(self.y, self.y2)
        max_x = max(self.x, self.x2)
        max_y = max(self.y, self.y2)
        if self.kind == "callout" and self.tail_x is not None and self.tail_y is not None:
            min_x = min(min_x, self.tail_x)
            min_y = min(min_y, self.tail_y)
            max_x = max(max_x, self.tail_x)
            max_y = max(max_y, self.tail_y)
        pad = max(4.0, self.stroke.width)
        return (min_x - pad, min_y - pad, max_x + pad, max_y + pad)

    def hit_test(self, px: float, py: float, tolerance: float = 8.0) -> bool:
        if self.kind in ("arrow", "line"):
            return _dist_to_segment(px, py, self.x, self.y, self.x2, self.y2) <= max(tolerance, self.stroke.width + 4.0)
        if self.kind == "pen" and len(self.points) >= 2:
            thresh = max(tolerance, self.stroke.width + 4.0)
            for i in range(len(self.points) - 1):
                if _dist_to_segment(px, py, self.points[i][0], self.points[i][1], self.points[i + 1][0], self.points[i + 1][1]) <= thresh:
                    return True
            return False
        x1, y1, x2, y2 = self.bounding_box()
        return (x1 - tolerance) <= px <= (x2 + tolerance) and (y1 - tolerance) <= py <= (y2 + tolerance)

    def translate(self, dx: float, dy: float) -> None:
        self.x += dx
        self.y += dy
        self.x2 += dx
        self.y2 += dy
        if self.tail_x is not None:
            self.tail_x += dx
        if self.tail_y is not None:
            self.tail_y += dy
        if self.points:
            self.points = [[p[0] + dx, p[1] + dy] for p in self.points]

    def clone(self) -> "Annotation":
        return Annotation.from_dict(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": int(self.id),
            "kind": self.kind,
            "x": float(self.x),
            "y": float(self.y),
            "x2": float(self.x2),
            "y2": float(self.y2),
            "tail_x": None if self.tail_x is None else float(self.tail_x),
            "tail_y": None if self.tail_y is None else float(self.tail_y),
            "points": [[float(p[0]), float(p[1])] for p in self.points],
            "stroke": self.stroke.to_dict(),
            "fill": self.fill,
            "shadow": bool(self.shadow),
            "variant": self.variant,
            "text": self.text,
            "font_family": self.font_family,
            "font_size": float(self.font_size),
            "text_color": self.text_color,
            "halign": self.halign,
            "block_px": int(self.block_px),
            "zoom_factor": float(self.zoom_factor),
            "asset_id": self.asset_id,
            "scale": float(self.scale),
        }
        if self.start_sec is not None:
            out["start_sec"] = float(self.start_sec)
        if self.end_sec is not None:
            out["end_sec"] = float(self.end_sec)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Annotation":
        allowed = set(cls.__dataclass_fields__.keys())
        _check_keys(data, allowed, f"Annotation({data.get('kind')})")
        d = dict(data)
        d["stroke"] = Stroke.from_dict(d["stroke"]) if isinstance(d.get("stroke"), dict) else Stroke()
        return cls(**d)


def _dist_to_segment(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 == 0.0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


@dataclass
class Scene:
    """Editable document scene separate from the immutable source capture."""

    crop: Optional[Rect] = None
    annotations: list[Annotation] = field(default_factory=list)
    effects: ImageEffects = field(default_factory=ImageEffects)
    next_annotation_id: int = 1
    next_step_number: int = 1
    auto_expand_canvas: bool = True

    def allocate_id(self) -> int:
        aid = self.next_annotation_id
        self.next_annotation_id += 1
        return aid

    def allocate_step_label(self, sequence: str = "numeric") -> str:
        n = self.next_step_number
        self.next_step_number += 1
        if sequence == "upper_alpha":
            return chr(ord("A") + ((n - 1) % 26))
        if sequence == "lower_alpha":
            return chr(ord("a") + ((n - 1) % 26))
        return str(n)

    def find_index(self, annotation_id: int) -> int:
        for i, ann in enumerate(self.annotations):
            if ann.id == annotation_id:
                return i
        raise KeyError(f"Annotation id not found: {annotation_id}")

    def get(self, annotation_id: int) -> Annotation:
        return self.annotations[self.find_index(annotation_id)]

    def hit_test(self, px: float, py: float, tolerance: float = 8.0) -> Optional[int]:
        """Return topmost annotation id at (px, py), or None."""
        for ann in reversed(self.annotations):
            if ann.hit_test(px, py, tolerance=tolerance):
                return ann.id
        return None

    def visible_annotations_at(self, t: float) -> list[Annotation]:
        """Return annotations visible at timestamp t (seconds) in drawing order."""
        return [ann for ann in self.annotations if ann.is_visible_at(t)]

    def hit_test_at(self, px: float, py: float, t: float, tolerance: float = 8.0) -> Optional[int]:
        """Return topmost annotation id visible at timestamp t at (px, py), or None."""
        for ann in reversed(self.visible_annotations_at(t)):
            if ann.hit_test(px, py, tolerance=tolerance):
                return ann.id
        return None

    def compute_canvas_bounds(self, base_w: int, base_h: int) -> tuple[int, int, int, int]:
        """Return (origin_x, origin_y, total_w, total_h) expanding canvas if annotations protrude."""
        min_x, min_y = 0.0, 0.0
        max_x, max_y = float(base_w), float(base_h)
        if self.auto_expand_canvas and self.annotations:
            for ann in self.annotations:
                ax1, ay1, ax2, ay2 = ann.bounding_box()
                min_x = min(min_x, ax1 - 8.0)
                min_y = min(min_y, ay1 - 8.0)
                max_x = max(max_x, ax2 + 8.0)
                max_y = max(max_y, ay2 + 8.0)
        ox = int(math.floor(min_x))
        oy = int(math.floor(min_y))
        tw = max(1, int(math.ceil(max_x)) - ox)
        th = max(1, int(math.ceil(max_y)) - oy)
        return (ox, oy, tw, th)

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": PROJECT_FORMAT,
            "version": PROJECT_VERSION,
            "crop": None
            if self.crop is None
            else [self.crop.x, self.crop.y, self.crop.width, self.crop.height],
            "annotations": [a.to_dict() for a in self.annotations],
            "effects": self.effects.to_dict(),
            "next_annotation_id": int(self.next_annotation_id),
            "next_step_number": int(self.next_step_number),
            "auto_expand_canvas": bool(self.auto_expand_canvas),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Scene":
        if not isinstance(data, dict):
            raise ProjectFormatError("Scene root must be a JSON object.")
        allowed_root = {
            "format",
            "version",
            "crop",
            "annotations",
            "effects",
            "next_annotation_id",
            "next_step_number",
            "auto_expand_canvas",
        }
        _check_keys(data, allowed_root, "Scene")
        if data.get("format") != PROJECT_FORMAT:
            raise ProjectFormatError(f"Unsupported project format: {data.get('format')!r}")
        if data.get("version") != PROJECT_VERSION:
            raise ProjectFormatError(f"Unsupported project version: {data.get('version')!r}")
        crop_raw = data.get("crop")
        crop = None
        if crop_raw is not None:
            if not (isinstance(crop_raw, list) and len(crop_raw) == 4):
                raise ProjectFormatError("crop must be [x, y, width, height] or null.")
            crop = Rect(int(crop_raw[0]), int(crop_raw[1]), int(crop_raw[2]), int(crop_raw[3]))
        anns = [Annotation.from_dict(a) for a in data.get("annotations", [])]
        eff_raw = data.get("effects")
        effects = ImageEffects.from_dict(eff_raw) if eff_raw is not None else ImageEffects()
        return cls(
            crop=crop,
            annotations=anns,
            effects=effects,
            next_annotation_id=int(data.get("next_annotation_id", len(anns) + 1)),
            next_step_number=int(data.get("next_step_number", 1)),
            auto_expand_canvas=bool(data.get("auto_expand_canvas", True)),
        )
