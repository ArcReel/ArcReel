"""角色声音样例两步工具：生成试听候选（Step 1）与确认采用为参考音频（Step 2）。

两步严格独立：
- ``generate_character_voice_sample`` 只提交 ``voice_sample`` TTS 预览任务并返回 ``task_id``，
  绝不改写 ``project.json`` 或绑定 ``reference_audio``；
- ``confirm_character_voice_sample`` 仅凭已成功的同项目同角色 ``voice_sample`` 任务 ``task_id``，
  经 ``idle_asset_write`` 将预览音频正式落盘为角色 ``reference_audio``。
"""

import asyncio
import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from lib.artifacts.formal_write import project_metadata_lock
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import NoAvailableProviderError
from lib.generation.asset_admission import AssetResourceBusy, AssetTarget, idle_asset_write
from lib.generation.generation_queue import ActiveTaskRequestConflict
from lib.generation.generation_queue_client import TaskSpec
from lib.i18n import _ as i18n_message
from lib.infra.async_thread import run_sync_transaction
from lib.infra.path_safety import safe_exists, safe_join
from lib.project.asset_types import resolve_asset_key, validate_asset_name
from lib.project.project_change_hints import build_change_label, emit_project_change_batch, project_change_source
from lib.project.project_manager import ProjectManager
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


class GenerateCharacterVoiceSampleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    character_name: str = Field(min_length=1, description="目标角色名")
    voice: str = Field(
        min_length=1,
        description="音色 ID（可先调用 get_model_capabilities(media_type='audio') 查询当前音频模型可用音色）",
    )
    text: str = Field(
        min_length=1,
        max_length=VOICE_SAMPLE_TEXT_MAX_LENGTH,
        description=f"试听台词文本（1-{VOICE_SAMPLE_TEXT_MAX_LENGTH} 字符）",
    )


class GenerateCharacterVoiceSampleResult(BaseModel):
    character_name: str
    task_id: str
    voice: str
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
    voice = value.voice.strip()
    if not text:
        return tool_problem("试听台词文本不能为空", code="prompt_text_empty")
    if len(text) > VOICE_SAMPLE_TEXT_MAX_LENGTH:
        return tool_problem(
            f"试听台词文本过长（最多 {VOICE_SAMPLE_TEXT_MAX_LENGTH} 字符）",
            code="voice_sample_text_too_long",
            params={"max_length": VOICE_SAMPLE_TEXT_MAX_LENGTH},
        )
    if not voice:
        return tool_problem(
            "音色 ID 不能为空；请先调用 get_model_capabilities(media_type='audio') 查询可用音色",
            code="voice_sample_voice_required",
            action="get_model_capabilities",
        )

    def _load() -> tuple[dict[str, Any], str]:
        project = services.projects.load_project(scope.project_name)
        char_name = validate_asset_name(value.character_name)
        canonical = resolve_asset_key(project.get("characters"), char_name)
        if canonical is None:
            raise KeyError(char_name)
        return project, canonical

    try:
        project, char_name = await asyncio.to_thread(_load)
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
        spec = TaskSpec.from_request(
            task_type="voice_sample",
            media_type="audio",
            resource_id=char_name,
            prompt=text,
            extra_payload={"voice": voice},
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

    return ToolOutcome(
        value=GenerateCharacterVoiceSampleResult(
            character_name=char_name,
            task_id=str(enqueued["task_id"]),
            voice=voice,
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
        f"已提交角色「{value.character_name}」声音样例候选任务（task_id={value.task_id}，voice={value.voice}）；"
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
