"""Size and integer precision of editable JSON duration lists, independent of model capabilities."""

from collections.abc import Iterator, Mapping
from typing import TypedDict

# Keep in sync with frontend/src/utils/duration_format.ts.
_MAX_DURATION_VALUES = 1024
_MAX_SAFE_INTEGER = 2**53 - 1


class _DurationInputLimit(TypedDict):
    field: str
    max_count: int
    max_seconds: int


def _duration_lists(fields: Mapping[str, object]) -> Iterator[tuple[str, object]]:
    yield "durations", fields.get("durations")
    constraints = fields.get("duration_constraints")
    if isinstance(constraints, Mapping):
        for key in ("with_reference_images", "with_end_frame"):
            yield f"duration_constraints.{key}", constraints.get(key)
        rows = constraints.get("by_resolution")
        if isinstance(rows, Mapping):
            for resolution, values in rows.items():
                yield f"duration_constraints.by_resolution.{resolution}", values


def duration_input_limit_error(fields: Mapping[str, object]) -> _DurationInputLimit | None:
    """Only check input limits. The catalog and endpoint validators own shape and applicability."""
    for field, values in _duration_lists(fields):
        if isinstance(values, (list, tuple)) and (
            len(values) > _MAX_DURATION_VALUES or any(type(n) is int and n > _MAX_SAFE_INTEGER for n in values)
        ):
            return {"field": field, "max_count": _MAX_DURATION_VALUES, "max_seconds": _MAX_SAFE_INTEGER}
    return None
