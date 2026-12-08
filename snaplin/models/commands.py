"""Bitmap-free symmetric Command pattern and UndoStack for Scene editing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol

from snaplin.models.frame import Rect
from snaplin.models.scene import Annotation, ImageEffects, Scene


class Command(Protocol):
    def apply(self, scene: Scene) -> None: ...
    def revert(self, scene: Scene) -> None: ...


class AddAnnotationCommand:
    def __init__(self, annotation: Annotation) -> None:
        self._annotation = annotation.clone()

    def apply(self, scene: Scene) -> None:
        scene.annotations.append(self._annotation.clone())

    def revert(self, scene: Scene) -> None:
        idx = scene.find_index(self._annotation.id)
        scene.annotations.pop(idx)


class MoveAnnotationCommand:
    def __init__(self, annotation_id: int, dx: float, dy: float) -> None:
        self._id = annotation_id
        self._dx = float(dx)
        self._dy = float(dy)

    def apply(self, scene: Scene) -> None:
        scene.get(self._id).translate(self._dx, self._dy)

    def revert(self, scene: Scene) -> None:
        scene.get(self._id).translate(-self._dx, -self._dy)


class ResizeAnnotationCommand:
    def __init__(self, annotation_id: int, old_state: Annotation, new_state: Annotation) -> None:
        self._id = annotation_id
        self._old = old_state.clone()
        self._new = new_state.clone()

    def apply(self, scene: Scene) -> None:
        idx = scene.find_index(self._id)
        scene.annotations[idx] = self._new.clone()

    def revert(self, scene: Scene) -> None:
        idx = scene.find_index(self._id)
        scene.annotations[idx] = self._old.clone()


class DeleteAnnotationCommand:
    """Restores the deleted annotation at its exact original Z-order index on revert."""

    def __init__(self, annotation_id: int) -> None:
        self._id = annotation_id
        self._saved: Optional[Annotation] = None
        self._saved_index: int = -1

    def apply(self, scene: Scene) -> None:
        idx = scene.find_index(self._id)
        self._saved_index = idx
        self._saved = scene.annotations.pop(idx)

    def revert(self, scene: Scene) -> None:
        if self._saved is None:
            raise RuntimeError("Cannot revert DeleteAnnotationCommand before apply.")
        scene.annotations.insert(self._saved_index, self._saved.clone())


class EditTextCommand:
    def __init__(self, annotation_id: int, old_text: str, new_text: str) -> None:
        self._id = annotation_id
        self._old_text = old_text
        self._new_text = new_text

    def apply(self, scene: Scene) -> None:
        scene.get(self._id).text = self._new_text

    def revert(self, scene: Scene) -> None:
        scene.get(self._id).text = self._old_text


class RestyleAnnotationCommand:
    def __init__(self, annotation_id: int, old_state: Annotation, new_state: Annotation) -> None:
        self._id = annotation_id
        self._old = old_state.clone()
        self._new = new_state.clone()

    def apply(self, scene: Scene) -> None:
        idx = scene.find_index(self._id)
        scene.annotations[idx] = self._new.clone()

    def revert(self, scene: Scene) -> None:
        idx = scene.find_index(self._id)
        scene.annotations[idx] = self._old.clone()


class SetCropCommand:
    def __init__(self, old_crop: Optional[Rect], new_crop: Optional[Rect]) -> None:
        self._old_crop = old_crop
        self._new_crop = new_crop

    def apply(self, scene: Scene) -> None:
        scene.crop = self._new_crop

    def revert(self, scene: Scene) -> None:
        scene.crop = self._old_crop


class SetEffectsCommand:
    def __init__(self, old_effects: ImageEffects, new_effects: ImageEffects) -> None:
        self._old = ImageEffects.from_dict(old_effects.to_dict())
        self._new = ImageEffects.from_dict(new_effects.to_dict())

    def apply(self, scene: Scene) -> None:
        scene.effects = ImageEffects.from_dict(self._new.to_dict())

    def revert(self, scene: Scene) -> None:
        scene.effects = ImageEffects.from_dict(self._old.to_dict())


class UndoStack:
    def __init__(self) -> None:
        self._undo: list[Command] = []
        self._redo: list[Command] = []

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def push(self, cmd: Command, scene: Scene) -> None:
        cmd.apply(scene)
        self._undo.append(cmd)
        self._redo.clear()

    def undo(self, scene: Scene) -> bool:
        if not self._undo:
            return False
        cmd = self._undo.pop()
        cmd.revert(scene)
        self._redo.append(cmd)
        return True

    def redo(self, scene: Scene) -> bool:
        if not self._redo:
            return False
        cmd = self._redo.pop()
        cmd.apply(scene)
        self._undo.append(cmd)
        return True

    def clear(self) -> None:
        self._undo.clear()
        self._redo.clear()
