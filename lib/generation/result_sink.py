"""Selection and publication policies for generated outputs."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from lib.artifacts.version_manager import PaidVersionCommit, VersionManager

from lib.generation.spec import GenerationSpec


@dataclass(frozen=True)
class CandidateSelection:
    candidate_group_id: str
    candidate_index: int
    batch_id: str
    queued_at: str
    reference_inputs: tuple[dict[str, Any], ...] = ()

    @classmethod
    def current(cls):
        from lib.generation.generation_queue import claimed_media_task

        task = claimed_media_task.get()
        if task and task.get("candidate_group_id"):
            options = (task.get("payload") or {}).get("generation_options") or {}
            return cls(
                task["candidate_group_id"],
                task["candidate_index"],
                task["batch_id"],
                task["queued_at"],
                tuple(options.get("reference_inputs") or ()),
            )
        return None

    def metadata(self):
        return {
            "candidate_group_id": self.candidate_group_id,
            "candidate_index": self.candidate_index,
            "batch_id": self.batch_id,
            # Persist stable material IDs, never the worker's temporary copies.
            **({"reference_inputs": list(self.reference_inputs)} if self.reference_inputs else {}),
        }

    def may_select(self, history: dict) -> bool:
        from datetime import UTC, datetime

        manual = history.get("manual_selection_at")
        if manual and datetime.fromisoformat(manual) >= datetime.fromisoformat(self.queued_at).replace(tzinfo=UTC):
            return False
        auto_groups = history.get("auto_selected_groups")
        if isinstance(auto_groups, list) and self.candidate_group_id in auto_groups:
            return False
        return not any(
            v.get("candidate_group_id") == self.candidate_group_id and v.get("group_auto_selected")
            for v in history["versions"]
        )


class ResultSink[T](Protocol):
    """A staged provider output is published by the target's owner."""

    def publish(self, path: Path) -> T: ...


@dataclass(frozen=True)
class FormalTargetSink:
    versions: VersionManager
    resource_type: str
    resource_id: str
    prompt: str
    current_file: Path
    metadata: Mapping[str, Any]
    select_current: bool | Callable[[], bool]
    on_select: Callable[[], None] | None = None
    expected_current_version: int | None = None

    def publish(self, path: Path) -> PaidVersionCommit:
        return self.versions.commit_staged_paid_version(
            resource_type=self.resource_type,
            resource_id=self.resource_id,
            prompt=self.prompt,
            staged_file=path,
            current_file=self.current_file,
            select_current=self.select_current,
            on_select=self.on_select,
            expected_current_version=self.expected_current_version,
            **self.metadata,
        )


@dataclass(frozen=True)
class MaterialSink:
    root: Path
    spec: GenerationSpec
    task: dict[str, Any]

    @staticmethod
    async def committed(task: dict[str, Any]) -> dict[str, Any] | None:
        """Recover a publish committed before the worker could record success."""
        import asyncio

        from sqlalchemy import select

        from lib.db import async_session_factory
        from lib.db.models.material import GlobalMaterial
        from lib.material.materials import read_index
        from lib.project.project_manager import get_project_manager

        if task["scope_kind"] == "global":
            async with async_session_factory() as session:
                item = await session.scalar(
                    select(GlobalMaterial).where(
                        GlobalMaterial.source_kind == "generated",
                        GlobalMaterial.created_by_user_id == task["user_id"],
                        GlobalMaterial.generation_params["task_id"].as_string() == task["task_id"],
                    )
                )
        else:
            try:
                records = await asyncio.to_thread(
                    lambda: read_index(get_project_manager().get_project_path(task["project_name"]))
                )
            except FileNotFoundError:
                return None
            item = next(
                (
                    r
                    for r in records
                    if r.source_kind == "generated" and (r.generation_params or {}).get("task_id") == task["task_id"]
                ),
                None,
            )
        if item is None:
            return None
        return {"material_id": item.id, "file_path": item.relative_path, "scope_kind": task["scope_kind"]}

    async def publish(self, path: Path) -> dict[str, Any]:
        from lib.material.global_materials import create_global_material_from_file
        from lib.material.materials import create_project_material_from_file
        from lib.project.task_project_claim import ensure_task_project_claim

        create = (
            create_global_material_from_file if self.spec.scope_kind == "global" else create_project_material_from_file
        )
        params = self.spec.model_dump(mode="json", exclude={"scope_kind", "project_name", "prompt"})
        params.update({key: self.task[key] for key in ("task_id", "candidate_group_id", "candidate_index", "batch_id")})
        if self.spec.project_name:
            ensure_task_project_claim(self.spec.project_name)
        item = await create(
            self.root,
            path,
            source_kind="generated",
            prompt=self.spec.prompt,
            generation_params=params,
            created_by_user_id=self.task["user_id"],
            name=self.spec.prompt[:120],
        )
        return {"material_id": item.id, "file_path": item.relative_path, "scope_kind": item.scope}
