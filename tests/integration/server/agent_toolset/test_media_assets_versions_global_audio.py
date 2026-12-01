"""Issue #4254 高价值边界集成测试：

1. 统一提示词预览 ``get_prompt_preview``：四类资产图与角色衍生图（含草稿描述覆盖、缺失报错与双宿主同形）；
2. 全媒体统一资源版本查看与恢复：全部 8 类非视频版本化资源（character / scene / prop / product /
   character_derivative / storyboard / grid / narration_audio）的版本身份、恢复副作用与在途冲突检查；
3. 项目资产与角色衍生管理：``delete_asset``（含 dry_run 与移入回收站约束）、``list_character_derivatives``
   与 ``rename_character_derivative`` 级联更新；
4. 本地全局资产库（ADR 0114 硬边界）：``save_asset_to_global_library`` / ``list_global_assets`` /
   ``apply_global_assets`` 仅做本地跨项目复用，绝不创建或触发任何供应商素材库上传任务；
5. 音频能力/音色发现与两步角色声音样例：``get_model_capabilities(media_type="audio")``、
   ``generate_character_voice_sample``（仅生成候选、绝不绑定 reference_audio）与
   ``confirm_character_voice_sample``（校验同项目同角色成功任务后正式落盘）。
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import func, select

from lib.artifacts.artifact_activation import register_current_resource_artifact
from lib.artifacts.artifact_manifest import ArtifactBasisDescriptor
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.config.resolver import ConfigResolver
from lib.db import async_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.asset_library import ProviderAssetLink
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.models.task import Task
from lib.generation.generation_queue import GenerationQueue
from lib.project.asset_derivatives import derivative_artifact_id, derivative_sheet_relative_path
from lib.project.project_manager import ProjectManager
from lib.project.resource_paths import CHARACTER_DERIVATIVE_RESOURCE_TYPE, resource_relative_path
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration
from lib.speech.narration_delivery import TtsSynthesisSettings, build_narration_audio_basis_from_canonical_text
from server.agent_toolset.declaration import invoke_declaration, invoke_unscoped_declaration
from server.agent_toolset.global_asset_library import (
    APPLY_GLOBAL_ASSETS,
    LIST_GLOBAL_ASSETS,
    SAVE_ASSET_TO_GLOBAL_LIBRARY,
)
from server.agent_toolset.orientation import GET_MODEL_CAPABILITIES, GET_PROMPT_PREVIEW
from server.agent_toolset.project_assets import (
    DELETE_ASSET,
    LIST_CHARACTER_DERIVATIVES,
    RENAME_CHARACTER_DERIVATIVE,
)
from server.agent_toolset.project_trash import LIST_TRASH_RECORDS
from server.agent_toolset.resource_versions import LIST_RESOURCE_VERSIONS, RESTORE_RESOURCE_VERSION
from server.agent_toolset.voice_samples import (
    CONFIRM_CHARACTER_VOICE_SAMPLE,
    GENERATE_CHARACTER_VOICE_SAMPLE,
)
from server.services.project.workflow_planner import WorkflowPlanner
from server.tool_runtime import CallerContext, ProjectScope, Services

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _png_bytes(color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="PNG")
    return buf.getvalue()


def _scope(pm: ProjectManager, name: str) -> ProjectScope:
    return ProjectScope(name, pm.data_root)


def _caller() -> CallerContext:
    return CallerContext(source="mcp", user_id=DEFAULT_USER_ID)


def _make_services(pm: ProjectManager) -> Services:
    queue = GenerationQueue(project_manager=pm)
    return Services(
        projects=pm,
        queue=queue,
        workflow_planner=WorkflowPlanner(pm),
        capabilities=ConfigResolver(async_session_factory),
        sessions=async_session_factory,
    )


def _seed_project(
    pm: ProjectManager,
    name: str = "demo",
    *,
    content_mode: str = "narration",
    use_grid: bool = False,
) -> Path:
    pm.create_project(name, content_mode=content_mode)
    pm.create_project_metadata(name, f"Title-{name}", "", content_mode)
    project_dir = pm.get_project_path(name)
    project = pm.load_project(name)
    project["style"] = "anime"
    project["generation_mode"] = "storyboard"
    project["grid_storyboard"] = use_grid
    project["characters"] = {
        "林墨": {
            "description": "青年剑客，黑发高马尾，素白长袍",
            "voice_style": "沉稳低沉",
            "derivatives": {
                "战损版": {"description": "衣衫破损，脸颊带伤", "character_sheet": ""},
            },
        }
    }
    project["scenes"] = {"青云山门": {"description": "云雾缭绕的古风石阶山门"}}
    project["props"] = {"玄铁剑": {"description": "暗纹玄铁长剑"}}
    project["products"] = {"青瓷茶盏": {"description": "冰裂纹青瓷茶杯", "reference_images": [], "selling_points": []}}
    project["episodes"] = [
        {"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json", "source_origin": "own"}
    ]
    pm.save_project(name, project)

    script = {
        "episode": 1,
        "title": "第一集",
        "content_mode": content_mode,
        "segments": [
            {
                "segment_id": "E1S01",
                "narration": "林墨立于青云山门前。",
                "image_prompt": "林墨/战损版 站在青云山门前手持玄铁剑",
                "characters_in_segment": ["林墨", "林墨/战损版"],
                "scene": "青云山门",
                "props": ["玄铁剑"],
                "generated_assets": {},
            }
        ],
    }
    (project_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (project_dir / "scripts" / "episode_1.json").write_text(
        json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return project_dir


@pytest.mark.asyncio
async def test_prompt_preview_supports_all_asset_types_and_character_derivative(tmp_path: Path) -> None:
    pm = ProjectManager(tmp_path / "data")
    project_dir = _seed_project(pm)
    services = _make_services(pm)
    scope = _scope(pm, "demo")
    caller = _caller()

    for target_type, target_id, draft_desc in [
        ("character", "林墨", "银发长袍剑客草稿"),
        ("scene", "青云山门", None),
        ("prop", "玄铁剑", None),
        ("product", "青瓷茶盏", None),
    ]:
        args: dict[str, Any] = {"target_type": target_type, "target_id": target_id}
        if draft_desc is not None:
            args["description"] = draft_desc
        outcome = await invoke_declaration(GET_PROMPT_PREVIEW, args, scope, caller, services)
        assert outcome.problem is None, f"{target_type} preview failed: {outcome.problem}"
        assert outcome.value is not None
        assert outcome.value.target_type == target_type
        assert outcome.value.target_id == target_id
        rendered = outcome.value.prompts["asset_sheet"]
        assert rendered.unavailable is None
        assert rendered.text is not None
        if draft_desc is not None:
            assert draft_desc in rendered.text

    missing_owner = await invoke_declaration(
        GET_PROMPT_PREVIEW,
        {"target_type": "character_derivative", "target_id": "林墨/战损版"},
        scope,
        caller,
        services,
    )
    assert missing_owner.problem is None
    assert missing_owner.value is not None
    assert missing_owner.value.prompts["asset_sheet"].unavailable is not None

    owner_sheet = project_dir / "characters" / "林墨.png"
    owner_sheet.parent.mkdir(parents=True, exist_ok=True)
    owner_sheet.write_bytes(_png_bytes((10, 20, 30)))
    project = pm.load_project("demo")
    project["characters"]["林墨"]["character_sheet"] = "characters/林墨.png"
    pm.save_project("demo", project)
    register_current_resource_artifact(project_dir, resource_type="characters", resource_id="林墨")

    deriv_ok = await invoke_declaration(
        GET_PROMPT_PREVIEW,
        {
            "target_type": "character_derivative",
            "target_id": "林墨/战损版",
            "description": "雨夜披风破损版本",
        },
        scope,
        caller,
        services,
    )
    assert deriv_ok.problem is None
    assert deriv_ok.value is not None
    assert deriv_ok.value.target_id == "林墨/战损版"
    assert deriv_ok.value.prompts["asset_sheet"].unavailable is None
    assert "雨夜披风破损版本" in (deriv_ok.value.prompts["asset_sheet"].text or "")

    not_found = await invoke_declaration(
        GET_PROMPT_PREVIEW,
        {"target_type": "character", "target_id": "不存在角色"},
        scope,
        caller,
        services,
    )
    assert not_found.problem is not None
    assert not_found.problem.code == "asset_not_found"
    assert not_found.problem.action == "get_project_content"

    bad_deriv = await invoke_declaration(
        GET_PROMPT_PREVIEW,
        {"target_type": "character_derivative", "target_id": "缺少斜杠"},
        scope,
        caller,
        services,
    )
    assert bad_deriv.problem is not None
    assert bad_deriv.problem.code == "invalid_request"


@pytest.mark.asyncio
async def test_resource_versions_list_and_restore_all_eight_non_video_types(tmp_path: Path) -> None:
    pm = ProjectManager(tmp_path / "data")
    project_dir = _seed_project(pm, use_grid=True)
    vm = VersionManager(project_dir)
    services = _make_services(pm)
    scope = _scope(pm, "demo")
    caller = _caller()

    v1_bytes = _png_bytes((255, 0, 0))
    v2_bytes = _png_bytes((0, 0, 255))

    non_typed_cases: list[tuple[str, str, str, Path]] = [
        ("character", "林墨", "characters", project_dir / "characters" / "林墨.png"),
        ("scene", "青云山门", "scenes", project_dir / "scenes" / "青云山门.png"),
        ("prop", "玄铁剑", "props", project_dir / "props" / "玄铁剑.png"),
        ("product", "青瓷茶盏", "products", project_dir / "products" / "青瓷茶盏.png"),
        (
            "character_derivative",
            derivative_artifact_id("林墨", "战损版"),
            CHARACTER_DERIVATIVE_RESOURCE_TYPE,
            project_dir / derivative_sheet_relative_path("林墨", "战损版"),
        ),
        ("storyboard", "E1S01", "storyboards", project_dir / "storyboards" / "scene_E1S01.png"),
    ]
    for resource_type, resource_id, storage_type, current_file in non_typed_cases:
        current_file.parent.mkdir(parents=True, exist_ok=True)
        current_file.write_bytes(v1_bytes)
        vm.add_version(
            storage_type,
            resource_id,
            "v1-prompt",
            source_file=current_file,
            source=MANUAL_UPLOAD_VERSION_SOURCE,
        )
        current_file.write_bytes(v2_bytes)
        vm.add_version(
            storage_type,
            resource_id,
            "v2-prompt",
            source_file=current_file,
            source=MANUAL_UPLOAD_VERSION_SOURCE,
        )

        listed = await invoke_declaration(
            LIST_RESOURCE_VERSIONS,
            {"resource_type": resource_type, "resource_id": resource_id},
            scope,
            caller,
            services,
        )
        assert listed.problem is None, f"list {resource_type} failed: {listed.problem}"
        assert listed.value is not None
        assert listed.value.current_version == 2
        assert [entry.version for entry in listed.value.versions] == [1, 2]

        restored = await invoke_declaration(
            RESTORE_RESOURCE_VERSION,
            {"resource_type": resource_type, "resource_id": resource_id, "version": 1},
            scope,
            caller,
            services,
        )
        assert restored.problem is None, f"restore {resource_type} failed: {restored.problem}"
        assert restored.value is not None
        assert restored.value.current_version == 1
        assert restored.value.restored_version == 1
        assert current_file.read_bytes() == v1_bytes

    grid_id = "grid_000000000001"
    grid_mgr = GridManager(project_dir)
    grid_file = grid_mgr.image_path(grid_id)
    grid_file.parent.mkdir(parents=True, exist_ok=True)
    grid = GridGeneration(
        id=grid_id,
        episode=1,
        script_file="scripts/episode_1.json",
        scene_ids=["E1S01"],
        grid_image_path=f"grids/{grid_id}.png",
        rows=2,
        cols=2,
        cell_count=4,
        frame_chain=[],
        status="generating",
        prompt="grid-v2",
        provider="openai",
        model="gpt-image-1",
        grid_size="2x2",
        created_at="2026-01-01T00:00:00Z",
        split_at="2026-01-01T00:00:00Z",
    )
    grid_mgr.save(grid)
    grid_file.write_bytes(v1_bytes)
    vm.add_version("grids", grid_id, "grid-v1", source_file=grid_file)
    grid_file.write_bytes(v2_bytes)
    vm.add_version("grids", grid_id, "grid-v2", source_file=grid_file)

    grid_caller = CallerContext(source="mcp", user_id="grid-owner")
    task = await services.queue.enqueue_task(
        project_name=scope.project_name,
        task_type="grid",
        media_type="image",
        resource_id=grid_id,
        script_file=grid.script_file,
        payload={},
        user_id=grid_caller.user_id,
    )
    restore_grid = {"resource_type": "grid", "resource_id": grid_id, "version": 1}
    busy = await invoke_declaration(RESTORE_RESOURCE_VERSION, restore_grid, scope, grid_caller, services)
    assert busy.problem is not None
    assert busy.problem.code == "grid_generation_in_progress"
    assert grid_file.read_bytes() == v2_bytes
    assert vm.get_versions("grids", grid_id)["current_version"] == 2

    await services.queue.cancel_task(task["task_id"])
    grid_restored = await invoke_declaration(
        RESTORE_RESOURCE_VERSION,
        restore_grid,
        scope,
        grid_caller,
        services,
    )
    assert grid_restored.problem is None, f"restore grid failed: {grid_restored.problem}"
    assert grid_restored.value is not None
    assert grid_restored.value.current_version == 1
    assert grid_file.read_bytes() == v1_bytes
    reloaded_grid = grid_mgr.get(grid_id)
    assert reloaded_grid is not None
    assert reloaded_grid.split_at is None

    audio_rel = resource_relative_path("audio", "E1S01")
    audio_file = project_dir / audio_rel
    audio_file.parent.mkdir(parents=True, exist_ok=True)
    tts_settings = TtsSynthesisSettings(
        provider_id="dashscope", model_id="cosyvoice-v1", voice="longxiaochun", speed=1.0
    )
    for idx, (prompt_text, raw_bytes) in enumerate(
        [("林墨立于青云山门前。", b"RIFF-audio-v1"), ("第二版旁白。", b"RIFF-audio-v2")], start=1
    ):
        basis = ArtifactBasisDescriptor.from_basis(build_narration_audio_basis_from_canonical_text(prompt_text))
        audio_file.write_bytes(raw_bytes)
        vm.add_version(
            "audio",
            "E1S01",
            prompt_text,
            source_file=audio_file,
            artifact_episode=1,
            execution_script_file="scripts/episode_1.json",
            artifact_audio_basis=basis.to_dict(),
            tts_basis_digest=basis.digest,
            tts_provider_id=tts_settings.provider_id,
            tts_model_id=tts_settings.model_id,
            tts_voice=tts_settings.voice,
            tts_speed=tts_settings.speed,
            tts_actual_duration_seconds=3.5 + idx,
        )

    audio_listed = await invoke_declaration(
        LIST_RESOURCE_VERSIONS,
        {"resource_type": "narration_audio", "resource_id": "E1S01"},
        scope,
        caller,
        services,
    )
    assert audio_listed.problem is None
    assert audio_listed.value is not None
    assert audio_listed.value.current_version == 2
    assert all(entry.restorable for entry in audio_listed.value.versions)

    audio_restored = await invoke_declaration(
        RESTORE_RESOURCE_VERSION,
        {"resource_type": "narration_audio", "resource_id": "E1S01", "version": 1},
        scope,
        caller,
        services,
    )
    assert audio_restored.problem is None, f"restore narration_audio failed: {audio_restored.problem}"
    assert audio_restored.value is not None
    assert audio_restored.value.current_version == 1
    assert audio_file.read_bytes() == b"RIFF-audio-v1"
    script_after = pm.load_script_readonly("demo", "episode_1.json")
    assert script_after["segments"][0]["generated_assets"]["narration_audio"] == audio_rel

    bad_ver = await invoke_declaration(
        RESTORE_RESOURCE_VERSION,
        {"resource_type": "character", "resource_id": "林墨", "version": 99},
        scope,
        caller,
        services,
    )
    assert bad_ver.problem is not None
    assert bad_ver.problem.code == "version_not_found"
    assert bad_ver.problem.action == "list_resource_versions"
    assert bad_ver.problem.params is not None
    assert bad_ver.problem.params["available_versions"] == [1, 2]


@pytest.mark.asyncio
async def test_asset_and_character_derivative_list_rename_and_trash_delete(tmp_path: Path) -> None:
    pm = ProjectManager(tmp_path / "data")
    project_dir = _seed_project(pm)
    services = _make_services(pm)
    scope = _scope(pm, "demo")
    caller = _caller()

    deriv_rel = derivative_sheet_relative_path("林墨", "战损版")
    deriv_abs = project_dir / deriv_rel
    deriv_abs.parent.mkdir(parents=True, exist_ok=True)
    deriv_abs.write_bytes(_png_bytes((50, 100, 150)))
    project = pm.load_project("demo")
    project["characters"]["林墨"]["derivatives"]["战损版"]["character_sheet"] = deriv_rel
    pm.save_project("demo", project)

    listed = await invoke_declaration(
        LIST_CHARACTER_DERIVATIVES,
        {"character_name": "林墨"},
        scope,
        caller,
        services,
    )
    assert listed.problem is None
    assert listed.value is not None
    assert len(listed.value.characters) == 1
    assert listed.value.characters[0].derivatives[0].name == "战损版"

    renamed = await invoke_declaration(
        RENAME_CHARACTER_DERIVATIVE,
        {"character_name": " 林墨 ", "old_name": " 战损版 ", "new_name": " 雨夜战损 "},
        scope,
        caller,
        services,
    )
    assert renamed.problem is None, f"rename derivative failed: {renamed.problem}"
    assert renamed.value is not None
    assert renamed.value.character_name == "林墨"
    assert renamed.value.old_name == "战损版"
    assert renamed.value.new_name == "雨夜战损"
    project_after_rename = pm.load_project("demo")
    assert "雨夜战损" in project_after_rename["characters"]["林墨"]["derivatives"]
    assert "战损版" not in project_after_rename["characters"]["林墨"]["derivatives"]
    script_after_rename = pm.load_script_readonly("demo", "episode_1.json")
    assert "林墨/雨夜战损" in script_after_rename["segments"][0]["characters_in_segment"]

    dry_deriv = await invoke_declaration(
        DELETE_ASSET,
        {"asset_type": "character", "name": "林墨", "derivative_name": "雨夜战损", "dry_run": True},
        scope,
        caller,
        services,
    )
    assert dry_deriv.problem is None, f"dry-run delete derivative failed: {dry_deriv.problem}"
    assert dry_deriv.value is not None
    assert dry_deriv.value.dry_run is True
    assert dry_deriv.value.moved_to_trash is False
    assert (dry_deriv.value.references or 0) >= 1
    assert [ep.episode for ep in dry_deriv.value.episodes] == [1]
    assert "雨夜战损" in pm.load_project("demo")["characters"]["林墨"]["derivatives"]

    del_deriv = await invoke_declaration(
        DELETE_ASSET,
        {"asset_type": "character", "name": "林墨", "derivative_name": "雨夜战损"},
        scope,
        caller,
        services,
    )
    assert del_deriv.problem is None, f"delete derivative failed: {del_deriv.problem}"
    assert del_deriv.value is not None
    assert del_deriv.value.moved_to_trash is True
    assert "雨夜战损" not in pm.load_project("demo")["characters"]["林墨"]["derivatives"]

    prop_sheet = project_dir / "props" / "玄铁剑.png"
    prop_sheet.parent.mkdir(parents=True, exist_ok=True)
    prop_sheet.write_bytes(_png_bytes((20, 20, 20)))
    project = pm.load_project("demo")
    project["props"]["玄铁剑"]["prop_sheet"] = "props/玄铁剑.png"
    pm.save_project("demo", project)

    dry = await invoke_declaration(
        DELETE_ASSET,
        {"asset_type": "prop", "name": "玄铁剑", "dry_run": True},
        scope,
        caller,
        services,
    )
    assert dry.problem is None
    assert dry.value is not None
    assert dry.value.dry_run is True
    assert dry.value.moved_to_trash is False
    assert (dry.value.references or 0) >= 1
    assert "玄铁剑" in pm.load_project("demo")["props"]

    deleted = await invoke_declaration(
        DELETE_ASSET,
        {"asset_type": "prop", "name": "玄铁剑"},
        scope,
        caller,
        services,
    )
    assert deleted.problem is None
    assert deleted.value is not None
    assert deleted.value.moved_to_trash is True
    assert "玄铁剑" not in pm.load_project("demo")["props"]

    trash = await invoke_declaration(LIST_TRASH_RECORDS, {}, scope, caller, services)
    assert trash.problem is None
    assert trash.value is not None
    files_by_object = {
        (obj["kind"], obj["asset_type"], obj.get("owner"), obj["name"]): record["files"]
        for record in trash.value["records"]
        for obj in [record["object"]]
    }
    assert (
        derivative_sheet_relative_path("林墨", "雨夜战损")
        in files_by_object[("asset_derivative", "character", "林墨", "雨夜战损")]
    )
    assert "props/玄铁剑.png" in files_by_object[("asset", "prop", None, "玄铁剑")]


async def test_rename_derivative_resolves_case_variants(tmp_path):
    pm = ProjectManager(tmp_path / "data")
    _seed_project(pm)
    project = pm.load_project("demo")
    project["characters"]["Alice"] = {"derivatives": {"Rain": {"description": "rain"}}}
    pm.save_project("demo", project)
    result = await invoke_declaration(
        RENAME_CHARACTER_DERIVATIVE,
        {"character_name": "alice", "old_name": "rain", "new_name": " Snow "},
        _scope(pm, "demo"),
        _caller(),
        _make_services(pm),
    )
    assert result.value is not None
    assert (result.value.character_name, result.value.old_name, result.value.new_name) == ("Alice", "Rain", "Snow")
    assert set(pm.load_project("demo")["characters"]["Alice"]["derivatives"]) == {"Snow"}


@pytest.mark.asyncio
async def test_local_global_asset_library_roundtrip_never_triggers_provider_upload(tmp_path: Path) -> None:
    pm = ProjectManager(tmp_path / "data")
    src_dir = _seed_project(pm, "source-proj")
    _seed_project(pm, "target-proj")
    services = _make_services(pm)
    caller = _caller()

    sheet_path = src_dir / "characters" / "林墨.png"
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    sheet_path.write_bytes(_png_bytes((80, 90, 100)))
    audio_path = src_dir / "characters" / "refs_audio" / "林墨.wav"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"RIFF-character-ref-voice")
    project = pm.load_project("source-proj")
    project["characters"]["林墨"]["character_sheet"] = "characters/林墨.png"
    project["characters"]["林墨"]["reference_audio"] = "characters/refs_audio/林墨.wav"
    pm.save_project("source-proj", project)

    invalid = await invoke_declaration(
        SAVE_ASSET_TO_GLOBAL_LIBRARY,
        {"asset_type": "character", "name": "林墨", "override_name": ""},
        _scope(pm, "source-proj"),
        caller,
        services,
    )
    assert invalid.problem is not None
    assert invalid.problem.code == "asset_invalid_name"

    saved = await invoke_declaration(
        SAVE_ASSET_TO_GLOBAL_LIBRARY,
        {"asset_type": "character", "name": "林墨"},
        _scope(pm, "source-proj"),
        caller,
        services,
    )
    assert saved.problem is None, f"save failed: {saved.problem}"
    assert saved.value is not None
    saved_asset = saved.value["asset"]
    asset_id = saved_asset["id"]
    assert saved_asset["name"] == "林墨"
    assert saved_asset["image_path"]
    assert saved_asset["audio_path"]

    async with async_session_factory() as session:
        link_count = await session.scalar(select(func.count()).select_from(ProviderAssetLink))
        task_count = await session.scalar(select(func.count()).select_from(Task))
    assert link_count == 0
    assert task_count == 0

    conflict = await invoke_declaration(
        SAVE_ASSET_TO_GLOBAL_LIBRARY,
        {"asset_type": "character", "name": "林墨"},
        _scope(pm, "source-proj"),
        caller,
        services,
    )
    assert conflict.problem is not None
    assert conflict.problem.code == "asset_already_exists"

    listed = await invoke_unscoped_declaration(
        LIST_GLOBAL_ASSETS,
        {"asset_type": "character", "query": "林墨"},
        caller,
        services,
    )
    assert listed.problem is None
    assert listed.value is not None
    assert listed.value["total"] == 1
    assert listed.value["items"][0]["id"] == asset_id

    applied = await invoke_declaration(
        APPLY_GLOBAL_ASSETS,
        {"asset_ids": [asset_id], "conflict_policy": "rename"},
        _scope(pm, "target-proj"),
        caller,
        services,
    )
    assert applied.problem is None, f"apply failed: {applied.problem}"
    assert applied.value is not None
    assert len(applied.value["succeeded"]) == 1
    applied_name = applied.value["succeeded"][0]["name"]
    assert applied_name == "林墨 (2)"

    target_project = pm.load_project("target-proj")
    assert applied_name in target_project["characters"]
    assert target_project["characters"][applied_name]["character_sheet"]
    assert target_project["characters"][applied_name]["reference_audio"]
    async with async_session_factory() as session:
        link_count_after = await session.scalar(select(func.count()).select_from(ProviderAssetLink))
        task_count_after = await session.scalar(select(func.count()).select_from(Task))
    assert link_count_after == 0
    assert task_count_after == 0

    from server.services.project.global_asset_library import _copy_into_global_pool

    written: list[str] = []
    copied_rel = await _copy_into_global_pool(pm, audio_path, "character", ".wav", written=written)
    assert written == [copied_rel]
    assert (pm.data_root / copied_rel).is_file()
    (pm.data_root / copied_rel).unlink()

    failed_written: list[str] = []
    with pytest.raises(FileNotFoundError):
        await _copy_into_global_pool(pm, src_dir / "missing.wav", "character", ".wav", written=failed_written)
    assert len(failed_written) == 1


@pytest.fixture
def library_projects(tmp_path):
    pm = ProjectManager(tmp_path / "data")
    relative = derivative_sheet_relative_path("林墨", "战损版")
    for name, color in [("source", (30, 40, 50)), ("target", (80, 100, 120))]:
        directory = _seed_project(pm, name)
        path = directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_png_bytes(color))
        project = pm.load_project(name)
        project["characters"]["林墨"]["derivatives"]["战损版"]["character_sheet"] = relative
        pm.save_project(name, project)
    return pm


async def _save_character(pm, project, *, overwrite=False):
    from server.services.project.global_asset_library import save_project_asset_to_global_library_service

    result = await save_project_asset_to_global_library_service(
        pm,
        async_session_factory,
        project_name=project,
        resource_type="character",
        resource_id="林墨",
        overwrite=overwrite,
    )
    return result["asset"]


async def test_missing_library_derivative_preserves_project_image(library_projects):
    pm = library_projects
    asset = await _save_character(pm, "source")
    (pm.data_root / asset["derivatives"][0]["image_path"]).unlink()
    target = pm.get_project_path("target")
    relative = derivative_sheet_relative_path("林墨", "战损版")
    before = (target / relative).read_bytes()
    applied = await invoke_declaration(
        APPLY_GLOBAL_ASSETS,
        {"asset_ids": [asset["id"]], "conflict_policy": "overwrite"},
        _scope(pm, "target"),
        _caller(),
        _make_services(pm),
    )
    assert applied.value is not None
    assert applied.value["failed"] == [{"id": asset["id"], "reason": "image_missing"}]
    assert applied.value["succeeded"] == []
    derivative = pm.load_project("target")["characters"]["林墨"]["derivatives"]["战损版"]
    assert derivative["character_sheet"] == relative
    assert (target / relative).read_bytes() == before


async def test_library_overwrite_cleans_old_image_on_response_failure(library_projects, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession

    from lib.db.repositories.asset_repo import AssetRepository

    pm = library_projects
    asset = await _save_character(pm, "source")
    old_file = pm.data_root / asset["derivatives"][0]["image_path"]
    assert old_file.is_file()

    async def failed_refresh(*args, **kwargs):
        raise RuntimeError("refresh failed")

    monkeypatch.setattr(AsyncSession, "refresh", failed_refresh)
    with pytest.raises(RuntimeError, match="refresh failed"):
        await _save_character(pm, "target", overwrite=True)
    async with async_session_factory() as session:
        (current,) = await AssetRepository(session).list_derivatives(asset["id"])
    assert not old_file.exists()
    assert current.image_path
    assert (pm.data_root / current.image_path).read_bytes() == _png_bytes((80, 100, 120))


async def test_concurrent_library_create_and_overwrite_locks_actual_entry(library_projects, monkeypatch):
    import asyncio

    from lib.db.repositories.asset_repo import AssetRepository
    from lib.material.global_library import library_entry_lock

    pm = library_projects
    read_empty, created = asyncio.Event(), asyncio.Event()
    lookup = AssetRepository.get_by_type_name
    update = AssetRepository.update

    async def pause_first_lookup(repo, asset_type, name):
        row = await lookup(repo, asset_type, name)
        if row is None and not read_empty.is_set():
            read_empty.set()
            await created.wait()
        return row

    async def update_under_lock(repo, asset_id, **fields):
        assert library_entry_lock(asset_id).locked()
        return await update(repo, asset_id, **fields)

    monkeypatch.setattr(AssetRepository, "get_by_type_name", pause_first_lookup)
    monkeypatch.setattr(AssetRepository, "update", update_under_lock)
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        overwrite = group.create_task(_save_character(pm, "target", overwrite=True))
        await read_empty.wait()
        first = await _save_character(pm, "source")
        created.set()
    saved = overwrite.result()
    assert saved["id"] == first["id"]
    assert not (pm.data_root / first["derivatives"][0]["image_path"]).exists()
    assert (pm.data_root / saved["derivatives"][0]["image_path"]).read_bytes() == _png_bytes((80, 100, 120))


@pytest.mark.asyncio
async def test_audio_capabilities_and_two_step_character_voice_sample(tmp_path: Path) -> None:
    pm = ProjectManager(tmp_path / "data")
    project_dir = _seed_project(pm, "voice-proj")
    _seed_project(pm, "other-proj")
    services = _make_services(pm)
    scope = _scope(pm, "voice-proj")
    caller = _caller()

    unconfigured = await invoke_declaration(
        GET_MODEL_CAPABILITIES,
        {"media_type": "audio"},
        scope,
        caller,
        services,
    )
    assert unconfigured.problem is None
    assert unconfigured.value is not None
    assert unconfigured.value["media_type"] == "audio"
    assert unconfigured.value["audio"]["configured"] is False
    assert unconfigured.value["audio"]["voices"] == []

    async with async_session_factory() as session:
        provider = CustomProvider(
            display_name="Test Audio Provider",
            discovery_format="openai",
            base_url="https://audio.test/v1",
            api_key="sk-test-audio",
        )
        session.add(provider)
        await session.flush()
        session.add(
            CustomProviderModel(
                provider_id=provider.id,
                model_id="tts-1",
                display_name="tts-1",
                endpoint="openai-tts",
                is_enabled=True,
                is_default=True,
            )
        )
        await session.commit()
        audio_provider_id = provider.provider_id

    project = pm.load_project("voice-proj")
    project["audio_backend"] = f"{audio_provider_id}/tts-1"
    project["narration_delivery"] = "use_tts"
    project["narration_voice"] = "alloy"
    project["narration_speed"] = 1.25
    pm.save_project("voice-proj", project)

    configured = await invoke_declaration(
        GET_MODEL_CAPABILITIES,
        {"media_type": "audio"},
        scope,
        caller,
        services,
    )
    assert configured.problem is None
    assert configured.value is not None
    audio_caps = configured.value["audio"]
    assert audio_caps["configured"] is True, f"audio_caps={audio_caps}"
    assert audio_caps["model"] == "tts-1"
    assert "text_to_speech" in audio_caps["capabilities"]
    assert audio_caps["narration_delivery"] == "use_tts"
    assert audio_caps["narration_voice"] == "alloy"
    assert audio_caps["narration_speed"] == 1.25

    gen = await invoke_declaration(
        GENERATE_CHARACTER_VOICE_SAMPLE,
        {"character_name": "林墨", "voice": "alloy", "text": "山雨欲来风满楼。"},
        scope,
        caller,
        services,
    )
    assert gen.problem is None, f"generate voice sample failed: {gen.problem}"
    assert gen.value is not None
    task_id = gen.value.task_id
    assert gen.value.confirmed is False
    assert not pm.load_project("voice-proj")["characters"]["林墨"].get("reference_audio")
    assert not (project_dir / "characters" / "refs_audio" / "林墨.wav").exists()

    same_dedup = await invoke_declaration(
        GENERATE_CHARACTER_VOICE_SAMPLE,
        {"character_name": "林墨", "voice": "alloy", "text": "山雨欲来风满楼。"},
        scope,
        caller,
        services,
    )
    assert same_dedup.problem is None
    assert same_dedup.value is not None
    assert same_dedup.value.task_id == task_id
    assert same_dedup.value.deduped is True

    different_candidate = await invoke_declaration(
        GENERATE_CHARACTER_VOICE_SAMPLE,
        {"character_name": "林墨", "voice": "nova", "text": "另一段试听台词。"},
        scope,
        caller,
        services,
    )
    assert different_candidate.problem is not None
    assert different_candidate.problem.code == "active_task_request_conflict"
    assert different_candidate.problem.params["existing_task_id"] == task_id

    not_ready = await invoke_declaration(
        CONFIRM_CHARACTER_VOICE_SAMPLE,
        {"character_name": "林墨", "task_id": task_id},
        scope,
        caller,
        services,
    )
    assert not_ready.problem is not None
    assert not_ready.problem.code == "voice_sample_not_ready"

    sample_rel = f"audio/voice_samples/{task_id}.wav"
    sample_abs = project_dir / sample_rel
    sample_abs.parent.mkdir(parents=True, exist_ok=True)
    sample_abs.write_bytes(b"RIFF-generated-sample-bytes")
    async with async_session_factory() as session:
        task_row = await session.get(Task, task_id)
        assert task_row is not None
        task_row.status = "succeeded"
        task_row.result_json = json.dumps({"file_path": sample_rel})
        await session.commit()

    cross_project = await invoke_declaration(
        CONFIRM_CHARACTER_VOICE_SAMPLE,
        {"character_name": "林墨", "task_id": task_id},
        _scope(pm, "other-proj"),
        caller,
        services,
    )
    assert cross_project.problem is not None
    assert cross_project.problem.code == "task_not_found"

    confirmed = await invoke_declaration(
        CONFIRM_CHARACTER_VOICE_SAMPLE,
        {"character_name": "林墨", "task_id": task_id},
        scope,
        caller,
        services,
    )
    assert confirmed.problem is None, f"confirm voice sample failed: {confirmed.problem}"
    assert confirmed.value is not None
    assert confirmed.value.reference_audio == "characters/refs_audio/林墨.wav"
    assert (project_dir / "characters" / "refs_audio" / "林墨.wav").read_bytes() == b"RIFF-generated-sample-bytes"
    assert pm.load_project("voice-proj")["characters"]["林墨"]["reference_audio"] == "characters/refs_audio/林墨.wav"
