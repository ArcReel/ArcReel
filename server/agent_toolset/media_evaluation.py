import asyncio
import mimetypes
from contextlib import ExitStack
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field

from arcreel_catalog_core import DecisionFacts
from lib.backends.decision_backends import (
    BinaryQuestion,
    ChoiceQuestion,
    DecisionMediaSlot,
    DecisionRequest,
    ScoreQuestion,
)
from lib.backends.decision_backends.base import Question
from lib.infra.api_errors import ApiError
from lib.infra.ffmpeg import ffmpeg_executable, local_file_input
from lib.infra.media_probe import probe_video_frame_times
from lib.infra.subprocess_deadline import run_with_deadline
from lib.material import global_materials, materials
from lib.material.global_library import ensure_global_material_file
from lib.material.work_files import ensure_work_file, hold_work_file
from lib.video_review.contact_sheet import build_contact_sheets
from lib.video_review.signals import detect_signals
from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolRisk
from server.agent_toolset.materials import Input, Material, Target, _safe, _target_file
from server.services import decision_service
from server.services.media_evaluation.references import jpeg
from server.services.runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolRequest, tool_problem

Text = Annotated[str, Field(min_length=1)]


class Binary(Input):
    kind: Literal["binary"]
    instructions: Text


class Choice(Input):
    kind: Literal["choice"]
    instructions: Text
    choices: dict[Text, Text] = Field(min_length=2)


class Score(Input):
    kind: Literal["score"]
    instructions: Text
    levels: list[Text] = Field(min_length=2, description="按分数从低到高排列的评分标准")


class EvaluateMediaRequest(Input):
    targets: list[Annotated[Target | Material, Field(discriminator="kind")]] = Field(min_length=1, max_length=32)
    questions: dict[Text, Annotated[Binary | Choice | Score, Field(discriminator="kind")]] = Field(
        min_length=1, description="问题名到问题的映射。每个目标分别回答所有问题。"
    )
    context: str = Field(default="", description="共享的剧情、商品特征或验收标准")


def _question(q: Binary | Choice | Score, slots: tuple[str, ...]) -> Question:
    if isinstance(q, Choice):
        return ChoiceQuestion(q.instructions, q.choices, slots)
    if isinstance(q, Score):
        return ScoreQuestion(q.instructions, tuple(q.levels), slots)
    return BinaryQuestion(q.instructions, slots)


async def _silent_clip(path: Path) -> bytes:
    result = await run_with_deadline(
        [
            await asyncio.to_thread(ffmpeg_executable),
            "-nostdin",
            *local_file_input(path),
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-f",
            "mp4",
            "pipe:1",
        ],
        capture_stdout=True,
        deadline_seconds=30,
    )
    if result.returncode:
        raise ValueError("无法提取视频画面")
    return result.stdout


async def _media_slots(path: Path, caps: DecisionFacts, row: dict[str, Any]) -> list[DecisionMediaSlot]:
    name = f"target{row['index']}"
    kind = materials.media_type_for(path.suffix.lower())
    row["media_type"] = kind
    if kind == "audio" and caps.audio_input:
        mime = await asyncio.to_thread(mimetypes.guess_file_type, path)
        return [DecisionMediaSlot(name, "audio", await asyncio.to_thread(path.read_bytes), mime[0] or "audio/mpeg")]
    if kind == "image" and caps.image_input:
        return [DecisionMediaSlot(name, "image", await asyncio.to_thread(jpeg, path), "image/jpeg")]
    if kind != "video" or not (caps.video_input or caps.image_input):
        raise ValueError(f"当前决策模型不支持 {kind}")
    times = await probe_video_frame_times(path)
    signals = await detect_signals(path, times)
    row["signals"] = signals.to_json()
    if caps.video_input:
        data = path if caps.audio_input else await _silent_clip(path)
        return [DecisionMediaSlot(name, "video", data, "video/mp4")]
    sheets = await build_contact_sheets(
        path,
        unit_id=name,
        version=row.get("version") or 0,
        frames=12,
        frame_times=times,
        max_sheets=1,
        annotate_signals=False,
    )
    return [DecisionMediaSlot(f"{name}_sheet{i}", "image", sheet.jpeg, "image/jpeg") for i, sheet in enumerate(sheets)]


def supports_media_evaluation(caps: DecisionFacts) -> bool:
    return bool((caps.image_input or caps.video_input or caps.audio_input) and caps.question_kinds)


async def evaluate_media(
    request: ToolRequest[EvaluateMediaRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[dict]:
    service = decision_service.active
    if (
        service is None
        or (model := await service.current_target()) is None
        or not supports_media_evaluation(model.capabilities)
    ):
        return tool_problem("没有可用的决策模型", code="decision_unavailable")
    caps = model.capabilities
    args = request.value
    if any(q.kind not in caps.question_kinds for q in args.questions.values()):
        return tool_problem("当前决策模型不支持所请求的题型")
    project = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    rows: list[dict[str, Any]] = []
    slots: list[DecisionMediaSlot] = []
    questions: dict[str, Question] = {}
    context = [args.context]
    with ExitStack() as files:
        for index, target in enumerate(args.targets, 1):
            row: dict[str, Any] = {"index": index}
            root = project
            try:
                if isinstance(target, Target):
                    rel, row["version"] = await asyncio.to_thread(_target_file, root, target)
                elif target.scope == "global":
                    root = scope.data_root
                    rel = (await global_materials.get_global_material(target.material_id)).relative_path
                else:
                    rel = (
                        await asyncio.to_thread(materials.get_project_material, root, target.material_id)
                    ).relative_path
                path = await asyncio.to_thread(_safe, root, rel)
                files.enter_context(hold_work_file(path))
                if isinstance(target, Material) and target.scope == "global":
                    await ensure_global_material_file(root, rel)
                else:
                    await ensure_work_file(root, rel)
                media = await _media_slots(path, caps, row)
            except ValueError, OSError, LookupError, RuntimeError, ApiError:
                return tool_problem(f"无法读取目标 {index}，请检查目标版本和当前决策模型支持的媒体类型")
            slots.extend(media)
            ids = tuple(slot.slot_id for slot in media)
            for key, q in args.questions.items():
                questions[f"t{index}_{key}"] = _question(q, ids)
            rows.append(row)
        if any("signals" in row for row in rows) and not (caps.video_input and caps.audio_input):
            context.append("Video audio unavailable. Do not infer spoken content from pictures.")
        response = await service.decide(
            DecisionRequest(tuple(slots), "\n".join(context), questions, "low" if "low" in caps.resolutions else None),
            project_name=scope.project_name,
            user_id=caller.user_id,
            expected_target=model,
        )
    if response is None:
        return tool_problem("决策模型已变更，请重新获取工具列表", code="decision_unavailable")
    if response.blocked_reason:
        return tool_problem("决策模型拒绝评估", code="decision_blocked")
    for row in rows:
        row["answers"] = {key: asdict(response.answers[f"t{row['index']}_{key}"]) for key in args.questions}
    return ToolOutcome(value={"items": rows})


EVALUATE_MEDIA = ToolDeclaration(
    name="evaluate_media",
    description="按剧情或商品要求自定问题，只读评估最多 32 个目标或素材，按输入顺序返回概率、选项或分数及视频检测信号。调用决策模型可能计费。后台评估或自动优选仍为 pending 时，稍后用 list_resource_versions 或 list_materials 免费查询。",
    risk=ToolRisk.READ_ONLY,
    migration=BLOCKED,
    request_model=EvaluateMediaRequest,
    domain_key="evaluation",
    handler=evaluate_media,
)


@lru_cache(maxsize=32)
def evaluation_schema(caps: DecisionFacts) -> tuple[str, dict[str, Any]]:
    schema = EVALUATE_MEDIA.input_schema
    props = schema["properties"]
    kinds = props["questions"]["additionalProperties"]
    mapping = kinds["discriminator"]["mapping"]
    for kind, ref in list(mapping.items()):
        if kind not in caps.question_kinds:
            del mapping[kind]
            del schema["$defs"][ref.rsplit("/", 1)[1]]
    kinds["oneOf"] = [{"$ref": ref} for ref in mapping.values()]
    media = []
    if caps.image_input:
        media.append("image")
    if caps.video_input:
        media.append("video（可读取原有音轨）" if caps.audio_input else "video（静音画面和检测信号）")
    elif caps.image_input:
        media.append("video（带时间戳的联系表，仅筛查画面，不能核实台词）")
    if caps.audio_input:
        media.append("audio")
    description = f"支持输入：{'、'.join(media)}。题型：{'、'.join(mapping)}。"
    props["targets"]["description"] = description
    return description, schema
