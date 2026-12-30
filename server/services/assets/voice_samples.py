"""角色声音样例两步工具：生成试听候选（Step 1）与确认采用为参考音频（Step 2）。

两步严格独立：
- ``generate_character_voice_sample`` 只提交 ``voice_sample`` TTS 预览任务并返回 ``task_id``，
  绝不改写 ``project.json`` 或绑定 ``reference_audio``；
- ``confirm_character_voice_sample`` 仅凭已成功的同项目同角色 ``voice_sample`` 任务 ``task_id``，
  经 ``idle_asset_write`` 将预览音频正式落盘为角色 ``reference_audio``。
"""

import asyncio
import logging
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from lib.artifacts.formal_write import project_metadata_lock
from lib.backends.voice_sources import AudioReferenceClip, DesignedVoice, PresetVoice, ReferenceVoice, VoiceSource
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import NoAvailableProviderError
from lib.generation.asset_admission import AssetResourceBusy, AssetTarget, idle_asset_write
from lib.generation.generation_queue import ActiveTaskRequestConflict
from lib.generation.generation_queue_client import TaskSpec
from lib.i18n import _ as i18n_message
from lib.infra.api_errors import BadRequestError
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.infra.path_safety import safe_exists, safe_join
from lib.project.asset_types import resolve_asset_key, validate_asset_name
from lib.project.project_change_hints import build_change_label, emit_project_change_batch, project_change_source
from lib.project.project_manager import ProjectManager
from lib.speech.audio_utils import probe_audio_duration_seconds
from lib.speech.voice_preview import (
    REFERENCE_MAX_BYTES,
    REFERENCE_MIME,
    discard_voice_upload,
    stage_voice_upload,
    staged_voice_path,
)
from lib.video_runtime.audio import AudioRuntime
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolRequest,
    model_not_in_catalog_problem,
    tool_error,
    tool_problem,
)

VOICE_SAMPLE_TEXT_MAX_LENGTH = 200


class VoiceSampleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    voice_source_kind: Literal["preset", "design", "reference"] = "preset"
    voice: str | None = Field(default=None, description="预设音色 ID，preset 必填")
    voice_description: str | None = Field(
        default=None, max_length=2000, description="设计音色的描述，省略时使用角色 voice_style"
    )
    direction: str | None = Field(default=None, max_length=1000, description="预设音色的演绎指导")
    reference_audio_path: str | None = Field(
        default=None, description="克隆用的项目内音频相对路径，至少 3 秒，最大 5 MB"
    )
    text: str = Field(
        default="", description="试听台词，预设与设计模式必填，最多 200 字。克隆模式由供应商生成试听片段。"
    )


class GenerateCharacterVoiceSampleRequest(VoiceSampleInput):
    character_name: str = Field(min_length=1, description="目标角色名")


def _read_reference(project_dir: Path, relative: str) -> tuple[str, bytes]:
    if Path(relative).is_absolute():
        raise ValueError
    path = safe_join(project_dir, relative, require_file=True)
    suffix = path.suffix.lower()
    if suffix not in REFERENCE_MIME or path.stat().st_size > REFERENCE_MAX_BYTES:
        raise ValueError
    return suffix, path.read_bytes()


async def voice_sample_payload(
    value: VoiceSampleInput,
    character: dict,
    project_dir: Path,
    upload: tuple[str, bytes] | None = None,
) -> dict[str, Any]:
    """入队时冻结描述和录音。队列只持有项目相对路径，不保存上传内容。"""
    kind = value.voice_source_kind
    if kind != "reference" and not value.text.strip():
        raise BadRequestError("prompt_text_empty")
    if len(value.text.strip()) > VOICE_SAMPLE_TEXT_MAX_LENGTH:
        raise BadRequestError("voice_sample_text_too_long", max_length=VOICE_SAMPLE_TEXT_MAX_LENGTH)
    direction = (value.direction or "").strip()
    if direction and kind != "preset":
        raise BadRequestError("narration_tts_direction_unsupported")
    if kind == "preset":
        voice = (value.voice or "").strip()
        if not voice:
            raise BadRequestError("voice_sample_voice_required")
        return {"voice": voice, **({"direction": direction} if direction else {})}
    if kind == "design":
        description = (value.voice_description or character.get("voice_style") or "").strip()
        if not description:
            raise BadRequestError("voice_sample_description_required")
        return {"voice_source_kind": kind, "voice_description": description}

    try:
        suffix, content = upload or await asyncio.to_thread(
            _read_reference, project_dir, value.reference_audio_path or ""
        )
        if suffix not in REFERENCE_MIME or len(content) > REFERENCE_MAX_BYTES:
            raise ValueError
        duration = await probe_audio_duration_seconds(content, suffix)
        if duration is None or duration < 3:
            raise ValueError
    except (ValueError, OSError) as exc:
        raise BadRequestError("voice_sample_reference_invalid") from exc
    staged = await run_sync_transaction(stage_voice_upload, project_dir, suffix, content)
    return {"voice_source_kind": kind, "reference_audio_path": staged}


def sample_source(project_dir: Path, payload: dict[str, Any]) -> VoiceSource:
    match payload.get("voice_source_kind", "preset"):
        case "design":
            return DesignedVoice(payload["voice_description"])
        case "reference":
            path = staged_voice_path(project_dir, payload["reference_audio_path"])
            return ReferenceVoice((AudioReferenceClip(path),))
        case "preset":
            return PresetVoice(payload.get("voice") or "")
        case _:
            raise ValueError("Invalid voice source")


class GenerateCharacterVoiceSampleResult(BaseModel):
    character_name: str
    task_id: str
    voice: str | None
    voice_source_kind: str
    text: str
    deduped: bool = False
    confirmed: bool = False


class ConfirmCharacterVoiceSampleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    character_name: str = Field(min_length=1, description="目标角色名")
    task_id: str = Field(
        min_length=1,
        description="已成功完成的 voice_sample 候选任务 ID（由 generate_character_voice_sample 返回）",
    )


class ConfirmCharacterVoiceSampleResult(BaseModel):
    character_name: str
    task_id: str
    reference_audio: str


async def generate_character_voice_sample(
    request: ToolRequest[GenerateCharacterVoiceSampleRequest],
    scope: ProjectScope,
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[GenerateCharacterVoiceSampleResult]:
    value = request.value
    text = value.text.strip()

    def _load() -> tuple[dict[str, Any], str, Path]:
        project = services.projects.load_project(scope.project_name)
        char_name = validate_asset_name(value.character_name)
        canonical = resolve_asset_key(project.get("characters"), char_name)
        if canonical is None:
            raise KeyError(char_name)
        return project, canonical, services.projects.get_project_path(scope.project_name)

    try:
        project, char_name, project_dir = await asyncio.to_thread(_load)
    except ValueError:
        return tool_problem(f"角色名不合法: {value.character_name!r}", code="asset_invalid_name")
    except KeyError:
        return tool_problem(
            f"角色「{value.character_name}」不存在；请先调用 get_project_context 核对角色名",
            code="character_not_found",
            action="get_project_context",
            params={"character_name": value.character_name},
        )
    except FileNotFoundError as exc:
        return tool_problem(f"项目未找到或缺 project.json: {exc}", code="project_not_found")
    except Exception as exc:
        return tool_error("generate_character_voice_sample", exc)

    try:
        resolved = await AudioRuntime(services.capabilities).read_identity(project)
        provider_id = resolved.provider_id
    except ModelNotInCatalogError as exc:
        return ToolOutcome(problem=model_not_in_catalog_problem(exc))
    except NoAvailableProviderError:
        return tool_problem(
            "未配置音频默认模型，无法生成角色声音样例；请在全局设置中配置音频供应商与默认模型",
            code="audio_default_model_not_set",
        )
    except ValueError:
        return tool_problem(
            "未配置可用的音频供应商，无法生成角色声音样例",
            code="audio_provider_not_configured",
        )
    except Exception as exc:
        return tool_error("generate_character_voice_sample", exc)

    try:
        payload = await voice_sample_payload(value, project["characters"][char_name], project_dir)
    except BadRequestError as exc:
        return tool_problem(i18n_message(exc.key, max_length=VOICE_SAMPLE_TEXT_MAX_LENGTH), code=exc.key)

    enqueued: dict[str, Any] = {}
    try:
        spec = TaskSpec.from_request(
            task_type="voice_sample",
            media_type="audio",
            resource_id=char_name,
            prompt=text or char_name,
            extra_payload=payload,
            source="agent",
        )
        enqueued = await services.queue.enqueue_task(
            project_name=scope.project_name,
            task_type=spec.task_type,
            media_type=spec.media_type,
            resource_id=spec.resource_id,
            payload=spec.payload,
            source="agent",
            user_id=caller.user_id,
            provider_id=provider_id,
        )
    except ActiveTaskRequestConflict as exc:
        return tool_problem(
            f"角色「{char_name}」已有不同音色或台词的声音样例任务（{exc.existing_task_id}）在途，请等待其完成或取消后再试",
            code="active_task_request_conflict",
            action="wait_for_task",
            params={"character_name": char_name, "existing_task_id": exc.existing_task_id},
        )
    except Exception as exc:
        return tool_error("generate_character_voice_sample", exc)
    finally:
        if (not enqueued or enqueued.get("deduped")) and (staged := payload.get("reference_audio_path")):
            await run_noninterruptible_sync(discard_voice_upload, project_dir, staged)

    return ToolOutcome(
        value=GenerateCharacterVoiceSampleResult(
            character_name=char_name,
            task_id=str(enqueued["task_id"]),
            voice=payload.get("voice"),
            voice_source_kind=value.voice_source_kind,
            text=text,
            deduped=bool(enqueued.get("deduped", False)),
            confirmed=False,
        )
    )


def install_voice_sample(manager: ProjectManager, project_name: str, char_name: str, content: bytes) -> str:
    """两入口都在释放项目锁前发布确认事件，避免补扫先把音频当成普通角色编辑。"""
    project_dir = manager.get_project_path(project_name)
    ref_audio_rel = f"characters/refs_audio/{char_name}.wav"
    with project_metadata_lock(project_dir, journal=False):
        project = manager.install_character_reference_audio(project_name, char_name, ref_audio_rel, content)
        key = resolve_asset_key(project["characters"], char_name) or char_name
        try:
            emit_project_change_batch(
                project_name,
                [
                    {
                        "entity_type": "character",
                        "action": "updated",
                        "entity_id": key,
                        **build_change_label("character_reference_audio", id=key),
                        "fields": ["reference_audio", "voice_updated_at"],
                        "important": False,
                        "asset_fingerprints": {ref_audio_rel: (project_dir / ref_audio_rel).stat().st_mtime_ns},
                    }
                ],
            )
        except Exception:
            logging.getLogger(__name__).warning(
                "voice sample change notification failed project=%s character=%s", project_name, key, exc_info=True
            )
    return ref_audio_rel


async def confirm_character_voice_sample(
    request: ToolRequest[ConfirmCharacterVoiceSampleRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[ConfirmCharacterVoiceSampleResult]:
    value = request.value
    try:
        requested_name = validate_asset_name(value.character_name)
    except ValueError:
        return tool_problem(f"角色名不合法: {value.character_name!r}", code="asset_invalid_name")

    def _resolve_char_name() -> str:
        project = services.projects.load_project(scope.project_name)
        canonical = resolve_asset_key(project.get("characters"), requested_name)
        if canonical is None:
            raise KeyError(requested_name)
        return canonical

    try:
        char_name = await asyncio.to_thread(_resolve_char_name)
    except KeyError:
        return tool_problem(
            f"角色「{value.character_name}」不存在；请先调用 get_project_context 核对角色名",
            code="character_not_found",
            action="get_project_context",
            params={"character_name": value.character_name},
        )
    except FileNotFoundError as exc:
        return tool_problem(f"项目未找到或缺 project.json: {exc}", code="project_not_found")
    except Exception as exc:
        return tool_error("confirm_character_voice_sample", exc)

    try:
        task = await services.queue.get_task(value.task_id)
    except Exception as exc:
        return tool_error("confirm_character_voice_sample", exc)

    if (
        task is None
        or task.get("project_name") != scope.project_name
        or task.get("task_type") != "voice_sample"
        or task.get("resource_id") != char_name
    ):
        return tool_problem(
            f"未找到属于当前项目角色「{char_name}」的声音样例任务 {value.task_id!r}",
            code="task_not_found",
            params={"character_name": char_name, "task_id": value.task_id},
        )
    if task.get("status") != "succeeded":
        return tool_problem(
            f"声音样例任务 {value.task_id!r} 当前状态为 {task.get('status')!r}，尚未生成完成，不能确认采用",
            code="voice_sample_not_ready",
            params={"task_id": value.task_id, "status": task.get("status")},
        )

    result = task.get("result") or {}
    sample_rel = result.get("file_path")
    if not isinstance(sample_rel, str) or not sample_rel:
        return tool_problem(
            f"声音样例任务 {value.task_id!r} 缺少生成产物路径，不能确认采用",
            code="voice_sample_not_ready",
            params={"task_id": value.task_id},
        )

    def _install() -> str:
        project_dir = services.projects.get_project_path(scope.project_name)
        if not safe_exists(project_dir, sample_rel):
            raise FileNotFoundError(sample_rel)
        sample_abs = safe_join(project_dir, sample_rel)
        with project_change_source("worker"):
            return install_voice_sample(services.projects, scope.project_name, char_name, sample_abs.read_bytes())

    try:
        async with idle_asset_write(
            scope.project_name,
            AssetTarget("character", char_name, "voice"),
            session_factory=services.sessions,
        ):
            ref_audio_rel = await run_sync_transaction(_install)
    except FileNotFoundError:
        return tool_problem(
            f"声音样例产物文件不存在（{sample_rel}），请重新生成候选样例",
            code="voice_sample_file_missing",
            action="generate_character_voice_sample",
            params={"task_id": value.task_id},
        )
    except KeyError:
        return tool_problem(f"角色「{char_name}」不存在", code="character_not_found")
    except AssetResourceBusy as exc:
        return tool_problem(i18n_message(exc.key), code=exc.key)
    except Exception as exc:
        return tool_error("confirm_character_voice_sample", exc)

    return ToolOutcome(
        value=ConfirmCharacterVoiceSampleResult(
            character_name=char_name,
            task_id=value.task_id,
            reference_audio=ref_audio_rel,
        )
    )


def generate_character_voice_sample_summary(value: GenerateCharacterVoiceSampleResult) -> str:
    return (
        f"已提交角色「{value.character_name}」声音样例候选任务（task_id={value.task_id}，voice={value.voice or value.voice_source_kind}）；"
        "尚未绑定角色参考音频，待试听确认后调用 confirm_character_voice_sample 采用。"
    )


def confirm_character_voice_sample_summary(value: ConfirmCharacterVoiceSampleResult) -> str:
    return f"✅ 已将任务 {value.task_id} 的声音样例确认为角色「{value.character_name}」的参考音频（{value.reference_audio}）"


__all__ = [
    "VOICE_SAMPLE_TEXT_MAX_LENGTH",
    "ConfirmCharacterVoiceSampleRequest",
    "ConfirmCharacterVoiceSampleResult",
    "GenerateCharacterVoiceSampleRequest",
    "GenerateCharacterVoiceSampleResult",
    "confirm_character_voice_sample",
    "confirm_character_voice_sample_summary",
    "generate_character_voice_sample",
    "generate_character_voice_sample_summary",
]
