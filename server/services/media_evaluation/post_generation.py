import asyncio
import io
import shutil
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from PIL import Image

from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.backends.decision_backends import DecisionMediaSlot
from lib.db import async_session_factory
from lib.db.models.task import Task
from lib.db.repositories.material_repo import MaterialRepository
from lib.generation.result_sink import CandidatePick, MaterialSink, SelectionSuperseded, candidate_pick
from lib.generation.task_terminal_events import TERMINAL_TASK_STATUSES
from lib.generation.user_events import emit_user_event
from lib.infra.async_thread import run_sync_transaction
from lib.infra.ffmpeg import ffmpeg_executable, local_file_input
from lib.infra.media_probe import probe_video_frame_times
from lib.infra.path_safety import safe_join
from lib.infra.subprocess_deadline import run_with_deadline
from lib.material.materials import read_index
from lib.material.work_files import hold_work_file
from lib.project.project_change_hints import emit_project_change_batch, project_change_source
from lib.project.project_manager import get_project_manager
from lib.video_review.contact_sheet import build_contact_sheets
from lib.video_review.signals import detect_signals
from lib.video_runtime.decision import EffectiveDecisionTarget
from server.services.currency.non_typed_media_restore import restore_non_typed_media_resource
from server.services.currency.typed_media_restore import restore_typed_media_resource
from server.services.decision_service import DecisionService
from server.services.media_evaluation.rubrics import InputMode, evaluation_record, evaluation_request

_VIDEO = {"videos", "reference_videos"}


@dataclass(frozen=True)
class SavedMedia:
    root: Path
    task: Task
    kind: str
    resource_id: str
    version: int
    material: bool

    @classmethod
    async def resolve(cls, task: Task):
        result = task.result_json or {}
        pm = get_project_manager()
        root = await asyncio.to_thread(pm.get_project_path, task.project_name) if task.project_name else pm.data_root
        return cls(
            root,
            task,
            result.get("resource_type", ""),
            result.get("material_id") or result["resource_id"],
            result.get("version") or 1,
            bool(result.get("material_id")),
        )

    async def recorded(self) -> bool:
        if not self.material:
            return (
                await asyncio.to_thread(
                    VersionManager(self.root).get_evaluation, self.kind, self.resource_id, self.version
                )
                is not None
            )
        if self.task.scope_kind == "global":
            async with async_session_factory() as session:
                row = await MaterialRepository(session).get(self.resource_id)
                return (row.generation_params or {}).get("evaluation") is not None
        items = await asyncio.to_thread(read_index, self.root)
        item = next(i for i in items if i.id == self.resource_id)
        return (item.generation_params or {}).get("evaluation") is not None

    def snapshot(self, path: Path) -> list[str] | None:
        dialogue = None
        if self.material:
            source = safe_join(self.root, (self.task.result_json or {})["file_path"])
        else:
            vm = VersionManager(self.root)
            file = vm.get_version_metadata(self.kind, self.resource_id, self.version, "file")
            source = vm.resolve_snapshot_path(self.root, self.kind, file)
            if self.kind in _VIDEO:
                try:
                    facts = VideoArtifactCurrencyFacts.from_dict(
                        vm.get_version_metadata(self.kind, self.resource_id, self.version, "artifact_video_currency")
                    )
                except ValueError:
                    facts = None
                if facts:
                    inputs = cast(dict[str, Any], facts.speech_basis.to_evidence_dict()["inputs"])
                    if inputs.get("mode") == "character_speech":
                        dialogue = [u["text"] for u in inputs["utterances"]]
                    elif inputs.get("mode") in ("silent", "narrator_voiceover"):
                        dialogue = []
        with hold_work_file(source):
            shutil.copyfile(source, path)
        return dialogue

    async def save(self, record: MediaEvaluationRecord) -> bool:
        if self.material:
            return await MaterialSink.set_evaluation(
                self.root, {"scope_kind": self.task.scope_kind}, self.resource_id, record
            )
        return await run_sync_transaction(
            VersionManager(self.root).put_evaluation_once, self.kind, self.resource_id, self.version, record
        )


def notify_evaluation(task: Task) -> None:
    if project := task.project_name:
        emit_project_change_batch(
            project,
            [
                {
                    "entity_type": "project",
                    "entity_id": project,
                    "action": "updated",
                    "fields": ["evaluation", "materials"],
                    "label": task.resource_id,
                    "important": False,
                }
            ],
            source="worker",
        )
    elif material_id := (task.result_json or {}).get("material_id"):
        emit_user_event(
            task.user_id, {"entity_type": "material", "action": "material_updated", "entity_id": material_id}
        )


def _jpeg(path: Path) -> bytes:
    with Image.open(path) as image:
        image.thumbnail((768, 768))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=85)
        return buffer.getvalue()


async def evaluate_media(
    service: DecisionService,
    target: EffectiveDecisionTarget,
    path: Path,
    *,
    video: bool,
    dialogue: list[str] | None,
    task: Task,
    mark_sending: Callable[[], Awaitable[bool]],
) -> MediaEvaluationRecord | None:
    caps = target.capabilities
    signals = None
    times: Sequence[float] = ()
    mode: InputMode
    if video:
        times = await probe_video_frame_times(path)
        signals = await detect_signals(path, times)
        if (
            caps.video_input
            and signals.duration_seconds <= 60
            and (await asyncio.to_thread(path.stat)).st_size <= 16 * 1024 * 1024
        ):
            if caps.audio_input and signals.audio_state in ("sound", "silent"):
                mode = "native_av"
            else:
                mode = "native_visual"
                if signals.audio_state != "absent":
                    output = path.with_name("visual.mp4")
                    result = await run_with_deadline(
                        [
                            await asyncio.to_thread(ffmpeg_executable),
                            "-nostdin",
                            *local_file_input(path),
                            "-map",
                            "0:v:0",
                            "-c:v",
                            "copy",
                            "-an",
                            str(output),
                        ],
                        deadline_seconds=60,
                    )
                    if result.returncode:
                        raise ValueError("Could not remux video")
                    path = output
            slot = DecisionMediaSlot("clip", "video", path, "video/mp4")
        elif caps.image_input:
            mode = "contact_sheet"
            (sheet,) = await build_contact_sheets(
                path, unit_id="", version=0, frames=12, frame_times=times, max_sheets=1, annotate_signals=False
            )
            slot = DecisionMediaSlot("sheet0", "image", sheet.jpeg, "image/jpeg")
        else:
            return None
    elif caps.image_input:
        mode = "image"
        slot = DecisionMediaSlot("image", "image", await asyncio.to_thread(_jpeg, path), "image/jpeg")
    else:
        return None
    result_data = task.result_json or {}
    purpose = (
        "material"
        if result_data.get("material_id")
        else "storyboard"
        if result_data.get("resource_type") == "storyboards"
        else "asset_sheet"
    )
    resolution = "low" if video else "medium"
    request = evaluation_request(
        slot,
        signals,
        dialogue,
        mode=mode,
        purpose=purpose,
        resolution=resolution if resolution in caps.resolutions else None,
    )
    if not await mark_sending():
        return None
    async with asyncio.timeout(120):
        response = await service.decide(
            request,
            project_name=task.project_name,
            user_id=task.user_id,
            segment_id=task.resource_id,
            evaluation_task_id=task.task_id,
            expected_target=target,
        )
    if response is None or response.blocked_reason:
        return None
    return evaluation_record(response, signals, mode=mode, model=target.pair_key, dialogue=dialogue, pts=times)


def best_candidate(tasks: list[Task], history: dict) -> int | None:
    if any(t.status not in TERMINAL_TASK_STATUSES for t in tasks):
        return None
    succeeded = {(t.result_json or {}).get("version") for t in tasks if t.status == "succeeded"} - {None}
    if len(succeeded) < 2:
        return None
    ranked = []
    profiles = set()
    all_uncertain = True
    for row in history["versions"]:
        if row.get("candidate_group_id") != tasks[0].candidate_group_id or row["version"] not in succeeded:
            continue
        if not row.get("evaluation"):
            continue
        evaluation = MediaEvaluationRecord.model_validate(row["evaluation"])
        if evaluation.auto_selected:
            return None
        if evaluation.verdict != "defect" and evaluation.score is not None:
            profiles.add((evaluation.rubric_version, evaluation.input_mode, evaluation.model))
            tier = (
                2
                if evaluation.verdict == "pass" and not evaluation.low_confidence
                else 1
                if evaluation.verdict == "trim_recoverable"
                else 0
            )
            all_uncertain &= evaluation.low_confidence
            ranked.append((tier, round(evaluation.score, 4), -row["candidate_index"], row["version"]))
    if len(profiles) != 1 or (
        all_uncertain and round(max(r[1] for r in ranked) - min(r[1] for r in ranked), 4) <= 0.15
    ):
        return None
    return max(ranked)[-1]


async def select_candidate(tasks: list[Task]) -> bool:
    completed = next((t for t in tasks if t.status == "succeeded" and (t.result_json or {}).get("version")), None)
    if not completed or not completed.project_name or not completed.candidate_group_id or not completed.result_json:
        return False
    project = completed.project_name
    kind = completed.result_json["resource_type"]
    resource_id = completed.result_json["resource_id"]
    pm = get_project_manager()
    vm = VersionManager(await asyncio.to_thread(pm.get_project_path, project))
    history = await asyncio.to_thread(vm.get_versions, kind, resource_id)
    winner = best_candidate(tasks, history)
    if winner is None:
        return False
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
        return False
    return True
