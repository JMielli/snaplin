"""Offscreen Cairo/PangoCairo rendering and PNG/JPEG/GIF/PDF export verification."""

import io
import tempfile
import unittest
from pathlib import Path
from PIL import Image

from snaplin.export.still import (
    build_file_clipboard_provider,
    build_image_clipboard_provider,
    copy_file_to_clipboard,
    encode_still,
)
from snaplin.models.frame import CaptureFrame, Rect
from snaplin.models.scene import Annotation, ImageEffects, Scene, Stroke


class TestRendererAndExport(unittest.TestCase):
    def _sample_frame_with_alpha(self) -> CaptureFrame:
        img = Image.new("RGBA", (320, 200), (0, 0, 0, 0))
        for y in range(20, 180):
            for x in range(20, 300):
                img.putpixel((x, y), (40, 120, 210, 255))
        return CaptureFrame.from_pil(img, source_kind="test")

    def test_render_all_tools_and_export_formats(self):
        frame = self._sample_frame_with_alpha()
        scene = Scene(
            effects=ImageEffects(border_width=2, shadow_enabled=True, edge_style="torn", filter_style="none")
        )
        scene.annotations.extend(
            [
                Annotation(id=scene.allocate_id(), kind="arrow", x=30, y=30, x2=140, y2=70),
                Annotation(id=scene.allocate_id(), kind="line", x=30, y=90, x2=140, y2=90, stroke=Stroke("#1C71D8FF", 3.0, "dash")),
                Annotation(id=scene.allocate_id(), kind="shape", x=150, y=25, x2=240, y2=80, variant="rounded"),
                Annotation(id=scene.allocate_id(), kind="callout", x=40, y=105, x2=210, y2=165, tail_x=25, tail_y=185, text="Ação ✓ 🚀"),
                Annotation(id=scene.allocate_id(), kind="text", x=180, y=110, x2=300, y2=150, text="Texto UTF-8"),
                Annotation(id=scene.allocate_id(), kind="highlight", x=50, y=40, x2=120, y2=60),
                Annotation(id=scene.allocate_id(), kind="blur", x=220, y=90, x2=280, y2=140, variant="pixelate"),
                Annotation(id=scene.allocate_id(), kind="blur", x=220, y=145, x2=280, y2=175, variant="solid"),
                Annotation(id=scene.allocate_id(), kind="pen", points=[[10, 10], [20, 15], [35, 12]]),
                Annotation(id=scene.allocate_id(), kind="step", x=275, y=40, text="1", variant="circle"),
                Annotation(id=scene.allocate_id(), kind="stamp", x=275, y=80, asset_id="check"),
                Annotation(id=scene.allocate_id(), kind="magnify", x=100, y=120, x2=160, y2=170, zoom_factor=2.0),
            ]
        )

        # PNG
        png = encode_still(frame, scene, "png")
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        with Image.open(io.BytesIO(png)) as pim:
            self.assertEqual(pim.mode, "RGBA")
            self.assertGreater(pim.width, 300)

        # JPEG flattens alpha onto white background
        jpg = encode_still(frame, scene, "jpeg")
        self.assertTrue(jpg.startswith(b"\xff\xd8\xff"))
        with Image.open(io.BytesIO(jpg)) as jim:
            self.assertEqual(jim.mode, "RGB")
            # Corner pixel originally transparent must be white (or near-white after JPEG)
            r, g, b = jim.getpixel((0, 0))
            self.assertGreaterEqual(r, 245)
            self.assertGreaterEqual(g, 245)
            self.assertGreaterEqual(b, 245)

        # GIF
        gif = encode_still(frame, scene, "gif")
        self.assertTrue(gif.startswith(b"GIF8"))

        # PDF
        pdf = encode_still(frame, scene, "pdf")
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertGreater(len(pdf), 500)

    def test_clipboard_providers_with_crop_edits_and_video_file(self):
        frame = self._sample_frame_with_alpha()
        scene = Scene(crop=Rect(20, 20, 120, 80))
        scene.annotations.append(
            Annotation(id=scene.allocate_id(), kind="arrow", x=45, y=45, x2=100, y2=65)
        )
        png = encode_still(frame, scene, "png")
        with Image.open(io.BytesIO(png)) as pim:
            self.assertEqual(pim.size, (120, 80))

        with tempfile.TemporaryDirectory() as tmp:
            img_file = Path(tmp) / "Captura editada.png"
            img_file.write_bytes(png)
            img_provider = build_image_clipboard_provider(png, file_path=img_file)
            img_fmts = img_provider.ref_formats().to_string()
            self.assertIn("image/png", img_fmts)
            self.assertIn("text/uri-list", img_fmts)
            self.assertIn("x-special/gnome-copied-files", img_fmts)

            vid_file = Path(tmp) / "Video editado.mp4"
            vid_file.write_bytes(b"fake-mp4-data")
            vid_provider = build_file_clipboard_provider(vid_file)
            vid_fmts = vid_provider.ref_formats().to_string()
            self.assertIn("text/uri-list", vid_fmts)
            self.assertIn("x-special/gnome-copied-files", vid_fmts)
            self.assertIn("text/plain;charset=utf-8", vid_fmts)

            self.assertFalse(copy_file_to_clipboard(Path(tmp) / "nao_existe.mp4"))


if __name__ == "__main__":
    unittest.main()
