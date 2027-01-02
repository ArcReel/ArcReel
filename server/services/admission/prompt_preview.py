"""条目最终提示词的预览渲染。

回答「这个条目现在生成，送进图像 / 视频模型的提示词逐字是什么」。渲染函数与执行路径同一个
出口（``lib.prompts.prompt_builders.render_storyboard_image_prompt`` /
``lib.prompts.prompt_utils.render_storyboard_video_prompt``）。分镜图侧与执行器取同一份生成输入
（``lib.artifacts.generation_input``）：生成会被拒时该侧不可用并带缺口码，否则按与执行器相同的
图像后端参考图上限校验后渲染，「图N」编号与实发一致。视频侧按执行期同一口径备齐创作类型与
声音绑定。

只读：不向供应商发请求、不产生费用、不写产物清单。参考生视频路径的 unit 正文本身即提示词
主体，最终文本复用参考视频请求投影与共享预览 renderer。
"""

import asyncio
import logging
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from lib.artifacts.artifact_input_claims import resolve_usable_episode_script_input
from lib.artifacts.generation_input import (
    StoryboardImageInput,
    project_input_observation,
    storyboard_image_input,
)
from lib.backends.image_errors import ImageCapabilityError
from lib.generation.spec import ReferenceInput, resolve_target_settings
from lib.generation.video_request_facts import VideoRequestFacts
from lib.infra.async_thread import run_sync_transaction
from lib.material.materials import get_project_material
from lib.project.project_manager import ProjectManager, get_project_manager, is_reference_video_project
from lib.prompts.prompt_utils import render_storyboard_video_prompt
from lib.script.reference_video.request_projection import project_reference_unit_request
from lib.script.reference_video.voice_settings import VoiceRenderSettings
from lib.script.script_editor import resolve_items
from lib.script.script_models import resolve_content_mode
from lib.script.storyboard_sequence import find_storyboard_item, get_storyboard_items
from server.services.admission.image_references import reference_image_limit
from server.services.admission.reference_admission import input_refusal_error
from server.services.admission.reference_prompt_preview import reference_prompt_preview_facts
from server.services.admission.storyboard_voice import storyboard_voice_inputs
from server.services.admission.video_batch_admission import storyboard_video_request_facts
from server.services.tasks.video_caps import project_video_caps

logger = logging.getLogger(__name__)

UNAVAILABLE_PENDING = "prompt_preview_pending"
UNAVAILABLE_MISSING = "prompt_preview_missing"
UNAVAILABLE_INVALID = "prompt_preview_invalid"


class ScriptItemNotFound(LookupError):
    """剧本里没有该条目 id。"""


@dataclass(frozen=True)
class RenderedPrompt:
    """一侧提示词的渲染结果：``text`` 与 ``unavailable`` 恰有一个非 ``None``。

    ``warnings`` 是渲染这份文本时产生的非阻断提示，与任务
    ``result.warnings`` 的 ``{key, params}`` 条目同形；只在 ``text`` 渲染成功时出现。
    """

    text: str | None = None
    unavailable: str | None = None
    unavailable_params: dict[str, object] = field(default_factory=dict)
    warnings: tuple[dict[str, Any], ...] = ()
    references: tuple[dict[str, object], ...] = ()
    reference_count: int | None = None
    max_reference_images: int | None = None


@dataclass(frozen=True)
class ItemPromptPreview:
    item_id: str
    content_mode: str
    storyboard_image: RenderedPrompt
    video: RenderedPrompt


def _unavailable_before_rendering(prompt: object) -> str | None:
    """渲染之前就能判定的不可用原因：待生成或为空；``None`` 表示该提示词值得渲染。"""
    if prompt is None:
        return UNAVAILABLE_PENDING
    if isinstance(prompt, str) and not prompt.strip():
        return UNAVAILABLE_MISSING
    return None


def _render_storyboard_video(
    project: dict[str, Any],
    project_path: Path,
    content_mode: str,
    prompt: object,
    settings: VoiceRenderSettings,
) -> RenderedPrompt:
    if (reason := _unavailable_before_rendering(prompt)) is not None:
        return RenderedPrompt(unavailable=reason)
    try:
        characters, inputs, warnings = storyboard_voice_inputs(project, project_path, content_mode, prompt, settings)
        text = render_storyboard_video_prompt(
            prompt,
            content_mode=content_mode,
            voice_characters=characters,
            audio_speakers=tuple(entry.logical_name for entry in inputs),
        )
        return RenderedPrompt(text=text, warnings=tuple(warnings))
    except ValueError, TypeError, KeyError:
        return RenderedPrompt(unavailable=UNAVAILABLE_INVALID)


async def _render_reference_unit_video(
    project: dict[str, Any],
    script: dict[str, Any],
    unit: dict[str, Any],
    project_path: Path,
) -> RenderedPrompt:
    """参考视频单元的视频侧：与 Web 预览同一份请求投影与 renderer。"""
    try:
        projection = await project_reference_unit_request(
            project=project,
            script=script,
            unit=unit,
            project_path=project_path,
        )
        rendered = await asyncio.to_thread(
            reference_prompt_preview_facts,
            project=project,
            unit=unit,
            project_path=project_path,
            projection=projection,
        )
    except ValueError, TypeError, KeyError:
        logger.warning("参考视频单元 %s 的字段不合规，无法渲染预览", unit.get("unit_id"), exc_info=True)
        return RenderedPrompt(unavailable=UNAVAILABLE_INVALID)
    return RenderedPrompt(
        text=rendered["text"],
        unavailable=rendered["unavailable"],
        unavailable_params=rendered["unavailable_params"],
        warnings=tuple(rendered["warnings"]),
    )


async def preview_item_prompts(
    project_name: str,
    script_file: str,
    item_id: str,
    *,
    projects: ProjectManager | None = None,
    extra_ref_material_ids: list[str] | None = None,
) -> ItemPromptPreview:
    """渲染分镜条目或参考视频单元的最终提示词文本。

    ``projects`` 供工具运行时把已解析的 ProjectManager 注入进来（REST 路由用进程默认实例）。
    """

    def _load() -> tuple[dict[str, Any], Path, dict[str, Any], dict[str, Any], str, bool]:
        manager = projects if projects is not None else get_project_manager()
        project = manager.load_project(project_name)
        project_path = manager.get_project_path(project_name)
        script = manager.load_script_readonly(project_name, script_file)
        is_reference_unit = is_reference_video_project(project) and "video_units" in script
        items, id_field, *_ = (
            resolve_items(script, kind="video_units") if is_reference_unit else get_storyboard_items(script)
        )
        resolved = find_storyboard_item(items, id_field, item_id)
        if resolved is None:
            raise ScriptItemNotFound(item_id)
        content_mode = resolve_content_mode(script, project)
        return project, project_path, script, resolved[0], content_mode, is_reference_unit

    project, project_path, script, item, content_mode, is_reference_unit = await run_sync_transaction(_load)
    if is_reference_unit:
        return ItemPromptPreview(
            item_id=item_id,
            content_mode=content_mode,
            storyboard_image=RenderedPrompt(unavailable="storyboard_script_required"),
            video=await _render_reference_unit_video(project, script, item, project_path),
        )
    target = resolve_target_settings(project, item)
    voice_settings = VoiceRenderSettings()
    if content_mode in ("drama", "ad") and project.get("characters"):
        base, end = await storyboard_video_request_facts(target, None, has_end_frame=bool(item.get("end_frame_image")))
        facts = end or base
        voice_settings = (
            VoiceRenderSettings.from_request_facts(facts)
            if isinstance(facts, VideoRequestFacts)
            else VoiceRenderSettings.from_caps(await project_video_caps(target, degraded_to="忽略参考音频"))
        )

    def _assemble() -> StoryboardImageInput:
        resolve_usable_episode_script_input(
            project_path=project_path,
            project=project,
            script=script,
            script_filename=script_file,
        )
        return storyboard_image_input(
            project,
            script,
            resource_id=item_id,
            observation=project_input_observation(project_path),
        )

    image: RenderedPrompt | None = None
    generation_input: StoryboardImageInput | None = None
    image_prompt = item.get("image_prompt")
    if image_prompt is not None and (reason := _unavailable_before_rendering(image_prompt)) is not None:
        image = RenderedPrompt(unavailable=reason)
    else:
        try:
            assembled = await asyncio.to_thread(_assemble)
        except ValueError, TypeError, KeyError:
            image = RenderedPrompt(unavailable=UNAVAILABLE_INVALID)
        else:
            if (refused := assembled.refusal) is not None:
                refusal = input_refusal_error(refused)
                image = RenderedPrompt(
                    unavailable=refusal.key,
                    unavailable_params=dict(refusal.params),
                )
            else:
                generation_input = assembled
    extra_slots = ()
    if generation_input is not None and extra_ref_material_ids:
        from lib.generation.free_generation import storyboard_extra_slots

        try:
            extra_slots = await storyboard_extra_slots(
                project_path, [ReferenceInput(kind="material", material_id=key) for key in extra_ref_material_ids]
            )
        except FileNotFoundError, ValueError:
            image = RenderedPrompt(unavailable=UNAVAILABLE_INVALID)
            generation_input = None
    limit = (
        await reference_image_limit(project_name, target, project_path)
        if generation_input is not None and (generation_input.references or extra_slots)
        else (None, "")
    )

    def _render_both() -> ItemPromptPreview:
        storyboard_image = image
        if storyboard_image is None:
            assert generation_input is not None
            max_reference_images, model = limit
            try:
                rendered = generation_input.render(
                    max_reference_images=max_reference_images, model=model, extra_slots=extra_slots
                )
                storyboard_image = RenderedPrompt(
                    text=rendered.prompt,
                    warnings=rendered.warnings,
                    references=tuple(
                        {
                            "index": index,
                            "label": get_project_material(project_path, ref.logical_id).name
                            if ref.logical_type == "material" and ref.logical_id
                            else ref.logical_id,
                            "path": ref.path.relative_to(project_path).as_posix(),
                            "logical_type": ref.logical_type,
                            **({"material_id": ref.logical_id} if ref.logical_type == "material" else {}),
                        }
                        for index, ref in enumerate(rendered.references, 1)
                    ),
                )
            except ImageCapabilityError as exc:
                storyboard_image = RenderedPrompt(unavailable=exc.code, unavailable_params=exc.params)
            except FileNotFoundError, ValueError, TypeError, KeyError:
                storyboard_image = RenderedPrompt(unavailable=UNAVAILABLE_INVALID)
        if generation_input is not None:
            storyboard_image = replace(
                storyboard_image,
                reference_count=len(generation_input.visuals_for_request(limit[0], extra_slots)),
                max_reference_images=limit[0],
            )
        video = _render_storyboard_video(project, project_path, content_mode, item.get("video_prompt"), voice_settings)
        return ItemPromptPreview(
            item_id=item_id,
            content_mode=content_mode,
            storyboard_image=storyboard_image,
            video=video,
        )

    return await asyncio.to_thread(_render_both)


__all__ = [
    "UNAVAILABLE_INVALID",
    "UNAVAILABLE_MISSING",
    "UNAVAILABLE_PENDING",
    "ItemPromptPreview",
    "RenderedPrompt",
    "ScriptItemNotFound",
    "preview_item_prompts",
]
