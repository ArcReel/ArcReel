"""HTTP compatibility adapters for the shared episode-script edit command."""

from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import HTTPException

from lib.project.project_manager import ProjectManager
from lib.script.script_batch_edit import (
    ScriptBatchEditCommand,
    ScriptBatchEditor,
    ScriptBatchEditResult,
)


def script_batch_status(result: ScriptBatchEditResult) -> int:
    if result.success:
        return 200
    code = result.problems[0].code
    if code == "revision_conflict":
        return 409
    if code == "commit_failed":
        return 500
    return 422


def execute_episode_edit(
    manager: ProjectManager,
    project_name: str,
    episode: int,
    script_file: str,
    base_revision: int,
    operations: Sequence[Mapping[str, Any]],
) -> ScriptBatchEditResult:
    """Adapt an episode-scoped legacy request while retaining binding TOCTOU checks."""

    command = ScriptBatchEditCommand.model_validate(
        {
            "episode": episode,
            "expected_script_file": script_file,
            "expected_revision": base_revision,
            "operations": list(operations),
        }
    )
    return ScriptBatchEditor(manager).execute(project_name, command)


def require_script_edit_result(
    result: ScriptBatchEditResult,
    *,
    operation_not_found: bool = False,
) -> None:
    if result.success:
        return
    first = result.problems[0]
    status_code = script_batch_status(result)
    if first.code == "operation_invalid" and operation_not_found:
        status_code = 404
    elif first.code == "references_invalid":
        status_code = 400
    raise HTTPException(status_code=status_code, detail=result.model_dump(mode="json"))


__all__ = [
    "execute_episode_edit",
    "require_script_edit_result",
    "script_batch_status",
]
