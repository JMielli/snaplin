"""Tests for Scene schema validation, Command undo/redo symmetry, hit_test, and canvas coords."""

import unittest

from snaplin.editor.canvas_widget import widget_to_scene_coords
from snaplin.models.commands import (
    AddAnnotationCommand,
    DeleteAnnotationCommand,
    EditTextCommand,
    MoveAnnotationCommand,
    RestyleAnnotationCommand,
    SetCropCommand,
    SetEffectsCommand,
    UndoStack,
)
from snaplin.models.frame import Rect
from snaplin.models.scene import (
    Annotation,
    ImageEffects,
    ProjectFormatError,
    Scene,
    Stroke,
)


class TestSceneAndCommands(unittest.TestCase):
    def test_scene_json_roundtrip_and_strict_rejection(self):
        scene = Scene(crop=Rect(10, 20, 300, 200))
        a1 = Annotation(id=scene.allocate_id(), kind="arrow", x=10, y=10, x2=120, y2=80, stroke=Stroke("#E01B24FF", 5.0, "dash"))
        a2 = Annotation(id=scene.allocate_id(), kind="callout", x=50, y=50, x2=220, y2=130, tail_x=30, tail_y=160, text="Ação 🚀")
        scene.annotations.extend([a1, a2])

        data = scene.to_dict()
        restored = Scene.from_dict(data)
        self.assertEqual(restored.to_dict(), data)

        # Reject bad format & version
        bad_fmt = dict(data, format="other")
        with self.assertRaises(ProjectFormatError):
            Scene.from_dict(bad_fmt)

        bad_ver = dict(data, version=99)
        with self.assertRaises(ProjectFormatError):
            Scene.from_dict(bad_ver)

        # Reject unknown field on root
        bad_root = dict(data, extra_field=123)
        with self.assertRaises(ProjectFormatError):
            Scene.from_dict(bad_root)

        # Reject unknown field inside Annotation
        bad_ann_data = scene.to_dict()
        bad_ann_data["annotations"][0]["bogus"] = True
        with self.assertRaises(ProjectFormatError):
            Scene.from_dict(bad_ann_data)

        # Reject invalid #RRGGBBAA color
        bad_col_data = scene.to_dict()
        bad_col_data["annotations"][0]["stroke"]["color"] = "#FFF"
        with self.assertRaises(ProjectFormatError):
            Scene.from_dict(bad_col_data)

    def test_commands_undo_redo_and_z_order(self):
        scene = Scene()
        stack = UndoStack()

        a1 = Annotation(id=scene.allocate_id(), kind="shape", x=0, y=0, x2=50, y2=50)
        a2 = Annotation(id=scene.allocate_id(), kind="text", x=10, y=10, x2=100, y2=40, text="Inicial")
        a3 = Annotation(id=scene.allocate_id(), kind="blur", x=20, y=20, x2=80, y2=80, variant="pixelate")

        stack.push(AddAnnotationCommand(a1), scene)
        stack.push(AddAnnotationCommand(a2), scene)
        stack.push(AddAnnotationCommand(a3), scene)
        self.assertEqual([a.id for a in scene.annotations], [1, 2, 3])

        # Move a2
        stack.push(MoveAnnotationCommand(2, 15.0, -5.0), scene)
        self.assertEqual((scene.get(2).x, scene.get(2).y), (25.0, 5.0))

        # Edit text
        stack.push(EditTextCommand(2, "Inicial", "Editado"), scene)
        self.assertEqual(scene.get(2).text, "Editado")

        # Delete middle item a2 and undo -> must return at index 1!
        stack.push(DeleteAnnotationCommand(2), scene)
        self.assertEqual([a.id for a in scene.annotations], [1, 3])
        self.assertTrue(stack.undo(scene))
        self.assertEqual([a.id for a in scene.annotations], [1, 2, 3])
        self.assertEqual(scene.get(2).text, "Editado")

        # Redo delete, then push new crop -> redo stack must clear!
        self.assertTrue(stack.redo(scene))
        self.assertEqual([a.id for a in scene.annotations], [1, 3])
        stack.push(SetCropCommand(None, Rect(0, 0, 100, 100)), scene)
        self.assertFalse(stack.can_redo)

        # Restyle & Effects symmetry
        old_eff = scene.effects
        new_eff = ImageEffects(border_width=4, shadow_enabled=True, filter_style="grayscale")
        stack.push(SetEffectsCommand(old_eff, new_eff), scene)
        self.assertEqual(scene.effects.border_width, 4)
        stack.undo(scene)
        self.assertEqual(scene.effects.border_width, 0)

        old_a1 = scene.get(1).clone()
        new_a1 = old_a1.clone()
        new_a1.stroke.color = "#1C71D8FF"
        stack.push(RestyleAnnotationCommand(1, old_a1, new_a1), scene)
        self.assertEqual(scene.get(1).stroke.color, "#1C71D8FF")
        stack.undo(scene)
        self.assertEqual(scene.get(1).stroke.color, old_a1.stroke.color)

    def test_hit_test_auto_expand_and_coords(self):
        scene = Scene()
        a1 = Annotation(id=scene.allocate_id(), kind="shape", x=10, y=10, x2=100, y2=100)
        a2 = Annotation(id=scene.allocate_id(), kind="arrow", x=50, y=50, x2=250, y2=50)
        scene.annotations.extend([a1, a2])

        # Overlapping point (50, 50) hits topmost annotation a2
        self.assertEqual(scene.hit_test(50, 50), 2)
        self.assertEqual(scene.hit_test(20, 20), 1)
        self.assertIsNone(scene.hit_test(400, 400))

        # Auto-expand canvas when arrow extends beyond 200x150 base image
        ox, oy, tw, th = scene.compute_canvas_bounds(200, 150)
        self.assertLessEqual(ox, 0)
        self.assertGreater(tw, 250)

        # Coordinate mapping at zoom 2.0 with widget 500x400 and canvas 100x100 (draw=200x200, pad=(150,100))
        sx, sy = widget_to_scene_coords(170.0, 120.0, 500.0, 400.0, 0, 0, 100, 100, 2.0)
        self.assertAlmostEqual(sx, 10.0)
        self.assertAlmostEqual(sy, 10.0)


if __name__ == "__main__":
    unittest.main()
