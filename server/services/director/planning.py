"""导演台提案只读正式分镜，绝不保存草稿。付费文本入口与免费模板入口分离。"""

import asyncio
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from lib.backends.providers import CallPurpose
from lib.backends.text_backends.base import TextGenerationRequest, TextOutputTruncatedError, TextTaskType
from lib.backends.text_generator import TextGenerator
from lib.director.composition import CompositionRef
from lib.director.continuity import ContinuityWarning, check_continuity
from lib.director.planning import blocking_prompt, parse_proposal, template_scene
from lib.director.scene import DirectorScene
from lib.infra.api_errors import BadGatewayError, ConflictError, UnprocessableError
from lib.script.script_models import item_duration
from lib.script.script_skeleton import resolve_script_kind
from lib.script.storyboard_sequence import get_storyboard_items
from server.services.director.scenes import DirectorState, DraftVersion, Shot, read_state, require_enabled


class TextProposalRequest(DraftVersion):
    expected_script_fingerprint: str = Field(min_length=1, max_length=128)
    include_previous: bool = False
    confirmed: bool

    @field_validator("confirmed")
    @classmethod
    def require_confirmation(cls, value: bool) -> bool:
        if not value:
            raise ValueError("explicit confirmation required")
        return value


class Proposal(BaseModel):
    scene: DirectorScene
    warnings: list[ContinuityWarning]
    compared_previous: bool
    revision: int
    binding_token: str
    script_fingerprint: str
    stale: bool = False


@dataclass(frozen=True)
class _Context:
    state: DirectorState
    item: dict[str, Any]
    duration_ms: int
    previous: DirectorScene | None

    def proposal(self, scene: DirectorScene, *, stale: bool = False) -> Proposal:
        return Proposal(
            scene=scene,
            warnings=check_continuity(scene, self.previous),
            compared_previous=self.previous is not None,
            revision=self.state.revision,
            binding_token=self.state.binding_token,
            script_fingerprint=self.state.script_fingerprint,
            stale=stale,
        )


def _context(shot: Shot, request: TextProposalRequest | None = None) -> _Context:
    require_enabled()
    with shot.open() as bound:
        state = bound.state()
        if request:
            bound.check_version(request)
            if state.script_fingerprint != request.expected_script_fingerprint:
                raise ConflictError("director_conflict")
            if bound.missing:
                raise UnprocessableError("director_assets_invalid", names=", ".join(bound.missing))
        # 邻镜从同一份正式剧本解析。只读已应用的快照，不接受任意资源 ID 或用户提供的文件。
        items, id_field, *_ = get_storyboard_items(bound.script)
        index = next(
            i for i, item in enumerate(items) if isinstance(item, dict) and item.get(id_field) == shot.resource_id
        )
        previous = None
        if index and isinstance(items[index - 1], dict) and "composition_ref" in items[index - 1]:
            try:
                ref = CompositionRef.model_validate(items[index - 1]["composition_ref"])
            except ValidationError as exc:
                raise ConflictError("director_snapshot_invalid") from exc
            previous = bound.store.read_snapshot(ref.scene_digest)
            # 应用时指定的拍摄机位可以不同于快照保存时的活动机位。
            if not any(camera.id == ref.camera_id for camera in previous.cameras):
                raise ConflictError("director_snapshot_invalid")
            previous = previous.model_copy(update={"active_camera_id": ref.camera_id})
        duration_ms = 1000 * item_duration(resolve_script_kind(bound.script), bound.item)
        return _Context(state, bound.item, duration_ms, previous)


def propose_director_scene(project_name: str, episode: int, resource_id: str, *, template: str) -> Proposal:
    """Web 和 MCP 共用的同步免费入口。仅 single、dialogue、reverse、trio。"""
    context = _context(Shot(project_name, episode, resource_id))
    try:
        scene = template_scene(template, context.state.assets, context.state.aspect_ratio, context.previous)
    except ValueError as exc:
        raise UnprocessableError("request_invalid") from exc
    return context.proposal(scene)


def inspect_scene(shot: Shot, scene: DirectorScene) -> Proposal:
    context = _context(shot)
    if scene.aspect_ratio != context.state.aspect_ratio:
        raise ConflictError("director_conflict")
    result = context.proposal(scene)
    for obj in scene.objects:
        if obj.kind == "actor" and not obj.hidden and obj.asset and obj.asset.name not in context.state.assets:
            result.warnings.append(ContinuityWarning(code="identity_changed", subjects=[obj.asset.name]))
    return result


def _finish_text(shot: Shot, context: _Context, text: str) -> Proposal:
    base = context.state
    try:
        scene = parse_proposal(text, base.assets, base.aspect_ratio, context.duration_ms)
    except ValueError as exc:
        raise BadGatewayError("connectivity_error_invalid_response") from exc
    current = read_state(shot)
    stale = (
        not current.enabled
        or current.binding_token != base.binding_token
        or current.revision != base.revision
        or current.script_fingerprint != base.script_fingerprint
        or current.assets != base.assets
        or current.aspect_ratio != base.aspect_ratio
    )
    return context.proposal(scene, stale=stale)


async def propose_with_text(shot: Shot, request: TextProposalRequest) -> Proposal:
    context = await asyncio.to_thread(_context, shot, request)
    prompt = blocking_prompt(
        context.item,
        context.state.assets,
        context.state.aspect_ratio,
        context.duration_ms,
        context.previous if request.include_previous else None,
    )
    generator = await TextGenerator.create(
        TextTaskType.SCRIPT, project_name=shot.project_name, purpose=CallPurpose.SCRIPT_GENERATION
    )
    try:
        result = await generator.generate(
            TextGenerationRequest(prompt=prompt, max_output_tokens=8192, task_type="director_blocking"),
            project_name=shot.project_name,
            require_complete=True,
        )
    except TextOutputTruncatedError as exc:
        raise BadGatewayError("text_output_truncated", model=exc.model) from exc
    return await asyncio.to_thread(_finish_text, shot, context, result.text)
