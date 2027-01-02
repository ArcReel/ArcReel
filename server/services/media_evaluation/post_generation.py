import asyncio
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

from arcreel_catalog_core import DecisionFacts
from lib.artifacts.artifact_version_provenance import IMAGE_ARTIFACT_BASIS_FIELD
from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.artifacts.video_artifact_facts import VideoArtifactCurrencyFacts
from lib.backends.decision_backends import DecisionMediaSlot
from lib.db import async_session_factory
from lib.db.models.material import GlobalMaterial
from lib.db.models.task import Task
from lib.db.repositories.material_repo import MaterialRepository
from lib.generation.result_sink import CandidatePick, MaterialSink, SelectionSuperseded, candidate_pick
from lib.generation.task_terminal_events import TERMINAL_TASK_STATUSES
from lib.generation.user_events import emit_user_event
from lib.infra.api_errors import BadRequestError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.ffmpeg import ffmpeg_executable, local_file_input
from lib.infra.media_probe import probe_video_frame_times
from lib.infra.path_safety import safe_join
from lib.infra.subprocess_deadline import run_with_deadline
from lib.material.materials import MaterialRecord, read_index
from lib.material.work_files import ensure_work_file, hold_work_file
from lib.project.asset_derivatives import derivative_asset_type_for_resource, derivative_task_type
from lib.project.project_change_hints import emit_project_change_batch, project_change_source
from lib.project.project_manager import get_project_manager
from lib.telemetry.client import telemetry
from lib.video_review.contact_sheet import build_contact_sheets
from lib.video_review.signals import signal_cache_path, signals_for
from lib.video_runtime.decision import EffectiveDecisionTarget
from server.services.currency.non_typed_media_restore import restore_non_typed_media_resource
from server.services.currency.typed_media_restore import restore_typed_media_resource
from server.services.decision_service import DecisionService
from server.services.media_evaluation.references import asset_view_anchor, jpeg, reference_images
from server.services.media_evaluation.rubrics import (
    InputMode,
    asset_view_pack_records,
    asset_view_pack_request,
    evaluation_record,
    evaluation_request,
)

_VIDEO = {"videos", "reference_videos"}


@dataclass(frozen=True)
class EvaluationGrounding:
    purpose: str
    intent: dict[str, Any]
    references: tuple[tuple[str, str, bytes], ...] = ()
    speech_mode: str = "unknown"
    dialogue: list[str] | None = None
    audio_disabled: bool = False
    signal_cache_file: Path | None = None


def _reference_limit(caps: DecisionFacts, *, native_video: bool) -> int:
    if not caps.image_input:
        return 0
    limit = min(caps.max_images_per_question or 4, caps.max_images_per_request or 4)
    return max(0, min(3, limit - int(not native_video)))


@dataclass(frozen=True)
class CommittedViewEntry:
    slot: str
    resource_type: str
    resource_id: str
    version: int


def _version_record_from_histories(
    histories: dict[str, dict[str, Any]],
    resource_type: str,
    resource_id: str,
    version: int,
) -> dict[str, Any] | None:
    resource_data = histories.get(resource_type, {}).get(resource_id)
    if not resource_data:
        return None
    return next((row for row in resource_data.get("versions", []) if row.get("version") == version), None)


def committed_view_entries(task: Task) -> list[CommittedViewEntry]:
    raw = (task.result_json or {}).get("committed_views")
    if not isinstance(raw, list):
        return []
    return [
        CommittedViewEntry(
            slot=item["slot"],
            resource_type=item["resource_type"],
            resource_id=item["resource_id"],
            version=item["version"],
        )
        for item in raw
        if (
            isinstance(item, dict)
            and isinstance(item.get("slot"), str)
            and isinstance(item.get("resource_type"), str)
            and isinstance(item.get("resource_id"), str)
            and isinstance(item.get("version"), int)
        )
    ]


@dataclass(frozen=True)
class SavedMedia:
    root: Path
    task: Task
    kind: str
    resource_id: str
    version: int
    material: MaterialRecord | GlobalMaterial | None

    @classmethod
    async def resolve(cls, task: Task):
        result = task.result_json or {}
        pm = get_project_manager()
        root = await asyncio.to_thread(pm.get_project_path, task.project_name) if task.project_name else pm.data_root
        item = None
        if material_id := result.get("material_id"):
            if task.scope_kind == "global":
                async with async_session_factory() as session:
                    item = await MaterialRepository(session).get(material_id)
            else:
                items = await asyncio.to_thread(read_index, root)
                item = next(i for i in items if i.id == material_id)
        return cls(
            root,
            task,
            result.get("resource_type", ""),
            result.get("material_id") or result["resource_id"],
            result.get("version") or 1,
            item,
        )

    async def recorded(self) -> bool:
        if self.material is None:
            entries = committed_view_entries(self.task)
            if len(entries) > 1:

                def _all_recorded() -> bool:
                    vm = VersionManager(self.root)
                    for entry in entries:
                        if entry.resource_type not in vm.RESOURCE_TYPES:
                            raise BadRequestError("unsupported_resource_type", resource_type=entry.resource_type)
                    histories = vm.resource_records((e.resource_type, e.resource_id) for e in entries)
                    for entry in entries:
                        row = _version_record_from_histories(
                            histories, entry.resource_type, entry.resource_id, entry.version
                        )
                        raw = row.get("evaluation") if row else None
                        if raw is None:
                            return False
                        MediaEvaluationRecord.model_validate(raw)
                    return True

                return await asyncio.to_thread(_all_recorded)
            return (
                await asyncio.to_thread(
                    VersionManager(self.root).get_evaluation, self.kind, self.resource_id, self.version
                )
                is not None
            )
        return (self.material.generation_params or {}).get("evaluation") is not None

    async def snapshot(self, path: Path, caps: DecisionFacts) -> EvaluationGrounding:
        source, grounding = await run_sync_transaction(self._snapshot_source, caps)
        # 排队时历史版本可能已被淘汰。先登记租约，再取回该版本并复制。
        with hold_work_file(source):
            if self.material is None:
                await ensure_work_file(self.root, source.relative_to(self.root).as_posix())
            if self.task.media_type == "video":
                await run_sync_transaction(shutil.copy2, source, path)
            else:
                await run_sync_transaction(shutil.copyfile, source, path)
        return grounding

    def _snapshot_source(self, caps: DecisionFacts) -> tuple[Path, EvaluationGrounding]:
        if self.material:
            source = safe_join(self.root, self.material.relative_path)
            params = self.material.generation_params or {}
            intent = {"prompt": self.material.prompt or params.get("prompt")}
            intent.update({k: params[k] for k in ("aspect_ratio", "duration") if k in params})
            if params.get("duration_seconds") is not None:
                intent["duration"] = params["duration_seconds"]
            grounding = EvaluationGrounding("material", intent, audio_disabled=params.get("generate_audio") is False)
        else:
            vm = VersionManager(self.root)
            rows = vm.get_versions(self.kind, self.resource_id)["versions"]
            record = next(row for row in rows if row["version"] == self.version)
            source = vm.resolve_snapshot_path(self.root, self.kind, record["file"])
            limit = _reference_limit(caps, native_video=self.kind in _VIDEO and caps.video_input)
            grounding = self._video(vm, record, limit) if self.kind in _VIDEO else self._image(vm, record, limit)
        if self.task.media_type == "video":
            grounding = replace(grounding, signal_cache_file=signal_cache_path(source))
        return source, grounding

    def _image(self, vm: VersionManager, record: dict, limit: int) -> EvaluationGrounding:
        basis = record.get(IMAGE_ARTIFACT_BASIS_FIELD) or {}
        inputs = basis.get("inputs") or {}
        refs = inputs.get("references") or []
        edit_sources = [ref for ref in refs if ref.get("role") == "edit_source"]
        canvas = inputs.get("canvas") or {}
        asset = inputs.get("asset") or {}
        task_prompt = (self.task.payload_json or {}).get("prompt")
        prompt = record.get("prompt") or task_prompt
        intent: dict[str, Any]
        if edit_sources or self.task.task_type == "image_edit":
            purpose = "image_edit"
            refs = edit_sources[:1]
            instruction = task_prompt or prompt or asset.get("description") or inputs.get("image_prompt")
            intent = {"edit_instruction": instruction, "aspect_ratio": canvas.get("aspect_ratio")}
        elif basis.get("kind") == "artifact-visual/asset-view":
            purpose = "asset_view"
            anchor = asset_view_anchor(vm, self.resource_id, inputs.get("source")) if limit > 0 else None
            intent = {
                "asset_type": inputs.get("type"),
                "view_slot": inputs.get("slot"),
                "description": inputs.get("description"),
                "aspect_ratio": inputs.get("aspect_ratio"),
            }
            return EvaluationGrounding(purpose, {k: v for k, v in intent.items() if v}, (anchor,) if anchor else ())
        elif basis.get("kind") == "artifact-visual/asset-sheet":
            purpose = "asset_sheet"
            if asset_type := derivative_asset_type_for_resource(self.kind):
                purpose = derivative_task_type(asset_type)
                limit = min(limit, 1)
            intent = {"asset": asset, "canvas": canvas}
        elif basis.get("kind") == "artifact-visual/grid-composite":
            purpose = "grid"
            intent = {
                "layout": inputs["layout"],
                "cells": [
                    {"cell_index": cell["cell_index"], "image_prompt": cell["image_prompt"]} for cell in inputs["cells"]
                ],
            }
        else:
            purpose = "storyboard"
            intent = {
                "image_prompt": inputs.get("image_prompt") or (inputs.get("cell") or {}).get("image_prompt") or prompt,
                "canvas": canvas,
            }
        if purpose != "image_edit":
            for key in ("style", "style_description"):
                value = inputs.get(key)
                if value and (not isinstance(value, dict) or any(value.values())):
                    intent[key] = value
        references = reference_images(vm, self.kind, self.resource_id, refs, limit)
        return EvaluationGrounding(purpose, {k: v for k, v in intent.items() if v}, references)

    def _video(self, vm: VersionManager, record: dict, limit: int) -> EvaluationGrounding:
        purpose = "video_reference" if self.kind == "reference_videos" else "video_storyboard"
        try:
            facts = VideoArtifactCurrencyFacts.from_dict(record.get("artifact_video_currency"))
        except ValueError:
            return EvaluationGrounding(purpose, {"visual_prompt": record.get("prompt")})
        speech = cast(dict[str, Any], facts.speech_basis.to_evidence_dict()["inputs"])
        mode = speech.get("mode") or "unknown"
        dialogue = None
        if mode == "character_speech":
            dialogue = [u["text"] for u in speech["utterances"]]
        elif mode in ("narrator_voiceover", "silent"):
            dialogue = []
        visual = cast(dict[str, Any], facts.visual_basis.to_evidence_dict()["inputs"])
        intent = {
            k: visual[k]
            for k in ("visual_prompt", "visual_lines", "style", "style_description", "canvas")
            if visual.get(k)
        }
        intent["request_duration_seconds"] = facts.request_duration_seconds
        key = "frames" if purpose == "video_storyboard" else "request_references"
        refs = visual.get(key, [])
        intent[key] = [{k: v for k, v in ref.items() if k != "sha256"} for ref in refs]
        references = reference_images(vm, self.kind, self.resource_id, refs, limit)
        return EvaluationGrounding(
            purpose, intent, references, mode, dialogue, audio_disabled=record.get("execution_generate_audio") is False
        )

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


async def evaluate_media(
    service: DecisionService,
    target: EffectiveDecisionTarget,
    path: Path,
    *,
    video: bool,
    grounding: EvaluationGrounding,
    task: Task,
    mark_sending: Callable[[], Awaitable[bool]],
) -> MediaEvaluationRecord | None:
    caps = target.capabilities
    if "score" not in caps.question_kinds:
        return None
    signals = None
    mode: InputMode
    if video:
        times = await probe_video_frame_times(path)
        signals, _ = await signals_for(path, times, cache_file=grounding.signal_cache_file)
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
        slot = DecisionMediaSlot(
            "image",
            "image",
            await asyncio.to_thread(jpeg, path, 1024 if grounding.purpose == "grid" else 768),
            "image/jpeg",
        )
    else:
        return None
    params = task.payload_json or {}
    audio_disabled = (
        grounding.audio_disabled
        or params.get("generate_audio") is False
        or (params.get("generation_options") or {}).get("generate_audio") is False
    )
    if mode == "contact_sheet":
        limit = _reference_limit(caps, native_video=False)
        grounding = replace(grounding, references=grounding.references[:limit])
    resolution = "low" if video else "medium"
    request = evaluation_request(
        slot,
        grounding,
        mode=mode,
        audio_disabled=audio_disabled,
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
    return evaluation_record(
        response, signals, grounding, mode=mode, model=target.pair_key, audio_disabled=audio_disabled
    )


@dataclass(frozen=True)
class ViewPackSnapshot:
    items: tuple[tuple[CommittedViewEntry, Path], ...]
    anchor: tuple[str, str, bytes] | None
    description: str
    aspect_ratio: str | None


async def snapshot_asset_view_pack(
    root: Path, entries: list[CommittedViewEntry], directory: Path, caps: DecisionFacts
) -> ViewPackSnapshot:
    """Copy unrecorded committed views and resolve their shared front anchor once."""

    def locate() -> tuple[list[tuple[CommittedViewEntry, Path]], tuple[str, str, bytes] | None, str, str | None]:
        vm = VersionManager(root)
        for entry in entries:
            if entry.resource_type not in vm.RESOURCE_TYPES:
                raise BadRequestError("unsupported_resource_type", resource_type=entry.resource_type)
        pending: list[tuple[CommittedViewEntry, Path]] = []
        anchor: tuple[str, str, bytes] | None = None
        description = ""
        aspect_ratio: str | None = None
        can_attach_anchor = _reference_limit(caps, native_video=False) > 0
        with vm.sqlite.read_session():
            histories = vm.resource_records((e.resource_type, e.resource_id) for e in entries)
            for entry in entries:
                record = _version_record_from_histories(
                    histories, entry.resource_type, entry.resource_id, entry.version
                )
                if record is None:
                    continue
                if record.get("evaluation") is not None:
                    MediaEvaluationRecord.model_validate(record["evaluation"])
                    continue
                source = vm.resolve_snapshot_path(root, entry.resource_type, record["file"])
                basis = record.get(IMAGE_ARTIFACT_BASIS_FIELD) or {}
                inputs = basis.get("inputs") or {}
                if not description and isinstance(inputs.get("description"), str):
                    description = inputs["description"]
                if not aspect_ratio and isinstance(inputs.get("aspect_ratio"), str):
                    aspect_ratio = inputs["aspect_ratio"]
                if can_attach_anchor and anchor is None:
                    anchor = asset_view_anchor(vm, entry.resource_id, inputs.get("source"))
                pending.append((entry, source))
        return pending, anchor, description, aspect_ratio

    located, anchor, description, aspect_ratio = await run_sync_transaction(locate)
    copied: list[tuple[CommittedViewEntry, Path]] = []
    for entry, source in located:
        dest = directory / f"{entry.slot}.png"
        with hold_work_file(source):
            await ensure_work_file(root, source.relative_to(root).as_posix())
            await run_sync_transaction(shutil.copyfile, source, dest)
        copied.append((entry, dest))
    return ViewPackSnapshot(tuple(copied), anchor, description, aspect_ratio)


async def evaluate_asset_views(
    service: DecisionService,
    target: EffectiveDecisionTarget,
    snapshot: ViewPackSnapshot,
    *,
    task: Task,
    mark_sending: Callable[[], Awaitable[bool]],
) -> dict[str, MediaEvaluationRecord]:
    caps = target.capabilities
    if "score" not in caps.question_kinds or not caps.image_input or not snapshot.items:
        return {}
    views: list[tuple[str, DecisionMediaSlot]] = []
    for entry, path in snapshot.items:
        data = await asyncio.to_thread(jpeg, path, 768)
        views.append((entry.slot, DecisionMediaSlot(f"view_{entry.slot}", "image", data, "image/jpeg")))
    anchor_slot = (
        DecisionMediaSlot("anchor", "image", snapshot.anchor[2], "image/jpeg") if snapshot.anchor is not None else None
    )
    resolution = "medium" if "medium" in caps.resolutions else None
    request = asset_view_pack_request(
        views,
        anchor_slot,
        description=snapshot.description,
        aspect_ratio=snapshot.aspect_ratio,
        resolution=resolution,
    )
    if not await mark_sending():
        return {}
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
        return {}
    return asset_view_pack_records(
        response,
        [entry.slot for entry, _ in snapshot.items],
        model=target.pair_key,
        references_attached=1 if anchor_slot is not None else 0,
    )


@dataclass(frozen=True)
class CandidateRanking:
    winner: int | None
    skip_reason: str | None
    candidate_count: int
    top_score: int | None
    runner_up_score: int | None
    low_confidence: bool | None
    profile: tuple[str | None, str | None] | None


def rank_candidates(tasks: list[Task], history: dict) -> CandidateRanking | None:
    if any(t.status not in TERMINAL_TASK_STATUSES for t in tasks):
        return None
    succeeded = {(t.result_json or {}).get("version") for t in tasks if t.status == "succeeded"} - {None}
    if len(succeeded) < 2:
        return None
    ranked = []
    evaluated: dict[int, MediaEvaluationRecord] = {}
    profiles = set()
    for row in history["versions"]:
        if row.get("candidate_group_id") != tasks[0].candidate_group_id or not row.get("evaluation"):
            continue
        if row["evaluation"].get("auto_selected"):
            return None
        if row["version"] not in succeeded:
            continue
        evaluation = MediaEvaluationRecord.model_validate(row["evaluation"])
        evaluated[row["version"]] = evaluation
        profiles.add((evaluation.rubric_version, evaluation.input_mode, evaluation.model))
        if evaluation.score < 50 or (evaluation.coverage or {}).get("speech_state") == "missing":
            continue
        ranked.append(
            (0 if evaluation.low_confidence else 1, evaluation.score, -row["candidate_index"], row["version"])
        )
    winner = None
    reason = None
    if len(evaluated) != len(succeeded):
        reason = "incomplete_group"
    elif len(profiles) > 1:
        reason = "incomparable_group"
    elif not ranked:
        reason = "below_floor"
    else:
        confident, score, _, version = max(ranked)
        if not confident and any(
            score - item.score <= 4
            for ver, item in evaluated.items()
            if ver != version and (item.coverage or {}).get("speech_state") != "missing"
        ):
            reason = "uncertain_tie"
        else:
            winner = version

    # Score spread includes every evaluation, even those ineligible for automatic selection.
    by_score = sorted(evaluated.values(), key=lambda item: item.score, reverse=True)
    top = by_score[0] if by_score else None
    return CandidateRanking(
        winner=winner,
        skip_reason=reason,
        candidate_count=len(succeeded),
        top_score=top.score if top and len(by_score) >= 2 else None,
        runner_up_score=by_score[1].score if len(by_score) >= 2 else None,
        low_confidence=top.low_confidence if top else None,
        profile=(top.input_mode, top.model) if top and len(profiles) == 1 else None,
    )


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
    ranking = rank_candidates(tasks, history)
    if ranking is None:
        return False
    reason = ranking.skip_reason
    winner = ranking.winner
    if winner is not None:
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
            reason = "manual_superseded"

    selected = reason is None
    if telemetry.enabled:
        profile = {}
        if ranking.profile:
            mode, model = ranking.profile
            profile = {"input_mode": mode, **telemetry.model_pair_properties(model)}
        top, runner_up = ranking.top_score, ranking.runner_up_score
        telemetry.media_evaluation(
            phase="ranked",
            project_hash=telemetry.anon_ref(project),
            target_hash=telemetry.anon_ref(resource_id),
            candidate_group_hash=telemetry.anon_ref(completed.candidate_group_id),
            resource_type=kind,
            candidate_count=ranking.candidate_count,
            **profile,
            top_score=top,
            runner_up_score=runner_up,
            score_spread=top - runner_up if top is not None and runner_up is not None else None,
            low_confidence=ranking.low_confidence,
            auto_selected=selected,
            skip_reason=reason,
        )
    return selected
