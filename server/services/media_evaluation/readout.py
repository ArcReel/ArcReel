"""Agent-visible evaluation state for a saved version and its candidate group."""

from typing import Any

from lib.artifacts.version_manager import MediaEvaluationRecord
from lib.db.models.task import PENDING_EVALUATIONS, PENDING_PICKS


def evaluation_fields(
    record: MediaEvaluationRecord | None, eval_state: str | None, pick_state: str | None, *, summary: bool = False
) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if eval_state in PENDING_EVALUATIONS:
        fields["evaluation_state"] = "pending"
    elif record is not None:
        fields["evaluation_state"] = "recorded"
    elif eval_state in ("skipped", "failed", "interrupted"):
        fields["evaluation_state"] = eval_state
    if pick_state:
        fields["selection_state"] = "pending" if pick_state in PENDING_PICKS else pick_state
    if record is not None:
        include = None
        if summary:
            include = {"score", "auto_selected", "input_mode", "coverage"}
            if record.low_confidence:
                include.add("low_confidence")
        fields["evaluation"] = record.model_dump(mode="json", include=include, exclude_none=True)
    return fields
