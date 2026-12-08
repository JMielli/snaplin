"""Export flattened Scene + CaptureFrame to PNG, JPEG, GIF, PDF, or Clipboard."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from PIL import Image

from snaplin.editor.renderer import render_scene_to_pdf_bytes, render_scene_to_pil
from snaplin.models.frame import CaptureFrame
from snaplin.models.scene import Scene


def encode_still(frame: CaptureFrame, scene: Scene, fmt: str) -> bytes:
    """Encode flattened scene at full source resolution into png | jpeg | gif | pdf."""
    fmt_l = fmt.lower().lstrip(".")
    if fmt_l == "pdf":
        return render_scene_to_pdf_bytes(frame, scene)

    img = render_scene_to_pil(frame, scene)
    buf = io.BytesIO()
    if fmt_l == "png":
        img.save(buf, format="PNG")
    elif fmt_l in ("jpg", "jpeg"):
        # Flatten alpha onto crisp white background
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.getchannel("A"))
        bg.save(buf, format="JPEG", quality=92)
    elif fmt_l == "gif":
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.getchannel("A"))
        bg.convert("P", palette=Image.Palette.ADAPTIVE, colors=256).save(buf, format="GIF")
    else:
        raise ValueError(f"Unsupported export format: {fmt!r}")
    return buf.getvalue()


def save_still(frame: CaptureFrame, scene: Scene, target_path: Path, fmt: str | None = None) -> Path:
    resolved_fmt = fmt or target_path.suffix.lstrip(".") or "png"
    data = encode_still(frame, scene, resolved_fmt)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="wb",
        dir=target_path.parent,
        prefix=f".{target_path.stem}.",
        suffix=".tmp",
        delete=False,
    ) as tf:
        tmp = Path(tf.name)
        try:
            tf.write(data)
            tf.flush()
            os.fsync(tf.fileno())
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    try:
        os.replace(tmp, target_path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return target_path


def build_file_clipboard_provider(file_path: Path):
    """Build a Gdk.ContentProvider exposing a file for pasting in chats, browsers, and file managers."""
    import gi

    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib

    resolved = file_path.resolve()
    uri = resolved.as_uri()
    providers = [
        Gdk.ContentProvider.new_for_bytes("text/uri-list", GLib.Bytes.new(f"{uri}\r\n".encode("utf-8"))),
        Gdk.ContentProvider.new_for_bytes(
            "x-special/gnome-copied-files", GLib.Bytes.new(f"copy\n{uri}".encode("utf-8"))
        ),
        Gdk.ContentProvider.new_for_bytes(
            "text/plain;charset=utf-8", GLib.Bytes.new(str(resolved).encode("utf-8"))
        ),
    ]
    return Gdk.ContentProvider.new_union(providers)


def build_image_clipboard_provider(png_bytes: bytes, file_path: Path | None = None):
    """Build a Gdk.ContentProvider exposing both PNG image data and optional file URI."""
    import gi

    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib

    gbytes = GLib.Bytes.new(png_bytes)
    providers = [Gdk.ContentProvider.new_for_bytes("image/png", gbytes)]
    try:
        tex = Gdk.Texture.new_from_bytes(gbytes)
        providers.append(Gdk.ContentProvider.new_for_value(tex))
    except Exception:
        pass
    if file_path is not None and file_path.exists():
        uri = file_path.resolve().as_uri()
        providers.append(
            Gdk.ContentProvider.new_for_bytes("text/uri-list", GLib.Bytes.new(f"{uri}\r\n".encode("utf-8")))
        )
        providers.append(
            Gdk.ContentProvider.new_for_bytes(
                "x-special/gnome-copied-files", GLib.Bytes.new(f"copy\n{uri}".encode("utf-8"))
            )
        )
    return Gdk.ContentProvider.new_union(providers)


def copy_png_to_clipboard(png_bytes: bytes, file_path: Path | None = None) -> bool:
    """Copy PNG image (and optional file URI) to GTK4 Gdk.Clipboard, falling back to xclip on X11."""
    try:
        import gi

        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        if display is not None:
            clipboard = display.get_clipboard()
            provider = build_image_clipboard_provider(png_bytes, file_path=file_path)
            if clipboard.set_content(provider):
                return True
    except Exception:
        pass

    # Headless/fallback X11 clipboard via xclip
    if shutil.which("xclip"):
        try:
            proc = subprocess.Popen(
                ["xclip", "-selection", "clipboard", "-t", "image/png"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            assert proc.stdin is not None
            proc.stdin.write(png_bytes)
            proc.stdin.close()
            return True
        except Exception:
            pass
    return False


def copy_file_to_clipboard(file_path: Path) -> bool:
    """Copy an existing file (e.g. MP4 video or PNG image) to the clipboard as a pasteable file."""
    if not file_path.exists():
        return False

    try:
        import gi

        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk

        display = Gdk.Display.get_default()
        if display is not None:
            clipboard = display.get_clipboard()
            provider = build_file_clipboard_provider(file_path)
            if clipboard.set_content(provider):
                return True
    except Exception:
        pass

    if shutil.which("xclip"):
        try:
            uri = f"{file_path.resolve().as_uri()}\r\n".encode("utf-8")
            proc = subprocess.Popen(
                ["xclip", "-selection", "clipboard", "-t", "text/uri-list"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            assert proc.stdin is not None
            proc.stdin.write(uri)
            proc.stdin.close()
            return True
        except Exception:
            pass
    return False
