"""Selection and publication policies for generated outputs."""

from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from lib.artifacts.version_manager import MediaEvaluationRecord, PaidVersionCommit, VersionManager

from lib.generation.spec import GenerationSpec


class SelectionSuperseded(Exception):
    pass


@dataclass(frozen=True)
class CandidatePick:
    group_id: str
    queued_at: datetime

    def check(self, history: dict, target: dict) -> None:
        current = next((v for v in history["versions"] if v["version"] == history["current_version"]), None)
        if (
            current is None
            or current.get("candidate_group_id") != self.group_id
            or target.get("candidate_group_id") != self.group_id
            or _manually_selected(history, self.queued_at)
            or any(
                v.get("candidate_group_id") == self.group_id and (v.get("evaluation") or {}).get("auto_selected")
                for v in history["versions"]
            )
        ):
            raise SelectionSuperseded


candidate_pick = ContextVar[CandidatePick | None]("candidate_pick", default=None)


def _manually_selected(history: dict, queued_at: datetime) -> bool:
    manual = history.get("manual_selection_at")
    if not manual:
        return False
    if queued_at.tzinfo is None:
        queued_at = queued_at.replace(tzinfo=UTC)
    return datetime.fromisoformat(manual) >= queued_at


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
        if _manually_selected(history, datetime.fromisoformat(self.queued_at)):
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
    async def set_evaluation(root: Path, task: dict[str, Any], material_id: str, record: MediaEvaluationRecord) -> bool:
        from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
        from lib.db import async_session_factory
        from lib.db.repositories.material_repo import MaterialRepository
        from lib.infra.async_thread import run_sync_transaction
        from lib.material.global_library import library_entry_lock
        from lib.material.materials import INDEX, read_index, write_index

        evaluation = record.model_dump(mode="json")
        if task["scope_kind"] == "global":
            async with library_entry_lock(material_id), async_session_factory() as session:
                row = await MaterialRepository(session).get(material_id)
                if (row.generation_params or {}).get("evaluation") is not None:
                    return False
                row.generation_params = {**(row.generation_params or {}), "evaluation": evaluation}
                await session.commit()
            return True

        def update() -> bool:
            with project_metadata_lock(root), formal_write_transaction(root / INDEX):
                items = read_index(root)
                for index, item in enumerate(items):
                    if item.id == material_id and (item.generation_params or {}).get("evaluation") is None:
                        items[index] = item.changed(
                            generation_params={**(item.generation_params or {}), "evaluation": evaluation}
                        )
                        write_index(root, items)
                        return True
                return False

        return await run_sync_transaction(update)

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
            root = await asyncio.to_thread(get_project_manager().resolve_live_project_path, task["project_name"])
            if root is None:
                return None
            try:
                records = await asyncio.to_thread(read_index, root)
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
