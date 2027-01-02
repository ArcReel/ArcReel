"""入队与执行时按同一份原稿口径辨别重提。"""

from pathlib import Path
from typing import Any

from lib.artifacts.generation_input import (
    asset_sheet_input,
    asset_view_input,
    derivative_sheet_input,
    grid_references,
    project_input_observation,
    storyboard_image_input,
)
from lib.artifacts.media_artifact_currency import (
    VideoBasisComponents,
    VideoExecutionShape,
    project_video_basis_components,
)
from lib.artifacts.visual_artifact_provenance import (
    GridStoryboardVisual,
    build_grid_composite_visual_basis,
    project_basis_records_asset_names,
    project_basis_style_description,
)
from lib.material.work_files import material_file_digest
from lib.project.asset_derivatives import (
    DERIVATIVE_ASSET_TYPES,
    derivative_asset_type_for_task,
    derivative_resource_type,
    derivative_task_type,
    split_derivative_artifact_id,
)
from lib.project.asset_types import ASSET_SPECS, normalize_asset_bucket
from lib.project.asset_views import VIEW_TASK_TYPES, AssetViewTarget
from lib.project.project_manager import ProjectManager, get_project_manager
from lib.project.resource_paths import resource_relative_path
from lib.script.script_editor import resolve_items
from lib.speech.character_voice import character_voice_binding
from lib.speech.narration_delivery import build_narration_audio_basis
from lib.speech.speech_composition import admit_script_unit

_RESOURCES = {
    **{name: spec.bucket_key for name, spec in ASSET_SPECS.items()},
    **{derivative_task_type(t): derivative_resource_type(t) for t in DERIVATIVE_ASSET_TYPES},
    **dict.fromkeys(VIEW_TASK_TYPES, "character_views"),
    "storyboard": "storyboards",
    "grid": "grids",
    "tts": "audio",
    "video": "videos",
    "reference_video": "reference_videos",
}


def request_input(
    projects: ProjectManager | None,
    project_name: str,
    task_type: str,
    resource_id: str,
    script_file: str | None,
    payload: dict[str, Any],
) -> tuple[str | None, bool]:
    """返回内容摘要和实际装配是否含参考图。"""
    editing = task_type == "image_edit"
    resource = _RESOURCES.get(str(payload.get("resource_type")) if editing else task_type)
    if not resource:
        return None, False
    projects = projects or get_project_manager()
    path = projects.get_project_path(project_name)
    if not (path / "project.json").is_file():
        return None, False
    if task_type in ("video", "reference_video") and payload.get("video_operation") == "draft_upgrade":
        source_anchor = payload.get("source_content_version_id") or payload.get("source_version")
        target_res = str(payload.get("target_resolution") or "").strip().lower()
        return f"draft_upgrade:{source_anchor}:{target_res}", False
    if editing:
        image = path / resource_relative_path(resource, resource_id)
        try:
            return material_file_digest(image), True
        except FileNotFoundError:
            return None, True
    if task_type == "storyboard" and script_file:
        script = projects.load_script(project_name, script_file)
        image_input = storyboard_image_input(
            projects.load_project(project_name),
            script,
            resource_id=resource_id,
            observation=project_input_observation(path),
        )
    elif task_type in VIEW_TASK_TYPES:
        image_input = asset_view_input(
            projects.load_project(project_name),
            target=AssetViewTarget.from_resource("character_views", resource_id),
            observation=project_input_observation(path),
        )
    elif task_type in ASSET_SPECS:
        image_input = asset_sheet_input(
            projects.load_project(project_name),
            asset_type=task_type,
            name=resource_id,
            observation=project_input_observation(path),
        )
    elif asset_type := derivative_asset_type_for_task(task_type):
        owner, derivative = split_derivative_artifact_id(resource_id)
        image_input = derivative_sheet_input(
            projects.load_project(project_name),
            asset_type=asset_type,
            owner=owner,
            derivative=derivative,
            observation=project_input_observation(path),
        )
    else:
        image_input = None
    if image_input is not None:
        pending_shot = any(gap.code == "shot_reference_image_missing" for gap in image_input.gaps)
        return image_input.expected_basis().digest, bool(image_input.references) or pending_shot
    if not script_file:
        return None, False
    # 首次生成时没有历史版本。直接投影本次请求的画面、发声和编排时长。
    script = projects.load_script(project_name, script_file)
    project = projects.load_project(project_name)
    items, id_field, kind = resolve_items(script)
    by_id = {row[id_field]: row for row in items}
    if task_type == "grid":
        ids = payload["scene_ids"]
        refs = grid_references(project, script, member_ids=ids, observation=project_input_observation(path))
        basis = build_grid_composite_visual_basis(
            group_id=resource_id,
            members=[
                GridStoryboardVisual(key, by_id[key].get("image_prompt"), by_id[key].get("video_prompt")) for key in ids
            ],
            rows=payload["rows"],
            columns=payload["cols"],
            grid_aspect_ratio=payload["grid_aspect_ratio"],
            style=str(project.get("style") or ""),
            style_description=project_basis_style_description(project),
            references=[ref.visual for ref in refs.references],
            absent=refs.gaps,
            asset_names=project_basis_records_asset_names(project),
        )
        return basis.digest, bool(refs.references)
    item = by_id[resource_id]
    if task_type == "tts":
        return build_narration_audio_basis(admit_script_unit(kind, item).preparation).digest, False
    return video_request_basis(path, project, item, kind, resource_id), False


def video_request_basis(path: Path, project: dict, item: dict, kind: str, resource_id: str) -> str:
    return video_request_components(path, project, item, kind, resource_id).compose().digest


def video_request_components(
    path: Path, project: dict, item: dict, kind: str, resource_id: str
) -> VideoBasisComponents:
    """按读取的原稿比较计划时长、音色和完整引用，供应商的档位和裁剪只影响实发请求。"""
    speakers = tuple(normalize_asset_bucket(project.get("characters")))
    audio = character_voice_binding(project) == "reference_audio"
    # 分镜即使开启参考音频，镜头模型不兼容或缺样音时也会使用声音描述。
    shape = VideoExecutionShape(
        voice_style_speakers=() if audio and kind == "video_units" else speakers,
        reference_audio_speakers=speakers if audio else (),
        reference_image_limit=None,
        duration_tiers=(),
    )
    return project_video_basis_components(
        project_path=path,
        project=project,
        item=item,
        skeleton_kind=kind,
        resource_type="reference_videos" if kind == "video_units" else "videos",
        resource_id=resource_id,
        shape=shape,
        record_gaps=True,
    )
