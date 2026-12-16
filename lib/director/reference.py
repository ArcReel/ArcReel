"""Project applied actor identities onto the exact reference slots sent to the image model."""

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import ValidationError

from lib.director.composition import CompositionRef, composition_image_path
from lib.project.asset_types import asset_name_comparison_key
from lib.prompts.reference_image_numbering import ReferenceImageSlot

COMPOSITION_INVALID = "director_composition_invalid"


@dataclass(frozen=True, slots=True)
class CompositionInput:
    image_digest: str
    mapping: tuple[tuple[str, int], ...]

    @property
    def relative_path(self) -> str:
        return composition_image_path(self.image_digest)


def composition_input(
    ref: object, aspect_ratio: str, references: Sequence[ReferenceImageSlot]
) -> CompositionInput | None:
    """A malformed or stale applied snapshot is never an optional input."""
    try:
        applied = CompositionRef.model_validate(ref)
    except ValidationError:
        return None
    if applied.aspect_ratio != aspect_ratio:
        return None
    slots = {
        asset_name_comparison_key(slot.logical_id): number
        for number, slot in enumerate(references, 1)
        if slot.logical_type == "character" and slot.logical_id is not None
    }
    bindings: dict[str, int] = {}
    for entry in applied.mapping:
        number = slots.get(asset_name_comparison_key(entry.name))
        if number is None:
            return None
        bindings[entry.proxy.lower()] = number
    return CompositionInput(applied.image_digest, tuple(sorted(bindings.items())))
