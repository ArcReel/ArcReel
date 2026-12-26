import asyncio
import io
import logging
from pathlib import Path
from typing import Any

from PIL import Image
from sqlalchemy import select

from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.backends.decision_backends import DecisionMediaSlot
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.task import Task
from lib.generation.generation_queue import BatchLifecycleEvent, add_batch_lifecycle_listener
from lib.generation.result_sink import CandidatePick, MaterialSink, SelectionSuperseded, candidate_pick
from lib.generation.task_terminal_events import TERMINAL_TASK_STATUSES
from lib.infra.media_probe import probe_video_frame_times
from lib.infra.path_safety import safe_join
from lib.material.work_files import local_work_files
from lib.project.project_change_hints import emit_project_change_batch, project_change_source
from lib.project.project_manager import get_project_manager
from lib.script.script_editor import resolve_items
from lib.speech.speech_composition import SpeechOwner, admit_script_unit
from lib.video_review.contact_sheet import build_contact_sheets
from lib.video_review.signals import detect_signals
from lib.video_runtime.decision import EffectiveDecisionTarget
from server.services.currency.non_typed_media_restore import restore_non_typed_media_resource
from server.services.currency.typed_media_restore import restore_typed_media_resource
from server.services.decision_service import DecisionService
from server.services.media_evaluation.rubrics import evaluation_record, evaluation_request

logger = logging.getLogger(__name__)
_VIDEO = {"videos", "reference_videos"}


def _jpeg(path: Path) -> bytes:
    with Image.open(path) as image:
        image.thumbnail((768, 768))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=85)
        return buffer.getvalue()


def _dialogue(task: dict[str, Any], resource_id: str) -> list[str]:
    script_file = task.get("script_file") or (task.get("payload") or {}).get("script_file")
    if not script_file:
        return []
    script = get_project_manager().load_script_readonly(task["project_name"], script_file)
    items, key, kind = resolve_items(script)
    row = next(item for item in items if str(item[key]) == resource_id)
    speech = admit_script_unit(kind, row, ignore_marker=True).preparation
    return [line.text for line in speech.utterances if line.owner == SpeechOwner.CHARACTER]


async def evaluate_media(
    service: DecisionService,
    target: EffectiveDecisionTarget,
    path: Path,
    *,
    video: bool,
    dialogue: list[str],
    project: str | None,
    user_id: str,
    resource_id: str,
    version: int,
) -> MediaEvaluationRecord | None:
    caps = target.capabilities
    signals = None
    if video:
        times = await probe_video_frame_times(path)
        signals = await detect_signals(path, times)
        if caps.video_input:
            slots = (DecisionMediaSlot("clip", "video", path, "video/mp4"),)
        elif caps.image_input:
            sheets = await build_contact_sheets(
                path, unit_id=resource_id, version=version, frames=12, frame_times=times, signals=signals
            )
            slots = tuple(
                DecisionMediaSlot(f"sheet{i}", "image", sheet.jpeg, "image/jpeg") for i, sheet in enumerate(sheets)
            )
        else:
            return None
    elif caps.image_input:
        slots = (DecisionMediaSlot("image", "image", await asyncio.to_thread(_jpeg, path), "image/jpeg"),)
    else:
        return None
    request = evaluation_request(
        slots,
        signals,
        dialogue,
        audio=caps.video_input and caps.audio_input,
        resolution="low" if "low" in caps.resolutions else None,
    )
    response = await service.decide(
        request, project_name=project, user_id=user_id, segment_id=resource_id, expected_target=target
    )
    if response is None or response.blocked_reason:
        logger.warning("Media evaluation skipped: decision unavailable or blocked")
        return None
    return evaluation_record(response, signals, has_dialogue=bool(dialogue))


async def evaluate_saved(service: DecisionService, task: dict[str, Any], result: dict[str, Any]) -> None:
    try:
        async with asyncio.timeout(5.0):
            kind = result.get("resource_type", "")
            material = result.get("material_id")
            if not material and (not result.get("version") or kind == "audio"):
                return
            target = await service.current_target()
            if target is None:
                return
            project = task.get("project_name")
            pm = get_project_manager()
            root = await asyncio.to_thread(pm.get_project_path, project) if project else pm.data_root
            versions = VersionManager(root)
            video = kind in _VIDEO or task.get("task_type") == "free_video"
            resource_id = material or result["resource_id"]
            version = result.get("version", 1)
            if material:
                path = await asyncio.to_thread(safe_join, root, result["file_path"])
            else:
                file = await asyncio.to_thread(versions.get_version_metadata, kind, resource_id, version, "file")
                path = await asyncio.to_thread(versions.resolve_snapshot_path, root, kind, file)
            dialogue = await asyncio.to_thread(_dialogue, task, resource_id) if video and not material else []
            async with local_work_files(root, [str(path.relative_to(root))] if project else []):
                record = await evaluate_media(
                    service,
                    target,
                    path,
                    video=video,
                    dialogue=dialogue,
                    project=project,
                    user_id=task.get("user_id", DEFAULT_USER_ID),
                    resource_id=resource_id,
                    version=version,
                )
            if record:
                if material:
                    await MaterialSink.set_evaluation(root, task, material, record)
                else:
                    saved = await asyncio.to_thread(versions.set_evaluation, kind, resource_id, version, record)
                    if saved and project:
                        emit_project_change_batch(
                            project,
                            [
                                {
                                    "entity_type": "project",
                                    "entity_id": project,
                                    "action": "updated",
                                    "fields": ["evaluation"],
                                    "label": resource_id,
                                    "important": False,
                                }
                            ],
                            source="worker",
                        )
    except Exception as exc:
        logger.warning("Media evaluation skipped after save (%s)", type(exc).__name__)


def best_candidate(tasks: list[Task], history: dict) -> int | None:
    if any(t.status not in TERMINAL_TASK_STATUSES for t in tasks):
        return None
    succeeded = {(t.result_json or {}).get("version") for t in tasks if t.status == "succeeded"} - {None}
    if len(succeeded) < 2:
        return None
    ranked = []
    for row in history["versions"]:
        if row.get("candidate_group_id") != tasks[0].candidate_group_id or row["version"] not in succeeded:
            continue
        if not row.get("evaluation"):
            continue
        evaluation = MediaEvaluationRecord.model_validate(row["evaluation"])
        if evaluation.auto_selected:
            return None
        if evaluation.verdict != "defect" and evaluation.score is not None:
            ranked.append((evaluation.verdict == "pass", evaluation.score, -row["candidate_index"], row["version"]))
    return max(ranked)[-1] if ranked else None


async def select_candidate(tasks: list[Task]) -> None:
    completed = next((t for t in tasks if t.status == "succeeded" and (t.result_json or {}).get("version")), None)
    if not completed or not completed.project_name or not completed.candidate_group_id or not completed.result_json:
        return
    project = completed.project_name
    kind = completed.result_json["resource_type"]
    resource_id = completed.result_json["resource_id"]
    pm = get_project_manager()
    vm = VersionManager(await asyncio.to_thread(pm.get_project_path, project))
    history = await asyncio.to_thread(vm.get_versions, kind, resource_id)
    winner = best_candidate(tasks, history)
    if winner is None:
        return
    pick = CandidatePick(completed.candidate_group_id, min(t.queued_at for t in tasks))
    try:
        with candidate_pick.set(pick), project_change_source("worker"):
            if kind in _VIDEO:
                await restore_typed_media_resource(
                    project_manager=pm,
                    versions=vm,
                    project_name=project,
                    resource_type=kind,
                    resource_id=resource_id,
                    version=winner,
                )
            else:
                await restore_non_typed_media_resource(
                    project_manager=pm,
                    project_name=project,
                    resource_type=kind,
                    resource_id=resource_id,
                    version=winner,
                    change_source="worker",
                    user_id=completed.user_id,
                )
    except SelectionSuperseded:
        return


async def _select_finished_group(group: str) -> None:
    try:
        async with async_session_factory() as session:
            tasks = list(await session.scalars(select(Task).where(Task.candidate_group_id == group)))
        if len(tasks) >= 2 and all(t.status in TERMINAL_TASK_STATUSES for t in tasks):
            await select_candidate(tasks)
    except Exception:
        logger.warning("Could not select evaluated candidate for group %s", group, exc_info=True)


class CandidatePicker:
    def __init__(self) -> None:
        self.pending_by_group: dict[str, set[asyncio.Task[None]]] = {}
        self.unsubscribe = add_batch_lifecycle_listener(self.on_batch)

    def on_batch(self, event: BatchLifecycleEvent) -> None:
        for group in event.candidate_group_ids:
            self._schedule(group)

    def _schedule(self, group: str) -> None:
        pending = self.pending_by_group.setdefault(group, set())

        def finished(task: asyncio.Task[None]) -> None:
            pending.discard(task)
            if not pending:
                del self.pending_by_group[group]

        task = asyncio.create_task(_select_finished_group(group))
        pending.add(task)
        task.add_done_callback(finished)

    async def stop(self) -> None:
        self.unsubscribe()
        await asyncio.gather(*(task for tasks in self.pending_by_group.values() for task in tasks))
