import asyncio
import json
import os
import unicodedata
from pathlib import Path

import pytest

import lib.artifacts.artifact_planner as artifact_planner
import lib.script.script_review as script_review
from lib.artifacts.artifact_activation import (
    activate_artifact_target_state,
    active_artifact_currency_resolver,
    register_current_artifact,
    register_current_artifact_if_provable,
    register_current_resource_artifact,
)
from lib.artifacts.artifact_manifest import ArtifactBasisDescriptor, ArtifactKey, ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.episode.episode_ledger import SOURCE_FINGERPRINTS_KEY, compute_source_fingerprints
from lib.episode.episode_sources import discover_sources, source_remaining
from lib.infra.json_io import atomic_write_json
from lib.project.episode_asset_references import episode_referenced_assets
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import (
    MIGRATION_FAILURE_CODE,
    MIGRATION_FAILURE_FILENAME,
    RETRY_MIGRATION_ACTION,
    record_migration_failure,
)
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.project.resource_paths import resource_relative_path
from lib.project.source_revision import SourceScope, compute_source_revision
from lib.speech.narration_delivery import (
    TtsSynthesisSettings,
    build_narration_audio_basis,
    canonical_narration_text,
)
from lib.speech.speech_composition import admit_script_unit
from lib.workflow.workflow_plan import WorkflowPlanRequest
from lib.workflow.workflow_state import WorkflowStateService, planning_docs, workflow_finished
from server.services.admission.asset_sheet_batch import AssetSheetScope, plan_asset_sheet_batch
from server.services.project.workflow_planner import WorkflowPlanner
from tests.factories import register_project_sources

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _make_project(
    tmp_path: Path,
    mode: str,
    *,
    generation_mode: str = "storyboard",
) -> tuple[ProjectManager, Path]:
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    extras = {"generation_mode": generation_mode, "grid_storyboard": False}
    if mode == "ad":
        pm.create_project_metadata("demo", "Demo", "", mode, extras=extras, target_duration=30)
    else:
        pm.create_project_metadata("demo", "Demo", "", mode, extras=extras)
    return pm, pm.get_project_path("demo")


def _write_source(pm: ProjectManager, project_path: Path, text: str = "原文") -> str:
    register_project_sources(pm, "demo", whole_source={"novel.txt": text})
    scope = SourceScope(kind="all")
    revision = compute_source_revision(project_path, pm.load_project("demo"), scope).revision
    assert revision is not None
    return revision


def _write_artifact(project_path: Path, relative_path: str) -> None:
    path = project_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"artifact")


def _register_produced_artifacts(project_path: Path) -> None:
    """把已落盘的产物按规范目标态补录进产物清单。

    产物清单是读取已生成产物的唯一口径，落盘本身不代表已登记；这里走的是生产的补录路径。
    """
    activate_artifact_target_state(project_path, bump_schema=False)


def _write_registered_script(
    project_path: Path,
    script: dict,
    *,
    episode: int = 1,
    filename: str = "episode_1.json",
) -> None:
    """写剧本并登记认领——落盘本身不进读取口径，未登记的剧本一律按 missing 处理。

    剧集剧本的取证以 script_plan 为输入，故一并登记 script_plan（广告/短片无 script_plan，登记为不可取证即跳过）。
    """
    atomic_write_json(project_path / "scripts" / filename, script)
    register_current_artifact_if_provable(project_path, ArtifactKey.episode_script_plan(episode))
    register_current_artifact(project_path, ArtifactKey.episode_script(episode))


def _register_script_plan(project_path: Path, episode: int = 1) -> None:
    """把已落盘的 script_plan 登记认领——script_plan 同样只按产物清单读取。"""
    register_current_artifact(project_path, ArtifactKey.episode_script_plan(episode))


def _edit_claimed_script(
    project_path: Path,
    payload: object,
    *,
    filename: str = "episode_1.json",
) -> None:
    """把一份已登记认领的剧本在盘上改成 payload（外部编辑造成的脏数据）。

    未登记的文件根本不进读取口径，所以脏数据要能被观察到，必须先有认领。
    """
    path = project_path / "scripts" / filename
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        atomic_write_json(path, payload)


def _write_episode_source(project_path: Path, episode: int = 1, text: str = "原文") -> None:
    """写分集原文——script_plan 的取证以它为输入，缺了 script_plan 就无法登记。"""
    path = project_path / "source" / f"episode_{episode}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit_media_version(project_path: Path, resource_type: str, resource_id: str) -> str:
    """按规范路径落一个媒体产物并提交版本记录，返回项目内相对路径。

    视频 / 旁白配音的清单取证只认版本记录里的执行事实，落盘文件本身不构成证据。
    """
    relative = resource_relative_path(resource_type, resource_id)
    current = project_path / relative
    current.parent.mkdir(parents=True, exist_ok=True)
    staged = current.parent / f".{resource_id}.upload{current.suffix}"
    staged.write_bytes(b"artifact")
    VersionManager(project_path).commit_staged_version(
        resource_type,
        resource_id,
        "",
        staged_file=staged,
        current_file=current,
        source=MANUAL_UPLOAD_VERSION_SOURCE,
    )
    return relative


_TTS_SETTINGS = TtsSynthesisSettings(
    provider_id="dashscope",
    model_id="qwen3-tts-flash",
    voice="Cherry",
    speed=None,
)


def _commit_audio_version(
    project_path: Path,
    item: dict,
    resource_id: str,
    *,
    skeleton_kind: str = "segments",
    episode: int = 1,
    script_file: str = "episode_1.json",
) -> str:
    """按 TTS 执行事实提交一条旁白配音版本记录，返回项目内相对路径。"""
    preparation = admit_script_unit(skeleton_kind, item).preparation
    basis = ArtifactBasisDescriptor.from_basis(build_narration_audio_basis(preparation))
    relative = resource_relative_path("audio", resource_id)
    current = project_path / relative
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_bytes(b"audio")
    VersionManager(project_path).add_version(
        "audio",
        resource_id,
        canonical_narration_text(preparation),
        source_file=current,
        artifact_episode=episode,
        artifact_audio_basis=basis.to_dict(),
        execution_script_file=script_file,
        tts_actual_duration_seconds=5.0,
        tts_provider_id=_TTS_SETTINGS.provider_id,
        tts_model_id=_TTS_SETTINGS.model_id,
        tts_voice=_TTS_SETTINGS.voice,
        tts_speed=_TTS_SETTINGS.speed,
        tts_basis_digest=basis.digest,
    )
    return relative


def _complete_episode_media(project_path: Path, resource_id: str = "E1S01") -> dict[str, str]:
    """落齐一个分镜的分镜图与视频（含版本记录），返回可写进 generated_assets 的指针。"""
    storyboard = resource_relative_path("storyboards", resource_id)
    _write_artifact(project_path, storyboard)
    return {
        "storyboard_image": storyboard,
        "video_clip": _commit_media_version(project_path, "videos", resource_id),
    }


def _valid_narration_segment(**overrides: object) -> dict:
    segment = {
        "segment_id": "E1S01",
        "duration_seconds": 4,
        "novel_text": "原文",
        "characters_in_segment": [],
        "scenes": [],
        "props": [],
        "image_prompt": "画面",
        "video_prompt": "动作",
        "generated_assets": {},
    }
    segment.update(overrides)
    return segment


def _valid_drama_scene(**overrides: object) -> dict:
    scene = {
        "scene_id": "E1S01",
        "duration_seconds": 4,
        "characters_in_scene": [],
        "scenes": [],
        "props": [],
        "image_prompt": "画面",
        "video_prompt": "动作",
        "generated_assets": {},
    }
    scene.update(overrides)
    return scene


def _valid_ad_shot(**overrides: object) -> dict:
    shot = {
        "shot_id": "E1S01",
        "duration_seconds": 4,
        "voiceover_text": "",
        "characters_in_shot": [],
        "scenes": [],
        "props": [],
        "products_in_shot": [],
        "image_prompt": "画面",
        "video_prompt": "动作",
        "generated_assets": {},
    }
    shot.update(overrides)
    return shot


def _valid_video_unit(**overrides: object) -> dict:
    unit = {
        "unit_id": "E1U01",
        "duration_seconds": 8,
        "text": "镜头",
        "generated_assets": {},
    }
    unit.update(overrides)
    return unit


def test_empty_project_asks_for_source_or_a_new_episode(tmp_path: Path) -> None:
    pm, _project_path = _make_project(tmp_path, "narration")

    status = WorkflowStateService(pm).get_status("demo")

    assert status.blockers == []
    assert status.target is None
    assert status.content is not None
    assert (status.content.whole_source, status.content.episode_count) == ("absent", 0)
    assert status.operations["plan_episodes"].model_dump() == {"state": "refused", "reason": "whole_source_missing"}
    assert status.next_action.type == "collect_project_input"
    assert [action.type for action in status.next_alternatives] == ["create_episode"]


def test_manual_episode_without_any_source_has_no_blockers(tmp_path: Path) -> None:
    pm, _project_path = _make_project(tmp_path, "drama")
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[
                {"episode": 1, "title": "番外", "script_file": "scripts/episode_1.json", "ledger_status": "planned"}
            ]
        ),
    )

    status = WorkflowStateService(pm).get_status("demo")

    assert status.blockers == []
    assert status.issues == []
    assert status.content is not None
    assert (status.content.whole_source, status.content.episode_source) == ("absent", "absent")
    assert status.operations["plan_episodes"].reason == "whole_source_missing"
    assert status.operations["prepare_script_plan"].reason == "episode_source_missing"
    assert status.next_action.type == "start_blank_script"
    assert [action.type for action in status.next_alternatives] == ["provide_episode_source"]


def test_whole_source_without_episodes_suggests_planning_or_a_new_episode(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    revision = _write_source(pm, project_path)

    status = WorkflowStateService(pm).get_status("demo")

    assert status.schema_version == 3
    assert status.project.content_mode == "narration"
    assert status.source_revision == revision
    assert status.artifacts["asset_sheets"] == {
        "character": {"current_ids": [], "missing_ids": [], "stale_ids": []},
        "scene": {"current_ids": [], "missing_ids": [], "stale_ids": []},
        "prop": {"current_ids": [], "missing_ids": [], "stale_ids": []},
        "product": {"current_ids": [], "missing_ids": [], "stale_ids": []},
    }
    assert status.blockers == []
    assert status.content is not None
    assert (status.content.whole_source, status.content.episode_count) == ("present", 0)
    assert status.operations["plan_episodes"].state == "admitted"
    assert status.next_action.type == "plan_episodes"
    assert [action.type for action in status.next_alternatives] == ["create_episode"]


def test_drama_target_comes_from_ledger_not_derived_filenames(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "drama")
    _write_source(pm, project_path)
    (project_path / "source" / "episode_1.txt").write_text("派生集文件", encoding="utf-8")
    (project_path / "source" / "episode_2.txt").write_text("第二集原文", encoding="utf-8")
    (project_path / "scripts" / "episode_1.json").write_text("{}", encoding="utf-8")

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 2,
                "title": "第二集",
                "script_file": "scripts/custom-name.json",
                "ledger_status": "planned",
                "source_range": {"source_file": "source/novel.txt", "start": 0, "end": 2},
            }
        ]

    pm.update_project("demo", _plan)

    status = WorkflowStateService(pm).get_status("demo", 2)

    assert status.target is not None
    assert status.target.episode == 2
    assert status.target.script == "scripts/custom-name.json"
    assert status.target.script_filename == "custom-name.json"
    assert status.next_action.type == "prepare_script_plan"
    assert status.next_action.args == {
        "episode_id": 2,
        "script_plan_kind": "drama",
        "required_artifact": "drafts/episode_2/script_plan_normalized_script.json",
    }
    assert "preprocessor" not in status.next_action.args


def test_own_source_episodes_route_to_script_plan_without_episode_planning(tmp_path: Path) -> None:
    """逐集登记自带原文、没有整本源文的项目：直达本集脚本规划，不经分集规划，也不先提取资产清单。"""
    pm, project_path = _make_project(tmp_path, "drama", generation_mode="reference_video")
    register_project_sources(pm, "demo", own_episodes=tuple(f"第{number}集原文" for number in (1, 2, 3)))
    project_file = project_path / "project.json"
    before = project_file.read_bytes()
    service = WorkflowStateService(pm)

    status = service.get_status("demo")

    assert status.target is not None
    assert status.target.episode == 1
    assert status.target.source == "source/episode_1.txt"
    assert status.next_action.type == "prepare_script_plan"
    assert status.next_action.args["episode_id"] == 1
    assert status.operations["plan_episodes"].reason == "whole_source_missing"
    assert status.operations["prepare_script_plan"].state == "admitted"
    assert project_file.read_bytes() == before


def test_manual_presplit_project_reaches_edit_without_planning_records(tmp_path: Path) -> None:
    """逐集登记自带原文的项目没有整本源文与源文指纹（从未走过分集规划），产物齐备时照样进入剪辑。

    没有待排布的整本源文；「源文尚未排布完」的口径对它不成立，不得把做完的集打回分集规划。
    """
    pm, project_path = _make_project(tmp_path, "narration")
    assert register_project_sources(pm, "demo", own_episodes=("第一集原文",)) == [1]
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    segment = _valid_narration_segment()
    segment["generated_assets"]["storyboard_image"] = resource_relative_path("storyboards", "E1S01")
    _write_artifact(project_path, segment["generated_assets"]["storyboard_image"])
    segment["generated_assets"]["video_clip"] = _commit_media_version(project_path, "videos", "E1S01")
    atomic_write_json(
        project_path / "scripts" / "episode_1.json",
        {"episode": 1, "title": "第一集", "content_mode": "narration", "segments": [segment]},
    )
    _register_produced_artifacts(project_path)
    project = pm.load_project("demo")
    assert [entry["episode"] for entry in project["episodes"]] == [1]
    assert "source_range" not in project["episodes"][0]
    assert project["episodes"][0]["source_origin"] == "own"
    assert SOURCE_FINGERPRINTS_KEY not in project

    status = WorkflowStateService(pm).get_status("demo")
    assert status.next_action.type == "create_edit_timeline"


def test_unregistered_episode_files_do_not_become_episodes(tmp_path: Path) -> None:
    """直接放进 source/ 的 episode_N.txt 没有登记，读状态与项目列表都不把它们当成集，project.json 不动。"""
    pm, project_path = _make_project(tmp_path, "narration")
    _write_episode_source(project_path, 1, "第一集原文")
    _write_episode_source(project_path, 2, "第二集原文")
    project_file = project_path / "project.json"
    before = project_file.read_bytes()

    summary = WorkflowStateService(pm).get_project_summary("demo")
    status = WorkflowStateService(pm).get_status("demo")

    assert summary.episodes == []
    assert status.target is None
    assert status.operations["plan_episodes"].reason == "whole_source_missing"
    assert project_file.read_bytes() == before


def test_ad_is_episode_one_and_skips_script_plan(tmp_path: Path) -> None:
    pm, _project_path = _make_project(tmp_path, "ad")

    status = WorkflowStateService(pm).get_status("demo")

    assert status.target is not None
    assert status.target.episode == 1
    assert status.blockers == []
    assert status.gates["script_plan_review"]["state"] == "not_applicable"
    assert status.operations["plan_episodes"].state == "not_applicable"
    assert status.operations["prepare_script_plan"].state == "not_applicable"
    assert (status.operations["generate_script"].state, status.operations["generate_script"].reason) == (
        "refused",
        "ad_brief_and_products_missing",
    )
    assert status.next_action.type == "collect_project_input"
    assert [action.type for action in status.next_alternatives] == ["start_blank_script"]


def test_ad_with_a_brief_but_no_products_can_generate_its_script(tmp_path: Path) -> None:
    pm, _project_path = _make_project(tmp_path, "ad")
    pm.update_project("demo", lambda project: project.update(brief="夏日防晒喷雾，30 秒种草"))

    status = WorkflowStateService(pm).get_status("demo")

    assert status.content is not None
    assert status.content.ad_inputs == "present"
    assert status.operations["generate_script"].state == "admitted"
    assert status.next_action.type == "generate_script"
    assert [action.type for action in status.next_alternatives] == ["start_blank_script"]


def test_media_paths_must_resolve_to_project_files_before_becoming_current(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "shots": [
                _valid_ad_shot(
                    generated_assets={
                        "storyboard_image": "../outside.png",
                        "video_clip": "videos/missing.mp4",
                    }
                )
            ],
        },
    )
    status = WorkflowStateService(pm).get_status("demo")

    assert status.artifacts["storyboards"]["state"] == "blocked"
    assert status.artifacts["storyboards"]["current_ids"] == []
    assert [blocker.code for blocker in status.issues] == ["artifact_path_invalid"]
    assert "../outside.png" in status.issues[0].reason
    assert status.artifacts["videos"]["current_ids"] == []
    assert status.artifacts["videos"]["missing_ids"] == ["E1S01"]
    assert status.next_action.type == "none"


def test_unsafe_source_is_an_issue_instead_of_skipping_or_raising(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    target = project_path / "target.txt"
    target.write_text("source", encoding="utf-8")
    (project_path / "source" / "novel.txt").symlink_to(target)
    pm.update_project("demo", lambda project: project.update(whole_source_files=[{"source_file": "source/novel.txt"}]))

    status = WorkflowStateService(pm).get_status("demo")
    assert status.blockers == []
    assert status.issues[0].code == "source_symlink"
    assert status.operations["plan_episodes"].reason == "whole_source_missing"
    assert status.next_action.type == "collect_project_input"


def test_narration_progresses_through_storyboard_video_to_edit(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 1,
                "title": "第一集",
                "script_file": "scripts/episode_1.json",
                "ledger_status": "consumed",
                "source_range": {"source_file": "source/novel.txt", "start": 0, "end": len(source_text)},
            }
        ]
        project[SOURCE_FINGERPRINTS_KEY] = compute_source_fingerprints(discover_sources(project_path, project))

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    _write_episode_source(project_path, 1, source_text)
    script_path = project_path / "scripts" / "episode_1.json"
    script = {
        "episode": 1,
        "title": "第一集",
        "content_mode": "narration",
        "segments": [_valid_narration_segment()],
    }
    atomic_write_json(script_path, script)
    _register_produced_artifacts(project_path)
    service = WorkflowStateService(pm)

    storyboard = service.get_status("demo")
    assert storyboard.next_action.requested_ids == ["E1S01"]

    storyboard_path = resource_relative_path("storyboards", "E1S01")
    script["segments"][0]["generated_assets"]["storyboard_image"] = storyboard_path
    _write_artifact(project_path, storyboard_path)
    atomic_write_json(script_path, script)
    _register_produced_artifacts(project_path)
    video = service.get_status("demo")
    assert video.next_action.type == "generate_videos"
    assert video.operations["create_edit_timeline"].model_dump(mode="json") == {
        "state": "refused",
        "reason": "no_available_video",
    }

    script["segments"][0]["generated_assets"]["video_clip"] = _commit_media_version(project_path, "videos", "E1S01")
    atomic_write_json(script_path, script)
    _register_produced_artifacts(project_path)
    editing = service.get_status("demo")
    assert editing.next_action.type == "create_edit_timeline"
    assert editing.next_action.args == {"episode_id": 1}
    assert editing.artifacts["edit_timelines"] == {"timeline_ids": []}
    assert editing.artifacts["audio"]["state"] == "not_applicable"
    assert editing.artifacts["audio"]["missing_ids"] == []
    assert editing.operations["create_edit_timeline"].state == "admitted"
    assert editing.content is not None
    assert not editing.content.episode_complete

    timeline_id = _create_edit_timeline(pm)
    ready = service.get_status("demo")
    assert ready.next_action.type == "none"
    assert workflow_finished(ready)
    assert ready.blockers == []
    assert ready.issues == []
    assert ready.artifacts["edit_timelines"] == {"timeline_ids": [timeline_id]}
    assert ready.content is not None
    assert ready.content.episode_complete

    if os.geteuid() != 0:
        edit_root = project_path / "edit_timelines"
        edit_root.chmod(0)
        try:
            unreadable = service.get_status("demo")
        finally:
            edit_root.chmod(0o755)
        assert unreadable.next_action.type == "none"
        assert not workflow_finished(unreadable)
        assert unreadable.content is not None
        assert not unreadable.content.episode_complete
        assert unreadable.blockers == []
        assert [issue.code for issue in unreadable.issues] == ["invalid_edit_timelines"]

    corrupt = project_path / "edit_timelines" / "episode_1" / "tl-0000beef.json"
    corrupt.write_text("{", encoding="utf-8")
    try:
        malformed = service.get_status("demo")
    finally:
        corrupt.unlink()
    assert malformed.next_action.type == "none"
    assert not workflow_finished(malformed)
    assert malformed.content is not None
    assert not malformed.content.episode_complete
    assert [issue.code for issue in malformed.issues] == ["invalid_edit_timelines"]

    pm.update_project(
        "demo",
        lambda project: project.update(
            narration_delivery="use_tts",
            audio_backend=f"{_TTS_SETTINGS.provider_id}/{_TTS_SETTINGS.model_id}",
            narration_voice=_TTS_SETTINGS.voice,
        ),
    )
    script["segments"][0]["generated_assets"]["narration_audio"] = _commit_audio_version(
        project_path, script["segments"][0], "E1S01"
    )
    atomic_write_json(script_path, script)
    _register_produced_artifacts(project_path)
    still_ready = service.get_status("demo")
    assert workflow_finished(still_ready)
    assert still_ready.artifacts["audio"]["current_ids"] == ["E1S01"]
    assert still_ready.artifacts["audio"]["missing_ids"] == []

    (project_path / "source" / "novel.txt").write_text("全新文本", encoding="utf-8")

    replanning = service.get_status("demo")
    assert replanning.next_action.type == "reset_episode_planning"
    assert replanning.next_action.args == {}


def test_narration_audio_manifest_state_unreadable_does_not_block_edit(tmp_path: Path, monkeypatch) -> None:
    """旁白配音只作为信息报告，不参与状态推进：即便 Manifest 判定该条 TTS 状态不可读
    （BLOCKED），也不能让它借道共享 blockers 列表拦住剪辑——视频齐备时下一步仍是新建
    剪辑时间线，不可读事实只经 artifacts["audio"]["state"] 报告。用一个只对
    narration_audio 键抛错的假 resolver 隔离验证，不牵扯 script_plan/script Manifest 激活的
    全套前置状态。"""
    from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
    from lib.artifacts.artifact_manifest import ArtifactComparison, ArtifactStatus

    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 1,
                "title": "第一集",
                "script_file": "scripts/episode_1.json",
                "ledger_status": "consumed",
                "source_range": {"source_file": "source/novel.txt", "start": 0, "end": len(source_text)},
            }
        ]
        project[SOURCE_FINGERPRINTS_KEY] = compute_source_fingerprints(discover_sources(project_path, project))
        project["schema_version"] = CURRENT_PROJECT_SCHEMA_VERSION
        project["narration_delivery"] = "use_tts"
        project["audio_backend"] = f"{_TTS_SETTINGS.provider_id}/{_TTS_SETTINGS.model_id}"
        project["narration_voice"] = _TTS_SETTINGS.voice

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    script_path = project_path / "scripts" / "episode_1.json"
    audio_path = "audio/E1S01.wav"
    script = {
        "episode": 1,
        "title": "第一集",
        "content_mode": "narration",
        "segments": [
            _valid_narration_segment(
                generated_assets={
                    "storyboard_image": "storyboards/E1S01.png",
                    "video_clip": "videos/E1S01.mp4",
                    "narration_audio": audio_path,
                }
            )
        ],
    }
    _write_artifact(project_path, "storyboards/E1S01.png")
    _write_artifact(project_path, "videos/E1S01.mp4")
    _write_artifact(project_path, audio_path)
    atomic_write_json(script_path, script)

    def compare(self, key: ArtifactKey, *, artifact_path: str) -> ArtifactComparison:
        if key == ArtifactKey.episode_audio(1, "E1S01"):
            raise RuntimeError("manifest sidecar unreadable")
        return ArtifactComparison(status=ArtifactStatus.CURRENT, artifact_path=artifact_path)

    monkeypatch.setattr(ArtifactCurrencyResolver, "compare", compare)

    status = WorkflowStateService(pm).get_status("demo", 1)
    assert status.next_action.type == "create_edit_timeline"
    assert status.artifacts["audio"]["state"] == "blocked"
    assert not any(b.path == audio_path for b in status.blockers)


def test_unplanned_source_with_legacy_episode_without_source_range_requires_full_reset(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 1,
                "title": "第一集",
                "script_file": "scripts/episode_1.json",
                "ledger_status": "consumed",
                "source_origin": "whole_source",
            }
        ]
        project[SOURCE_FINGERPRINTS_KEY] = compute_source_fingerprints(discover_sources(project_path, project))

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    generated_assets = _complete_episode_media(project_path)
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": [_valid_narration_segment(generated_assets=generated_assets)],
        },
    )
    _register_produced_artifacts(project_path)
    _create_edit_timeline(pm)

    status = WorkflowStateService(pm).get_status("demo")
    assert status.next_action.type == "reset_episode_planning"
    assert status.next_action.args == {}


def _one_complete_episode(
    pm: ProjectManager, project_path: Path, *, source_end: int | None = None, **segment_overrides: object
) -> None:
    """单集项目：整本源文切出第一集（``source_end`` 为切到的位置，缺省切完），脚本、分镜图与视频齐全。

    ``segment_overrides`` 改写那一个分镜的字段。
    """

    source_text = "完整原文"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        end = len(source_text) if source_end is None else source_end
        project["episodes"] = [
            {
                "episode": 1,
                "title": "第一集",
                "script_file": "scripts/episode_1.json",
                "ledger_status": "consumed",
                "source_range": {"source_file": "source/novel.txt", "start": 0, "end": end},
            }
        ]
        project[SOURCE_FINGERPRINTS_KEY] = compute_source_fingerprints(discover_sources(project_path, project))

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1, source_text)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    generated_assets = _complete_episode_media(project_path)
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": [_valid_narration_segment(generated_assets=generated_assets, **segment_overrides)],
        },
    )
    _register_produced_artifacts(project_path)


def test_project_is_complete_once_every_episode_has_an_edit_timeline_and_no_source_remains(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _one_complete_episode(pm, project_path)
    service = WorkflowStateService(pm)

    before = service.get_status("demo")
    assert before.next_action.type == "create_edit_timeline"
    assert before.content is not None
    assert not before.content.project_complete

    _create_edit_timeline(pm)

    project = service.get_status("demo")
    assert project.next_action.type == "none"
    assert project.content is not None
    assert project.content.project_complete
    episode = service.get_status("demo", episode=1)
    assert episode.content is not None
    assert episode.content.episode_complete
    assert not episode.content.project_complete


def test_episode_with_videos_and_an_edit_timeline_is_complete_despite_in_episode_suggestions(tmp_path: Path) -> None:
    """一集完成只看视频齐全与剪辑时间线：待编写条目与缺资产图仍作为集内建议的下一步，但不拦完成。"""

    pm, project_path = _make_project(tmp_path, "narration")
    pm.add_character("demo", "小明", "红衣")
    _one_complete_episode(pm, project_path, pending_authoring=True, characters_in_segment=["小明"])
    _create_edit_timeline(pm)
    service = WorkflowStateService(pm)

    episode = service.get_status("demo", episode=1)
    assert episode.content is not None
    assert episode.content.episode_complete
    assert episode.content.pending_authoring_ids == ["E1S01"]
    assert episode.content.referenced_assets_without_sheet == ["小明"]
    assert episode.next_action.type == "author_prompts"
    assert not workflow_finished(episode)

    project = service.get_status("demo")
    assert project.next_action.type == "none"
    assert project.content is not None
    assert project.content.project_complete
    assert workflow_finished(project)

    summary = service.get_project_summary("demo")
    assert summary.episodes[0].status == "completed"
    assert summary.episodes_summary.completed == 1


def test_completed_episodes_with_source_remaining_are_not_a_complete_project(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _one_complete_episode(pm, project_path, source_end=2)
    _create_edit_timeline(pm)

    status = WorkflowStateService(pm).get_status("demo")

    assert status.next_action.type == "plan_episodes"
    assert status.content is not None
    assert not status.content.project_complete


def test_edit_timelines_are_stated_before_the_videos_are_complete(tmp_path: Path) -> None:
    """剪辑时间线只陈述本类内容：视频后来又缺了，已有的剪辑时间线照样列出，下一步回到补视频。"""

    pm, project_path = _make_project(tmp_path, "narration")
    _one_complete_episode(pm, project_path)
    timeline_id = _create_edit_timeline(pm)
    (project_path / resource_relative_path("videos", "E1S01")).unlink()

    status = WorkflowStateService(pm).get_status("demo", episode=1)

    assert status.next_action.type == "generate_videos"
    assert status.artifacts["edit_timelines"] == {"timeline_ids": [timeline_id]}
    assert status.content is not None
    assert not status.content.episode_complete


def _create_edit_timeline(pm: ProjectManager, episode: int = 1) -> str:
    """按脚本机械新建一条剪辑时间线，让该集走完「剪辑」一步。"""

    readout = asyncio.run(
        EditTimelineService(pm).create_from_script(
            "demo", episode=episode, name="完整版", author=RevisionAuthor(kind="creator", user_id="u1")
        )
    )
    return readout.timeline.id


def _count_source_reads(monkeypatch: pytest.MonkeyPatch, project_path: Path) -> dict[str, int]:
    """记录 ``source/`` 直下每份源文被读取的次数，字节与文本两条读法都算。"""

    counts: dict[str, int] = {}
    source_dir = (project_path / "source").resolve()
    original_read_bytes = Path.read_bytes
    original_read_text = Path.read_text

    def _record(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            return
        if resolved.parent == source_dir:
            counts[resolved.name] = counts.get(resolved.name, 0) + 1

    def _counted_read_bytes(self: Path) -> bytes:
        _record(self)
        return original_read_bytes(self)

    def _counted_read_text(self: Path, *args: object, **kwargs: object) -> str:
        _record(self)
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", _counted_read_bytes)
    monkeypatch.setattr(Path, "read_text", _counted_read_text)
    return counts


def test_status_reads_each_source_file_exactly_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """修订号计算与分集排布共用同一次读取；源文越多，重复读的代价越大。"""

    pm, project_path = _make_project(tmp_path, "narration")
    register_project_sources(pm, "demo", whole_source={"novel.txt": "第一份原文", "extra.md": "第二份原文"})

    source_reads = _count_source_reads(monkeypatch, project_path)
    WorkflowStateService(pm).get_status("demo")

    assert source_reads == {"novel.txt": 1, "extra.md": 1}


@pytest.mark.parametrize("segment_overrides", [{}, {"pending_authoring": True}], ids=["clean", "pending_authoring"])
def test_completed_first_episode_does_not_hide_later_incomplete_episode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, segment_overrides: dict
) -> None:
    """跨集选择跳过已完成的集；集内还有待编写条目不影响它已完成。"""
    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": episode,
                "script_file": f"scripts/episode_{episode}.json",
                "ledger_status": "planned",
                "source_origin": "own" if episode == 1 else "none",
            }
            for episode in (1, 2)
        ]

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    generated_assets = _complete_episode_media(project_path)
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": [_valid_narration_segment(generated_assets=generated_assets, **segment_overrides)],
        },
    )
    _register_produced_artifacts(project_path)
    _create_edit_timeline(pm)

    original_load_project = pm.load_project
    load_calls = 0

    def _counted_load_project(project_name: str) -> dict:
        nonlocal load_calls
        load_calls += 1
        return original_load_project(project_name)

    monkeypatch.setattr(pm, "load_project", _counted_load_project)
    source_reads = _count_source_reads(monkeypatch, project_path)
    status = WorkflowStateService(pm).get_status("demo")

    assert load_calls == 1
    assert source_reads == {"novel.txt": 1, "episode_1.txt": 1}
    assert status.target is not None
    assert status.target.episode == 2
    assert status.next_action.type == "start_blank_script"


def test_stale_episode_stays_out_of_the_next_step(tmp_path: Path) -> None:
    """集规划状态为 stale 的集只在现状里陈述，不进建议的下一步。"""
    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 1,
                "script_file": "scripts/episode_1.json",
                "ledger_status": "planned",
                "source_range": {"source_file": "source/novel.txt", "start": 0, "end": 2},
            },
            {
                "episode": 2,
                "script_file": "scripts/episode_2.json",
                "ledger_status": "stale",
                "source_range": {"source_file": "source/novel.txt", "start": 2, "end": len(source_text)},
            },
        ]
        project[SOURCE_FINGERPRINTS_KEY] = compute_source_fingerprints(discover_sources(project_path, project))

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    generated_assets = _complete_episode_media(project_path)
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": [_valid_narration_segment(generated_assets=generated_assets)],
        },
    )
    _register_produced_artifacts(project_path)
    _create_edit_timeline(pm)

    service = WorkflowStateService(pm)
    first = service.get_status("demo", 1)
    assert first.content is not None
    assert first.content.episode_complete

    status = service.get_status("demo")
    assert status.target is not None
    assert status.target.episode == 2
    assert status.content is not None
    assert status.content.episode_plan_stale is True
    assert status.next_action.type == "none"
    assert not workflow_finished(status)
    assert not status.content.project_complete

    stale = service.get_status("demo", 2)
    assert stale.content is not None
    assert stale.content.episode_plan_stale is True
    assert stale.next_action.type == "none"


def test_episode_next_steps_follow_the_ledger_and_match_the_per_episode_status(tmp_path: Path) -> None:
    """逐集清单按账本顺序给出每一集的下一步，与按集查询的制作状态相同。"""
    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        bounds = {3: (0, 1), 1: (1, 2), 2: (2, len(source_text))}
        project["episodes"] = [
            {
                "episode": episode,
                "script_file": f"scripts/episode_{episode}.json",
                "ledger_status": status,
                "source_range": {
                    "source_file": "source/novel.txt",
                    "start": bounds[episode][0],
                    "end": bounds[episode][1],
                },
            }
            for episode, status in ((3, "planned"), (1, "planned"), (2, "stale"))
        ]
        project[SOURCE_FINGERPRINTS_KEY] = compute_source_fingerprints(discover_sources(project_path, project))

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    generated_assets = _complete_episode_media(project_path)
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": [_valid_narration_segment(generated_assets=generated_assets)],
        },
    )
    _register_produced_artifacts(project_path)
    _create_edit_timeline(pm)
    service = WorkflowStateService(pm)

    steps = service.get_episode_next_steps("demo").episodes

    assert [step.episode for step in steps] == [3, 1, 2]
    assert [step.next_action.type if step.next_action else None for step in steps] == [
        "start_blank_script",
        None,
        "none",
    ]
    assert [step.episode_complete for step in steps] == [False, True, False]
    assert [step.plan_stale for step in steps] == [False, False, True]
    for step in steps:
        if step.episode_complete:
            continue
        assert step.next_action == service.get_status("demo", step.episode).next_action


def test_episode_next_steps_are_empty_while_the_migration_has_failed(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "planned"}]
        ),
    )
    record_migration_failure(project_path, ValueError("step failed"), schema_version=1)

    assert WorkflowStateService(pm).get_episode_next_steps("demo").episodes == []


def test_legacy_stale_episode_without_baseline_requires_planning_reset(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[
                {
                    "episode": 1,
                    "script_file": "scripts/episode_1.json",
                    "ledger_status": "stale",
                    "source_origin": "whole_source",
                }
            ]
        ),
    )
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": [{"segment_id": "E1S01"}]})

    status = WorkflowStateService(pm).get_status("demo")
    assert status.next_action.type == "reset_episode_planning"
    assert status.next_action.args == {}


def test_requested_missing_episode_is_an_issue_not_a_blocker(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "planned"}],
            **{SOURCE_FINGERPRINTS_KEY: compute_source_fingerprints(discover_sources(project_path, project))},
        ),
    )

    status = WorkflowStateService(pm).get_status("demo", 2)
    assert status.blockers == []
    assert [issue.code for issue in status.issues] == ["episode_unavailable"]
    assert status.target is not None
    assert status.target.episode == 1


def _cut_whole_source(pm: ProjectManager, project_path: Path, source_file: str, end: int) -> None:
    """账本切出一集覆盖 ``source_file`` 的 ``[0, end)``，并记下参与源文的指纹。"""

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 1,
                "title": "第一集",
                "script_file": "scripts/episode_1.json",
                "ledger_status": "planned",
                "source_origin": "whole_source",
                "source_range": {"source_file": source_file, "start": 0, "end": end},
            }
        ]
        project[SOURCE_FINGERPRINTS_KEY] = compute_source_fingerprints(discover_sources(project_path, project))

    pm.update_project("demo", _plan)


def test_source_uploaded_after_planning_continues_planning_without_reset(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    register_project_sources(pm, "demo", whole_source={"b.txt": "已规划"})
    _cut_whole_source(pm, project_path, "source/b.txt", 3)
    register_project_sources(pm, "demo", whole_source={"a.txt": "新增"})

    status = WorkflowStateService(pm).get_status("demo")
    assert status.next_action.type != "reset_episode_planning"
    assert status.operations["plan_episodes"].state == "admitted"
    assert status.content is not None
    assert status.content.source_remaining is True


def test_unregistered_file_in_source_is_not_whole_source(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    register_project_sources(pm, "demo", whole_source={"b.txt": "已规划"})
    _cut_whole_source(pm, project_path, "source/b.txt", 3)
    before = WorkflowStateService(pm).get_status("demo", 1)

    (project_path / "source" / "a.txt").write_text("没有登记的文件", encoding="utf-8")
    (project_path / "source" / "episode_2.txt").write_text("没有登记的集文件", encoding="utf-8")

    after = WorkflowStateService(pm).get_status("demo", 1)
    assert after.content is not None
    assert before.content is not None
    assert after.content.source_remaining is False
    assert after.content.episode_count == before.content.episode_count == 1
    assert after.next_action.type == before.next_action.type
    assert after.source_revision == before.source_revision
    assert [entry["source_origin"] for entry in pm.load_project("demo")["episodes"]] == ["whole_source"]


def test_decomposed_recorded_source_does_not_trigger_planning_reset(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    decomposed_name = unicodedata.normalize("NFD", "é.txt")
    register_project_sources(pm, "demo", whole_source={decomposed_name: "已规划"})
    _cut_whole_source(pm, project_path, f"source/{decomposed_name}", 3)

    status = WorkflowStateService(pm).get_status("demo")
    assert status.next_action.type != "reset_episode_planning"
    assert status.content is not None
    assert status.content.source_remaining is False


def test_whitespace_only_source_is_missing_project_input(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path, " \n\t ")

    status = WorkflowStateService(pm).get_status("demo")
    assert status.next_action.type == "collect_project_input"


def test_non_boolean_grid_storyboard_is_an_issue_not_a_blocker(tmp_path: Path) -> None:
    pm, _project_path = _make_project(tmp_path, "ad")
    pm.update_project("demo", lambda project: project.update(grid_storyboard="false"))

    status = WorkflowStateService(pm).get_status("demo")
    assert status.project.grid_storyboard is False
    assert status.blockers == []
    assert status.issues[0].code == "invalid_grid_storyboard"


@pytest.mark.parametrize(
    ("field", "value", "blocker_code"),
    [
        ("content_mode", [], "invalid_content_mode"),
        ("generation_mode", {}, "invalid_generation_mode"),
    ],
)
def test_non_string_project_mode_returns_blocker(tmp_path: Path, field: str, value: object, blocker_code: str) -> None:
    pm, _project_path = _make_project(tmp_path, "ad")
    pm.update_project("demo", lambda project: project.update({field: value}))

    status = WorkflowStateService(pm).get_status("demo")
    assert status.blockers[0].code == blocker_code
    assert status.next_action.type == "none"


@pytest.mark.parametrize("ledger_status", [[], {}])
def test_non_string_ledger_status_is_an_issue(tmp_path: Path, ledger_status: object) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[
                {
                    "episode": 1,
                    "script_file": "scripts/episode_1.json",
                    "ledger_status": ledger_status,
                }
            ]
        ),
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.target is None
    assert status.blockers == []
    assert status.issues[0].code == "invalid_ledger_status"


@pytest.mark.parametrize("target_duration", [None, 0, -1, False, "30"])
def test_invalid_ad_target_duration_is_an_issue(tmp_path: Path, target_duration: object) -> None:
    pm, _project_path = _make_project(tmp_path, "ad")
    pm.update_project("demo", lambda project: project.update(target_duration=target_duration))

    status = WorkflowStateService(pm).get_status("demo")
    assert status.blockers == []
    assert status.issues[0].code == "invalid_target_duration"


def test_invalid_asset_definition_is_an_issue(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    sheet = "characters/invalid.png"
    _write_artifact(project_path, sheet)
    pm.update_project(
        "demo",
        lambda project: project.update(characters={"坏描述角色": {"description": 3, "character_sheet": sheet}}),
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.blockers == []
    assert status.issues[0].code == "invalid_asset_definitions"


@pytest.mark.parametrize(
    ("bucket", "field", "entry"),
    [
        ("characters", "characters_in_shot", {"description": ""}),
        ("characters", "characters_in_shot", {}),
        ("scenes", "scenes", {"description": ""}),
        ("props", "props", {"description": ""}),
    ],
)
def test_asset_without_description_is_not_suggested_for_generation(
    tmp_path: Path, bucket: str, field: str, entry: dict
) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    pm.update_project("demo", lambda project: project.update({bucket: {"无描述资产": entry}}))
    _write_registered_script(
        project_path,
        {"episode": 1, "title": "广告", "content_mode": "ad", "shots": [_valid_ad_shot(**{field: ["无描述资产"]})]},
    )

    status = WorkflowStateService(pm).get_status("demo")

    assert status.blockers == []
    assert status.next_action.type != "generate_asset_sheets"


@pytest.mark.parametrize("kind", ["product", "derivative", "owner_and_derivative", "blocked_derivative"])
def test_episode_sheet_suggestion_matches_batch_targets(tmp_path: Path, kind: str) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    if kind == "product":
        pm.add_product("demo", "杯子", "透明杯")
        pm.update_project("demo", lambda project: project["products"]["杯子"].update({"selling_points": ["轻便"]}))
        shot = _valid_ad_shot(products_in_shot=["杯子"])
    else:
        pm.add_character("demo", "Alice", "勇敢的少女")
        pm.update_project(
            "demo",
            lambda project: project["characters"]["Alice"].update(
                {"derivatives": {"战损": {"description": "衣服破损"}}}
            ),
        )
        if kind == "derivative":
            _write_artifact(project_path, "characters/Alice.png")
            pm.update_project_character_sheet("demo", "Alice", "characters/Alice.png")
            register_current_artifact(project_path, ArtifactKey.asset_sheet("character", "Alice"))
        elif kind == "blocked_derivative":
            pm.update_project("demo", lambda project: project["characters"]["Alice"].update({"description": ""}))
        shot = _valid_ad_shot(characters_in_shot=["Alice/战损"])
    script = {"episode": 1, "title": "广告", "content_mode": "ad", "shots": [shot]}
    _write_registered_script(project_path, script)
    project = pm.load_project("demo")
    plan = plan_asset_sheet_batch(
        project,
        active_artifact_currency_resolver(project_path, project),
        AssetSheetScope(episode_id=1),
        referenced=episode_referenced_assets(project, script),
    )

    status = WorkflowStateService(pm).get_status("demo")

    if kind in {"derivative", "owner_and_derivative"}:
        character_sheets = status.artifacts["asset_sheets"]["character"]
        assert "Alice" not in (
            character_sheets["current_ids"] + character_sheets["missing_ids"] + character_sheets["stale_ids"]
        )
    if plan.target_ids:
        assert status.next_action.type == "generate_asset_sheets"
        assert status.next_action.args == {"episode_id": 1}
        assert set(status.next_action.requested_ids) == {unit_id.split("/", 1)[1] for unit_id in plan.target_ids}
    else:
        assert status.next_action.type != "generate_asset_sheets"


def test_a_missing_sheet_the_episode_does_not_reference_does_not_hold_it_back(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    pm.update_project("demo", lambda project: project.update({"props": {"别集的道具": {"description": "古玉"}}}))
    _write_registered_script(
        project_path,
        {"episode": 1, "title": "广告", "content_mode": "ad", "shots": [_valid_ad_shot()]},
    )

    status = WorkflowStateService(pm).get_status("demo")

    assert status.next_action.type != "generate_asset_sheets"


async def test_unreferenced_sheet_is_never_planned_or_hashed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    pm.add_character("demo", "Alice", "配角")
    sheet = "characters/Alice.png"
    _write_artifact(project_path, sheet)
    pm.update_project_character_sheet("demo", "Alice", sheet)
    _write_registered_script(
        project_path,
        {"episode": 1, "title": "广告", "content_mode": "ad", "shots": [_valid_ad_shot()]},
    )
    register_current_artifact(project_path, ArtifactKey.asset_sheet("character", "Alice"))
    digest = artifact_planner.visual_file_digest

    def check_digest(path):
        assert path != project_path / sheet
        return digest(path)

    resolve_key = artifact_planner.TargetStatePlanner.resolve_key

    def check_key(planner, key):
        assert key != ArtifactKey.asset_sheet("character", "Alice")
        return resolve_key(planner, key)

    async def no_tasks(**kwargs):
        assert kwargs["task_type"] != "character"
        return []

    monkeypatch.setattr(artifact_planner, "visual_file_digest", check_digest)
    monkeypatch.setattr("lib.artifacts.planner_context.visual_file_digest", check_digest)
    monkeypatch.setattr("lib.artifacts.planner_assets.visual_file_digest", check_digest)
    monkeypatch.setattr("lib.artifacts.planner_media.visual_file_digest", check_digest)
    monkeypatch.setattr(artifact_planner.TargetStatePlanner, "resolve_key", check_key)
    monkeypatch.setattr("server.services.project.workflow_planner.get_active_tasks_for_resources", no_tasks)
    service = WorkflowStateService(pm)
    for episode in (None, 1):
        status = service.get_status("demo", episode)
        assert status.artifacts["asset_sheets"]["character"] == {"current_ids": [], "missing_ids": [], "stale_ids": []}
        plan = await WorkflowPlanner(pm).get_plan("demo", WorkflowPlanRequest(episode_id=episode))
        assert plan.status == status
    assert service.get_episode_next_steps("demo").episodes[0].next_action == status.next_action


def test_referenced_asset_reminders_stay_out_of_the_next_step(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    for name in ("Alice", "Carol"):
        pm.add_character("demo", name, "红衣")
        _write_artifact(project_path, f"characters/{name}.png")
        pm.update_project_character_sheet("demo", name, f"characters/{name}.png")
        register_current_artifact(project_path, ArtifactKey.asset_sheet("character", name))
    pm.update_project("demo", lambda project: project["characters"].update({"Bob": {"description": ""}}))
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "shots": [_valid_ad_shot(characters_in_shot=["Alice", "Bob"])],
        },
    )
    for name in ("Alice", "Carol"):
        pm.update_project("demo", lambda project, name=name: project["characters"][name].update(description="蓝衣"))

    status = WorkflowStateService(pm).get_status("demo")

    assert status.content is not None
    assert status.content.referenced_asset_sheets_stale == ["Alice"]
    assert status.content.referenced_assets_without_description == ["Bob"]
    assert status.next_action.type == "generate_storyboards"


def test_missing_ledger_script_binding_is_an_issue(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(episodes=[{"episode": 1, "ledger_status": "planned"}]),
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.target is None
    assert status.issues[0].code == "invalid_script_binding"
    assert status.next_action.type == "none"


def test_script_episode_must_match_ledger_target(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[
                {
                    "episode": 2,
                    "script_file": "scripts/episode_1.json",
                    "ledger_status": "planned",
                }
            ]
        ),
    )
    draft_dir = project_path / "drafts" / "episode_2"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 2)
    script_plan_path = draft_dir / "script_plan_segments.json"
    atomic_write_json(script_plan_path, {"episode": 2, "segments": [{"segment_id": "E2S01"}]})
    revision = script_review.content_fingerprint(script_plan_path)
    assert revision is not None

    def _confirm(project: dict) -> None:
        script_review.apply_confirmation(project, 2, revision, "now")

    pm.update_project("demo", _confirm)
    bound = {
        "episode": 2,
        "title": "第二集",
        "content_mode": "narration",
        "segments": [_valid_narration_segment(segment_id="E2S01")],
    }
    _write_registered_script(project_path, bound, episode=2)
    _edit_claimed_script(project_path, {**bound, "episode": 1})

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "blocked"
    assert status.issues[0].code == "artifact_currency_unavailable"
    assert "does not match its project binding" in status.issues[0].reason
    assert status.next_action.type == "none"


def test_malformed_script_collection_is_an_issue_not_an_exception(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    _write_registered_script(
        project_path, {"episode": 1, "title": "广告", "content_mode": "ad", "shots": [_valid_ad_shot()]}
    )
    _edit_claimed_script(project_path, {"episode": 1, "content_mode": "ad", "shots": {"not": "a list"}})

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "blocked"
    assert status.issues[0].code == "artifact_currency_unavailable"
    assert "shots" in status.issues[0].reason
    assert status.next_action.type == "none"


def test_non_object_script_is_an_issue_not_an_exception(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    _write_registered_script(
        project_path, {"episode": 1, "title": "广告", "content_mode": "ad", "shots": [_valid_ad_shot()]}
    )
    _edit_claimed_script(project_path, [])

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "blocked"
    assert status.issues[0].code == "artifact_currency_unavailable"
    assert "must contain an object" in status.issues[0].reason


@pytest.mark.parametrize(
    ("mode", "script_plan_filename", "script_plan_payload", "items_key"),
    [
        ("narration", "script_plan_segments.json", {"segments": []}, "segments"),
        ("drama", "script_plan_normalized_script.json", {"scenes": []}, "scenes"),
    ],
)
def test_legacy_storyboard_script_without_duration_remains_resumable(
    tmp_path: Path,
    mode: str,
    script_plan_filename: str,
    script_plan_payload: dict,
    items_key: str,
) -> None:
    pm, project_path = _make_project(tmp_path, mode)
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "planned"}]
        ),
    )
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    script_plan_path = draft_dir / script_plan_filename
    atomic_write_json(script_plan_path, script_plan_payload)
    revision = script_review.content_fingerprint(script_plan_path)
    assert revision is not None
    pm.update_project(
        "demo", lambda project: script_review.apply_confirmation(project, 1, revision, "2026-08-11T00:00:00Z")
    )
    item = (
        _valid_narration_segment(duration_seconds=None)
        if mode == "narration"
        else _valid_drama_scene(duration_seconds=None)
    )
    item.pop("duration_seconds")
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": mode,
            items_key: [item],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "current"
    assert not status.blockers


def _confirmed_narration_project_with_script(
    tmp_path: Path, plan_segments: list[dict], script_segments: list[dict]
) -> tuple[ProjectManager, Path, str]:
    """造一个 script_plan 已确认、剧本已登记的 narration 项目，返回整集 script_plan 指纹。"""
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "planned"}]
        ),
    )
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    script_plan_path = draft_dir / "script_plan_segments.json"
    atomic_write_json(script_plan_path, {"segments": plan_segments})
    revision = script_review.content_fingerprint(script_plan_path)
    assert revision is not None
    pm.update_project(
        "demo", lambda project: script_review.apply_confirmation(project, 1, revision, "2026-08-11T00:00:00Z")
    )
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": script_segments,
        },
    )
    return pm, project_path, revision


def _plan_segment(segment_id: str, novel_text: str) -> dict:
    return {
        "segment_id": segment_id,
        "novel_text": novel_text,
        "duration_seconds": 4,
        "segment_break": False,
        "characters_in_segment": [],
        "scenes": [],
        "props": [],
    }


def test_legacy_narration_scenes_skeleton_remains_resumable(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "完整原文"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 1,
                "script_file": "scripts/episode_1.json",
                "ledger_status": "planned",
            }
        ]

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "scenes": [_valid_drama_scene()],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "current"
    assert status.next_action.requested_ids == ["E1S01"]


def test_empty_formal_script_is_legal_and_asks_for_items(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    _write_registered_script(
        project_path,
        {"episode": 1, "title": "广告", "content_mode": "ad", "shots": []},
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.blockers == []
    assert status.issues == []
    assert status.artifacts["script"]["state"] == "current"
    assert status.content is not None
    assert (status.content.formal_script, status.content.script_item_count) == ("present", 0)
    assert status.next_action.type == "add_script_items"


def test_script_entry_without_required_id_is_an_issue(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    _write_registered_script(
        project_path, {"episode": 1, "title": "广告", "content_mode": "ad", "shots": [_valid_ad_shot()]}
    )
    _edit_claimed_script(project_path, {"episode": 1, "content_mode": "ad", "shots": [{"duration_seconds": 4}]})

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "blocked"
    assert status.issues[0].code == "artifact_currency_unavailable"
    assert "item 0 has no identity" in status.issues[0].reason


def test_optional_product_sheet_does_not_block_ad_media(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    product_image = "products/original.png"
    _write_artifact(project_path, product_image)

    def _add_product(project: dict) -> None:
        project["products"] = {
            "杯子": {
                "description": "透明杯",
                "reference_images": [product_image],
                "selling_points": ["轻便"],
            }
        }

    pm.update_project("demo", _add_product)
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "shots": [_valid_ad_shot()],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")

    assert status.artifacts["asset_sheets"]["product"]["missing_ids"] == []
    assert status.next_action.type == "generate_storyboards"


def test_schema8_ad_reference_video_does_not_treat_an_unregistered_file_as_current(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad", generation_mode="reference_video")
    video_path = "reference_videos/E1U1.mp4"
    _write_artifact(project_path, video_path)
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "video_units": [_valid_video_unit(unit_id="E1U1", generated_assets={"video_clip": video_path})],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["videos"] == {
        "current_ids": [],
        "missing_ids": ["E1U1"],
        "stale_ids": [],
    }


def test_schema8_workflow_accepts_a_registered_manual_reference_video(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad", generation_mode="reference_video")
    video_path = "reference_videos/E1U1.mp4"
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "video_units": [_valid_video_unit(unit_id="E1U1", generated_assets={"video_clip": video_path})],
        },
    )
    staged = project_path / "reference_videos" / ".E1U1.upload.mp4"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(b"manual-video")
    VersionManager(project_path).commit_staged_version(
        "reference_videos",
        "E1U1",
        "",
        staged_file=staged,
        current_file=project_path / video_path,
        source=MANUAL_UPLOAD_VERSION_SOURCE,
    )
    register_current_resource_artifact(
        project_path, resource_type="reference_videos", resource_id="E1U1", script_file="scripts/episode_1.json"
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["videos"] == {
        "current_ids": ["E1U1"],
        "missing_ids": [],
        "stale_ids": [],
    }
    assert status.next_action.type == "create_edit_timeline"


def test_schema8_workflow_does_not_parse_an_unclaimed_malformed_script(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    pm.update_project("demo", lambda project: project.update(brief="夏季新品"))
    (project_path / "scripts" / "episode_1.json").write_text("{", encoding="utf-8")

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"] == {"state": "missing", "path": "scripts/episode_1.json"}
    assert status.blockers == []
    assert status.next_action.type == "generate_script"


def test_schema8_manifest_reports_current_stale_missing_and_blocked_without_file_fallback(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    sheet_path = "characters/Alice.png"
    storyboard_path = "storyboards/scene_E1S01.png"
    _write_artifact(project_path, sheet_path)
    _write_artifact(project_path, storyboard_path)

    def _seed(project: dict) -> None:
        project["characters"] = {
            "Alice": {
                "description": "red coat",
                "character_sheet": sheet_path,
            }
        }

    pm.update_project("demo", _seed)
    script_path = project_path / "scripts" / "episode_1.json"
    script = {
        "episode": 1,
        "title": "广告",
        "content_mode": "ad",
        "shots": [
            _valid_ad_shot(
                characters_in_shot=["Alice"],
                image_prompt="red coat hero",
                generated_assets={"storyboard_image": storyboard_path},
            )
        ],
    }
    atomic_write_json(script_path, script)
    _register_produced_artifacts(project_path)

    current = WorkflowStateService(pm).get_status("demo")
    assert current.artifacts["script"]["state"] == "current"
    assert current.artifacts["asset_sheets"]["character"]["current_ids"] == ["Alice"]
    assert current.artifacts["storyboards"]["current_ids"] == ["E1S01"]

    pm.update_project("demo", lambda project: project["characters"]["Alice"].update(description="blue coat"))
    script["shots"][0]["image_prompt"] = "blue coat hero"
    atomic_write_json(script_path, script)
    stale = WorkflowStateService(pm).get_status("demo")
    assert stale.artifacts["asset_sheets"]["character"]["stale_ids"] == ["Alice"]
    assert stale.artifacts["storyboards"]["stale_ids"] == ["E1S01"]

    adapter = ProjectArtifactManifestAdapter(project_path)
    adapter.delete_entry(ArtifactKey.episode_storyboard(1, "E1S01"))
    missing = WorkflowStateService(pm).get_status("demo")
    assert missing.artifacts["storyboards"]["missing_ids"] == ["E1S01"]

    register_current_artifact(project_path, ArtifactKey.episode_storyboard(1, "E1S01"))
    storyboard_file = project_path / storyboard_path
    storyboard_file.unlink()
    storyboard_file.symlink_to(project_path / sheet_path)
    blocked = WorkflowStateService(pm).get_status("demo")
    assert blocked.artifacts["storyboards"]["state"] == "blocked"
    assert any(item.code == "artifact_symlink" for item in blocked.issues)


def test_ad_reference_video_does_not_hydrate_legacy_shots(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad", generation_mode="reference_video")
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "shots": [_valid_ad_shot()],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert any(blocker.code == "invalid_project_mode" for blocker in status.issues)


def test_stale_episode_is_stated_but_stays_out_of_the_next_step(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 1,
                "script_file": "scripts/episode_1.json",
                "ledger_status": "stale",
            }
        ]

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "content_mode": "narration",
            "segments": [{"segment_id": "E1S01", "generated_assets": {}}],
        },
    )
    script_plan_path = draft_dir / "script_plan_segments.json"
    pm.update_project(
        "demo",
        lambda project: project["episodes"][0].update(
            {script_review.STALE_SCRIPT_PLAN_REVISION_FIELD: script_review.content_fingerprint(script_plan_path)}
        ),
    )

    status = WorkflowStateService(pm).get_status("demo", 1)
    assert status.artifacts["script_plan"]["state"] == "stale"
    assert status.content is not None
    assert status.content.episode_plan_stale is True
    assert status.content.expected_stale_script_plan_revision == script_review.published_revision(
        script_review.content_fingerprint(script_plan_path)
    )
    assert status.next_action.type == "none"


def test_stale_episode_advances_after_script_plan_is_rebuilt(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    script_plan_path = draft_dir / "script_plan_segments.json"
    atomic_write_json(script_plan_path, {"episode": 1, "segments": [{"segment_id": "E1S01"}]})
    old_revision = script_review.content_fingerprint(script_plan_path)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 1,
                "script_file": "scripts/episode_1.json",
                "ledger_status": "stale",
                script_review.STALE_SCRIPT_PLAN_REVISION_FIELD: old_revision,
            }
        ]

    pm.update_project("demo", _plan)
    service = WorkflowStateService(pm)
    assert service.get_status("demo").content.episode_plan_stale is True

    atomic_write_json(script_plan_path, {"episode": 1, "segments": [{"segment_id": "E1S02"}]})
    _register_script_plan(project_path)
    rebuilt = service.get_status("demo")
    assert rebuilt.next_action.type == "confirm_script_plan"
    assert rebuilt.next_action.requires_confirmation is True


@pytest.mark.parametrize("spelling", ["prefixed", "bare"])
def test_identical_stale_script_plan_rebuild_advances_after_explicit_completion(tmp_path: Path, spelling: str) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    script_plan_path = draft_dir / "script_plan_segments.json"
    content = {"episode": 1, "segments": [{"segment_id": "E1S01"}]}
    atomic_write_json(script_plan_path, content)
    baseline = script_review.content_fingerprint(script_plan_path)
    assert baseline is not None
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[
                {
                    "episode": 1,
                    "script_file": "scripts/episode_1.json",
                    "ledger_status": "stale",
                    script_review.STALE_SCRIPT_PLAN_REVISION_FIELD: baseline,
                }
            ]
        ),
    )
    service = WorkflowStateService(pm)
    before = service.get_status("demo", 1)
    assert before.content is not None
    assert before.content.episode_plan_stale is True
    assert before.content.expected_stale_script_plan_revision == script_review.published_revision(baseline)

    atomic_write_json(script_plan_path, content)
    _register_script_plan(project_path)
    still_pending = service.get_status("demo", 1)
    assert still_pending.content is not None
    assert still_pending.content.episode_plan_stale is True
    expected = before.content.expected_stale_script_plan_revision
    assert expected is not None
    script_review.complete_stale_script_plan_rebuild(
        pm, "demo", 1, expected if spelling == "prefixed" else expected.removeprefix("sha256-v1:")
    )

    completed = service.get_status("demo")
    assert completed.next_action.type == "confirm_script_plan"


def test_null_baseline_stale_rebuild_requires_confirming_the_rebuilt_script_plan(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[
                {
                    "episode": 1,
                    "script_file": "scripts/episode_1.json",
                    "ledger_status": "stale",
                    script_review.STALE_SCRIPT_PLAN_REVISION_FIELD: None,
                }
            ]
        ),
    )
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    script_plan_path = draft_dir / "script_plan_segments.json"
    atomic_write_json(script_plan_path, {"episode": 1, "segments": [{"segment_id": "E1S00"}]})
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "旧剧本",
            "content_mode": "narration",
            "segments": [_valid_narration_segment()],
        },
    )
    script_plan_path.unlink()
    service = WorkflowStateService(pm)
    awaiting_rebuild = service.get_status("demo", 1)
    assert awaiting_rebuild.content is not None
    assert awaiting_rebuild.content.episode_plan_stale is True

    atomic_write_json(script_plan_path, {"episode": 1, "segments": [{"segment_id": "E1S01"}]})
    _register_script_plan(project_path)
    script_review.complete_stale_script_plan_rebuild(pm, "demo", 1, None)

    pending_review = service.get_status("demo")
    assert pending_review.next_action.type == "confirm_script_plan"
    revision = script_review.content_fingerprint(script_plan_path)
    assert revision is not None

    def _confirm(project: dict) -> None:
        script_review.apply_confirmation(project, 1, revision, "now")

    pm.update_project("demo", _confirm)
    confirmed = service.get_status("demo")
    assert confirmed.next_action.type == "generate_storyboards"


def test_unconfirmed_script_plan_points_to_confirm_and_ignores_legacy_invalid_file(tmp_path: Path) -> None:
    from lib.episode.episode_paths import REFERENCE_VIDEO_SCRIPT_PLAN_QUARANTINE_FILENAME

    pm, project_path = _make_project(tmp_path, "drama", generation_mode="reference_video")
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "planned"}]
        ),
    )
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_reference_units.json", {"units": []})
    _register_script_plan(project_path)
    legacy_invalid = draft_dir / REFERENCE_VIDEO_SCRIPT_PLAN_QUARANTINE_FILENAME
    legacy_invalid.write_text('{"legacy": true}', encoding="utf-8")

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script_plan"]["state"] == "current"
    assert status.blockers == []
    assert status.next_action.type == "confirm_script_plan"
    assert legacy_invalid.read_text(encoding="utf-8") == '{"legacy": true}'


def _narration_project_with_confirmed_plan(tmp_path: Path, *, write_script: bool) -> tuple[ProjectManager, Path, Path]:
    """script_plan 已确认的 narration 项目；``write_script`` 为真时正式脚本已登记。返回脚本规划路径。"""
    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "planned"}]
        ),
    )
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    script_plan_path = draft_dir / "script_plan_segments.json"
    atomic_write_json(script_plan_path, {"segments": [_plan_segment("E1S01", "旧内容")]})
    revision = script_review.content_fingerprint(script_plan_path)
    assert revision is not None
    pm.update_project(
        "demo", lambda project: script_review.apply_confirmation(project, 1, revision, "2026-08-11T00:00:00Z")
    )
    _register_script_plan(project_path)
    if write_script:
        _write_registered_script(
            project_path,
            {
                "episode": 1,
                "title": "第一集",
                "content_mode": "narration",
                "segments": [_valid_narration_segment()],
            },
        )
    return pm, project_path, script_plan_path


def test_unconfirmed_script_plan_rerun_only_shows_as_pending_review(tmp_path: Path) -> None:
    """已有正式脚本时重跑脚本规划而未确认：内容确认转为待确认，正式脚本仍时新，下游照常推进。"""
    pm, project_path, script_plan_path = _narration_project_with_confirmed_plan(tmp_path, write_script=True)
    atomic_write_json(script_plan_path, {"segments": [_plan_segment("E1S01", "新内容")]})
    _register_script_plan(project_path)

    status = WorkflowStateService(pm).get_status("demo")

    assert status.gates["script_plan_review"]["state"] == "pending"
    assert status.artifacts["script"]["state"] == "current"
    assert not status.blockers
    assert status.next_action.type == "generate_storyboards"


def test_confirmed_script_plan_change_keeps_the_formal_script_current(tmp_path: Path) -> None:
    """正式脚本是该集唯一的内容真相：脚本规划内容变化并被确认，也不回头把正式脚本判过期。"""
    pm, project_path, script_plan_path = _narration_project_with_confirmed_plan(tmp_path, write_script=True)
    atomic_write_json(script_plan_path, {"segments": [_plan_segment("E1S01", "新内容")]})
    new_revision = script_review.content_fingerprint(script_plan_path)
    assert new_revision is not None
    pm.update_project(
        "demo", lambda project: script_review.apply_confirmation(project, 1, new_revision, "2026-08-12T00:00:00Z")
    )
    _register_script_plan(project_path)

    status = WorkflowStateService(pm).get_status("demo")

    assert status.artifacts["script"]["state"] == "current"
    assert status.next_action.type == "generate_storyboards"


def test_confirmed_script_plan_without_formal_script_asks_to_confirm_again(tmp_path: Path) -> None:
    """已确认却缺正式脚本：下一步是重新确认（确认即转出正式脚本），不给无从下手的 generate_script。"""
    pm, _project_path, _script_plan_path = _narration_project_with_confirmed_plan(tmp_path, write_script=False)
    service = WorkflowStateService(pm)

    first = service.get_status("demo")
    second = service.get_status("demo")

    for status in (first, second):
        assert status.artifacts["script"]["state"] == "missing"
        assert status.next_action.type == "confirm_script_plan"
        assert status.next_action.requires_confirmation is True
        assert status.next_action.args == {"episode_id": 1}


def test_ad_without_script_still_asks_to_generate_the_script(tmp_path: Path) -> None:
    """ad 没有脚本规划，缺剧本时仍由 generate_script 直接产出。"""
    pm, _project_path = _make_project(tmp_path, "ad")
    pm.update_project("demo", lambda project: project.update(brief="夏季新品"))

    status = WorkflowStateService(pm).get_status("demo")

    assert status.artifacts["script"]["state"] == "missing"
    assert status.next_action.type == "generate_script"
    assert status.next_action.args == {"episode_id": 1}


def test_blocked_final_script_is_not_reclassified_as_stale_by_provenance(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "drama")
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "planned"}]
        ),
    )
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    script_plan_path = draft_dir / "script_plan_normalized_script.json"
    atomic_write_json(script_plan_path, {"scenes": []})
    revision = script_review.content_fingerprint(script_plan_path)
    assert revision is not None
    pm.update_project(
        "demo", lambda project: script_review.apply_confirmation(project, 1, revision, "2026-08-11T00:00:00Z")
    )
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "drama",
            "scenes": [_valid_drama_scene()],
        },
    )
    _edit_claimed_script(project_path, [])

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "blocked"
    assert status.issues[0].code == "artifact_currency_unavailable"
    assert "must contain an object" in status.issues[0].reason
    assert status.next_action.type == "none"


def test_script_id_must_match_the_shared_storyboard_pattern(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "content_mode": "ad",
            "shots": [{"shot_id": "bad id", "duration_seconds": 4, "generated_assets": {}}],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.issues[0].code == "invalid_script_id"


def test_ad_reference_replan_shell_requests_repair_before_generation(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad", generation_mode="reference_video")
    video_path = "reference_videos/E1U1.mp4"
    _write_artifact(project_path, video_path)
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "video_units": [
                {
                    "unit_id": "E1U1",
                    "text": "",
                    "duration_seconds": 0,
                    "needs_replan": True,
                    "generated_assets": {"video_clip": video_path},
                }
            ],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["videos"]["stale_ids"] == ["E1U1"]
    assert status.next_action.type == "repair_video_units"
    assert status.next_action.requested_ids == ["E1U1"]
    assert not status.blockers


@pytest.mark.parametrize("missing_field", ["voiceover_text", "image_prompt", "video_prompt"])
def test_structurally_incomplete_ad_script_blocks_media_progress(tmp_path: Path, missing_field: str) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    shot = _valid_ad_shot()
    shot.pop(missing_field)
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "shots": [shot],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "blocked"
    assert status.issues[0].code == "invalid_script_structure"
    assert status.next_action.type == "none"


def test_narration_script_without_source_text_blocks_media_progress(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "原文"
    _write_source(pm, project_path, source_text)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "consumed"}],
            **{SOURCE_FINGERPRINTS_KEY: compute_source_fingerprints(discover_sources(project_path, project))},
        ),
    )
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"segments": []})
    segment = _valid_narration_segment()
    segment.pop("novel_text")
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": [segment],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "blocked"
    assert status.issues[0].code == "invalid_script_structure"


def test_invalid_required_script_field_blocks_export(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "content_mode": "ad",
            "shots": [{"shot_id": "E1S01", "duration_seconds": -7, "generated_assets": {}}],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "blocked"
    assert status.issues[0].code == "invalid_script_structure"
    assert status.next_action.type == "none"


def _cut_everything(project: dict, docs: list) -> None:
    project["episodes"] = [
        {
            "episode": index,
            "source_origin": "whole_source",
            "source_range": {
                "source_file": unicodedata.normalize("NFC", doc.rel_path),
                "start": 0,
                "end": len(doc.text),
            },
        }
        for index, doc in enumerate(docs, start=1)
    ]
    project[SOURCE_FINGERPRINTS_KEY] = compute_source_fingerprints(docs)


def test_planning_completion_resolves_nfc_range_to_nfd_filesystem_path(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    register_project_sources(pm, "demo", whole_source={unicodedata.normalize("NFD", "truyện.txt"): "完整原文"})
    project = pm.load_project("demo")
    source = compute_source_revision(project_path, project, SourceScope(kind="all"))
    assert source.revision is not None
    _cut_everything(project, discover_sources(project_path, project))

    assert source_remaining(project, list(planning_docs(project, source))) is False


def test_planning_without_source_fingerprint_baseline_is_incomplete(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    register_project_sources(pm, "demo", whole_source={"novel.txt": "完整原文"})
    project = pm.load_project("demo")
    source = compute_source_revision(project_path, project, SourceScope(kind="all"))
    assert source.revision is not None

    assert source_remaining(project, list(planning_docs(project, source))) is True


def test_new_source_file_continues_planning_without_resetting_existing_fingerprints(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    register_project_sources(pm, "demo", whole_source={"z.txt": "已规划原文"})
    project = pm.load_project("demo")
    _cut_everything(project, discover_sources(project_path, project))
    pm.save_project("demo", project)
    register_project_sources(pm, "demo", whole_source={"a.txt": "新增原文"})

    status = WorkflowStateService(pm).get_status("demo")
    assert status.next_action.type != "reset_episode_planning"
    assert status.operations["plan_episodes"].state == "admitted"
    assert status.content is not None
    assert status.content.source_remaining is True


def test_planning_completion_follows_the_registered_file_order(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    register_project_sources(
        pm, "demo", whole_source={"b.txt": "第一份", unicodedata.normalize("NFD", "á.txt"): "第二份"}
    )
    project = pm.load_project("demo")
    docs = discover_sources(project_path, project)
    source = compute_source_revision(project_path, project, SourceScope(kind="all"))
    assert source.revision is not None
    assert [doc.rel_path for doc in planning_docs(project, source)] == [doc.rel_path for doc in docs]
    assert [unicodedata.normalize("NFC", doc.rel_path) for doc in docs] == ["source/b.txt", "source/á.txt"]
    _cut_everything(project, docs[:1])
    assert source_remaining(project, list(planning_docs(project, source))) is True
    _cut_everything(project, docs)

    assert source_remaining(project, list(planning_docs(project, source))) is False


def test_duplicate_reference_video_unit_ids_block_completion(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "drama", generation_mode="reference_video")
    source_text = "原文"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 1,
                "script_file": "scripts/episode_1.json",
                "ledger_status": "consumed",
            }
        ]

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_reference_units.json", {"units": []})
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "content_mode": "drama",
            "video_units": [
                {"unit_id": "E1U01", "duration_seconds": 4, "generated_assets": {}},
                {"unit_id": "E1U02", "duration_seconds": 4, "generated_assets": {}},
            ],
        },
    )
    _edit_claimed_script(
        project_path,
        {
            "episode": 1,
            "content_mode": "drama",
            "video_units": [
                {"unit_id": "E1U01", "duration_seconds": 4, "generated_assets": {}},
                {"unit_id": "E1U01", "duration_seconds": 4, "generated_assets": {}},
            ],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["script"]["state"] == "blocked"
    assert status.issues[0].code == "artifact_currency_unavailable"
    assert "duplicate resource identity 'E1U01'" in status.issues[0].reason


def test_reference_video_route_skips_storyboards_and_audio(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "drama", generation_mode="reference_video")
    source_text = "原文"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {
                "episode": 1,
                "script_file": "scripts/episode_1.json",
                "ledger_status": "consumed",
            }
        ]

    pm.update_project("demo", _plan)
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_reference_units.json", {"units": []})
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "drama",
            "video_units": [_valid_video_unit()],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.artifacts["storyboards"]["state"] == "not_applicable"
    assert status.artifacts["audio"]["state"] == "not_applicable"
    assert status.next_action.requested_ids == ["E1U01"]


def test_workflow_status_does_not_persist_read_time_script_migrations(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "drama", generation_mode="reference_video")
    source_text = "原文"
    _write_source(pm, project_path, source_text)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "consumed"}],
        ),
    )
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    atomic_write_json(draft_dir / "script_plan_reference_units.json", {"units": []})
    script_path = project_path / "scripts" / "episode_1.json"
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "drama",
            "video_units": [
                {
                    "unit_id": "E1U01",
                    "text": "镜头",
                    "duration_seconds": 8,
                    "generated_assets": {},
                }
            ],
        },
    )
    before = script_path.read_bytes()

    WorkflowStateService(pm).get_status("demo")
    assert script_path.read_bytes() == before
    assert not (script_path.parent / ".episode_1.json.lock").exists()


def test_unmigrated_project_reports_only_the_migration_blocker(tmp_path: Path) -> None:
    """产物清单是读取已生成产物的唯一口径：schema 低于支持基线的项目没有可读的登记，
    get_status 只报「未迁移」这一条阻断，不按文件是否在磁盘上倒推任何产物状态。"""
    from lib.project.project_schema import unsupported_project_schema_message

    pm, project_path = _make_project(tmp_path, "narration")
    _write_source(pm, project_path)
    _write_artifact(project_path, resource_relative_path("storyboards", "E1S01"))
    pm.update_project("demo", lambda project: project.update(schema_version=7))

    status = WorkflowStateService(pm).get_status("demo")
    assert [blocker.code for blocker in status.blockers] == [MIGRATION_FAILURE_CODE]
    assert status.blockers[0].path == MIGRATION_FAILURE_FILENAME
    assert status.blockers[0].reason == unsupported_project_schema_message(7)
    assert status.next_action.type == RETRY_MIGRATION_ACTION
    assert status.artifacts["script"] == {"state": "missing"}
    assert status.artifacts["storyboards"] == {"current_ids": [], "missing_ids": [], "stale_ids": []}


def test_workflow_status_does_not_persist_read_time_project_migrations(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    project_path_json = project_path / "project.json"
    project = pm.load_project("demo")
    project.pop("style_template_id", None)
    project["style"] = "Anime"
    atomic_write_json(project_path_json, project)
    before = project_path_json.read_bytes()

    status = WorkflowStateService(pm).get_status("demo")

    assert status.project.content_mode == "ad"
    assert project_path_json.read_bytes() == before


def test_nested_ledger_script_path_is_an_issue_before_dispatch(tmp_path: Path) -> None:
    pm, project_path = _make_project(tmp_path, "ad")
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[
                {
                    "episode": 1,
                    "title": "广告",
                    "script_file": "scripts/archive/custom.json",
                    "ledger_status": "planned",
                }
            ]
        ),
    )
    nested_script = project_path / "scripts" / "archive" / "custom.json"
    nested_script.parent.mkdir(parents=True)
    atomic_write_json(
        nested_script,
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "shots": [_valid_ad_shot()],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")
    assert status.target is None
    assert status.blockers == []
    assert status.issues[0].code == "invalid_script_path"
    assert status.next_action.type == "none"


def test_script_plan_registered_from_read_text_source_stays_current_with_crlf_bytes(tmp_path: Path) -> None:
    """A derived source persisted with CRLF must not leave the registered script_plan stale.

    The split tool freezes the basis over ``Path.read_text`` output; canonical reconstruction reads
    the same file as bytes and must reach the identical digest, otherwise the workflow reports a
    permanently stale script_plan that no rebuild can clear.
    """
    from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
    from lib.artifacts.artifact_manifest import ArtifactStatus
    from lib.artifacts.artifact_provenance import build_script_plan_request

    pm, project_path = _make_project(tmp_path, "narration")
    source_text = "第一行\n第二行\n"
    _write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        project["episodes"] = [{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "planned"}]

    pm.update_project("demo", _plan)
    source_path = project_path / "source" / "episode_1.txt"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(source_text.replace("\n", "\r\n").encode("utf-8"))
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": 1, "segments": []})
    project = pm.load_project("demo")
    _prompt_inputs, basis = build_script_plan_request(
        source_path.read_text(encoding="utf-8"),
        episode=1,
        project=project,
        expected_variant="narration",
    )
    key = ArtifactKey.episode_script_plan(1)
    artifact_path = "drafts/episode_1/script_plan_segments.json"
    register_current_artifact(project_path, key, artifact_path=artifact_path, basis=basis)

    comparison = ArtifactCurrencyResolver(project_path).compare(key, artifact_path=artifact_path)

    assert comparison.status is ArtifactStatus.CURRENT


def test_pending_authoring_entries_ask_to_author_prompts_before_visual_generation(tmp_path: Path) -> None:
    """待编写条目：剧本条目本身是当前的，下一步是补提示词而非生成分镜图。"""
    plan = [_plan_segment("E1S01", "原文甲。"), _plan_segment("E1S02", "原文乙。")]
    pm, _project_path, _revision = _confirmed_narration_project_with_script(
        tmp_path,
        plan,
        [
            _valid_narration_segment(),
            _valid_narration_segment(segment_id="E1S02", image_prompt=None, video_prompt=None, pending_authoring=True),
        ],
    )

    status = WorkflowStateService(pm).get_status("demo")

    assert status.artifacts["script"]["state"] == "current"
    assert status.next_action.type == "author_prompts"
    assert status.next_action.requested_ids == ["E1S02"]
    assert status.next_action.args["episode_id"] == 1


@pytest.mark.parametrize("legacy_invalid_file", [False, True])
def test_pending_reference_units_ask_to_author_prompts(tmp_path: Path, legacy_invalid_file: bool) -> None:
    """参考生视频确认后单元全部待编写：下一步补写单元，盘上历史 .invalid.json 不拦截也不被清理。"""
    from lib.episode.episode_paths import REFERENCE_VIDEO_PROMPT_AUTHORING_QUARANTINE_FILENAME

    pm, project_path = _make_project(tmp_path, "drama", generation_mode="reference_video")
    _write_source(pm, project_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            episodes=[{"episode": 1, "script_file": "scripts/episode_1.json", "ledger_status": "planned"}]
        ),
    )
    draft_dir = project_path / "drafts" / "episode_1"
    draft_dir.mkdir(parents=True)
    _write_episode_source(project_path, 1)
    plan_path = draft_dir / "script_plan_reference_units.json"
    atomic_write_json(plan_path, {"units": [{"unit_id": "E1U01", "text": "镜头", "duration_seconds": 8}]})
    revision = script_review.content_fingerprint(plan_path)
    assert revision is not None
    pm.update_project(
        "demo", lambda project: script_review.apply_confirmation(project, 1, revision, "2026-08-11T00:00:00Z")
    )
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "drama",
            "generation_mode": "reference_video",
            "video_units": [_valid_video_unit(pending_authoring=True)],
        },
    )

    legacy_path = draft_dir / REFERENCE_VIDEO_PROMPT_AUTHORING_QUARANTINE_FILENAME
    if legacy_invalid_file:
        legacy_path.write_text('{"legacy": true}', encoding="utf-8")
    status = WorkflowStateService(pm).get_status("demo")
    assert status.operations["author_prompts"].state == "admitted"
    assert status.next_action.type == "author_prompts"
    assert status.next_action.requested_ids == ["E1U01"]
    if legacy_invalid_file:
        assert legacy_path.read_text(encoding="utf-8") == '{"legacy": true}'


def test_pending_ad_shots_ask_to_author_prompts(tmp_path: Path) -> None:
    """ad 手动新增的分镜带待编写标记：下一步同样是补提示词。"""
    pm, project_path = _make_project(tmp_path, "ad")
    _write_registered_script(
        project_path,
        {
            "episode": 1,
            "title": "广告",
            "content_mode": "ad",
            "shots": [
                _valid_ad_shot(),
                _valid_ad_shot(shot_id="E1S02", image_prompt=None, video_prompt=None, pending_authoring=True),
            ],
        },
    )

    status = WorkflowStateService(pm).get_status("demo")

    assert status.next_action.type == "author_prompts"
    assert status.next_action.requested_ids == ["E1S02"]


def test_author_prompts_lists_marked_entries_not_empty_prompts(tmp_path: Path) -> None:
    """补充提示词只读待编写标记：带标记的条目即使已有提示词也列入，无标记的空提示词条目不列入。"""
    plan = [_plan_segment("E1S01", "原文甲。"), _plan_segment("E1S02", "原文乙。")]
    pm, _project_path, _revision = _confirmed_narration_project_with_script(
        tmp_path,
        plan,
        [
            _valid_narration_segment(pending_authoring=True),
            _valid_narration_segment(segment_id="E1S02", image_prompt=None, video_prompt=None),
        ],
    )

    status = WorkflowStateService(pm).get_status("demo")

    assert status.next_action.type == "author_prompts"
    assert status.next_action.requested_ids == ["E1S01"]


def test_empty_prompts_without_pending_authoring_do_not_ask_to_author_prompts(tmp_path: Path) -> None:
    plan = [_plan_segment("E1S01", "原文甲。")]
    pm, _project_path, _revision = _confirmed_narration_project_with_script(
        tmp_path,
        plan,
        [
            _valid_narration_segment(image_prompt=None, video_prompt=None),
        ],
    )

    status = WorkflowStateService(pm).get_status("demo")

    assert status.next_action.type == "generate_storyboards"


@pytest.mark.parametrize("payload", [None, b"{", b"[]", b"\xff"])
def test_unreadable_project_data_returns_only_a_project_blocker(tmp_path: Path, payload: bytes | None) -> None:
    pm, project_path = _make_project(tmp_path, "narration")
    project_file = project_path / "project.json"
    if payload is None:
        project_file.unlink()
    else:
        project_file.write_bytes(payload)

    status = WorkflowStateService(pm).get_status("demo", 1)

    assert [(blocker.code, blocker.path) for blocker in status.blockers] == [
        ("project_data_unavailable", "project.json")
    ]
    assert status.content is None
    assert status.operations == {}
    assert status.next_action.type == "none"


@pytest.mark.parametrize("completed", [600, 686])
def test_large_ledger_plans_only_returned_target_and_visible_unfinished_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, completed: int
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from lib.artifacts.artifact_planner import TargetStatePlanner
    from server.http.auth import CurrentUserInfo, get_current_user
    from server.http.error_handlers import register_error_handlers
    from server.routers.projects import projects
    from tests.fakes import use_project_manager

    pm, path = _make_project(tmp_path, "narration")
    _one_complete_episode(pm, path)
    timeline_id = _create_edit_timeline(pm)
    timeline_path = path / f"edit_timelines/episode_1/{timeline_id}.json"
    timeline = json.loads(timeline_path.read_text())
    script = json.loads((path / "scripts/episode_1.json").read_text())
    manifest_path = path / ".arcreel_artifacts.json"
    manifest = json.loads(manifest_path.read_text())
    entries = manifest["entries"]
    first_script = entries[ArtifactKey.episode_script(1).encode()]
    first_video = entries[ArtifactKey.episode_video(1, "E1S01").encode()]
    ledger = pm.load_project("demo")["episodes"]
    for number in range(2, 687):
        binding = f"scripts/episode_{number}.json"
        ledger.append({"episode": number, "script_file": binding, "ledger_status": "planned"})
        if number > completed:
            continue
        unit = f"E{number}S01"
        video = resource_relative_path("videos", unit)
        _write_artifact(path, video)
        script["episode"] = number
        script["segments"] = [_valid_narration_segment(segment_id=unit, generated_assets={"video_clip": video})]
        atomic_write_json(path / binding, script)
        entries[ArtifactKey.episode_script(number).encode()] = dict(first_script, artifact_path=binding)
        entries[ArtifactKey.episode_video(number, unit).encode()] = dict(first_video, artifact_path=video)
        directory = path / f"edit_timelines/episode_{number}"
        directory.mkdir()
        atomic_write_json(directory / timeline_path.name, dict(timeline, episode=number))
    atomic_write_json(manifest_path, manifest)
    pm.update_project("demo", lambda project: project.update(episodes=ledger))

    script_reads = []
    snapshot = ProjectArtifactManifestAdapter.inspect_artifact_snapshot

    def observed_snapshot(adapter, path):
        script_reads.append(path)
        return snapshot(adapter, path)

    monkeypatch.setattr(ProjectArtifactManifestAdapter, "inspect_artifact_snapshot", observed_snapshot)
    scopes = []
    init = TargetStatePlanner.__init__

    def observe(self, *args, **kwargs):
        scopes.append(kwargs.get("episode_scope"))
        init(self, *args, **kwargs)

    monkeypatch.setattr(TargetStatePlanner, "__init__", observe)
    service = WorkflowStateService(pm)
    status = service.get_status("demo")
    selected = 1 if completed == 686 else 601
    assert status.target is not None
    assert status.target.episode == selected
    assert status.content is not None
    assert status.content.project_complete == (completed == 686)
    assert scopes == [selected]
    assert script_reads.count("scripts/episode_1.json") == 1
    scopes.clear()

    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="tester")
    use_project_manager(monkeypatch, pm)
    app.include_router(projects.router)
    endpoint = "/projects/demo/workflow-status/episodes"
    with TestClient(app) as client:
        page = client.get(endpoint).json()
        assert [row["episode"] for row in page["episodes"]] == list(range(1, 33))
        assert all(row["episode_complete"] and row["next_action"] is None for row in page["episodes"])
        second = client.get(endpoint, params={"cursor": page["next_cursor"]}).json()
        assert [row["episode"] for row in second["episodes"]] == list(range(33, 65))
        assert scopes == []
        explicit = client.get(endpoint, params={"episodes": [686, 32]}).json()
        assert [row["episode"] for row in explicit["episodes"]] == [32, 686]
        assert explicit["next_cursor"] is None
        assert scopes == ([] if completed == 686 else [686])
        pm.update_project("demo", lambda project: project["episodes"].reverse())
        assert client.get(endpoint, params={"cursor": page["next_cursor"]}).status_code == 400


@pytest.mark.parametrize(
    "case",
    [
        "normal",
        "complete",
        "unfinished_tail",
        "stale",
        "needs_replan",
        "script",
        "timeline",
        "history",
        "manifest",
        "no_binding",
        "empty",
        "ad",
        "unsafe_video",
        "unreadable_video",
        "mixed_skeleton",
    ],
)
def test_window_completion_and_auto_target_agree_with_explicit_full_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    ad = case in {"needs_replan", "ad", "mixed_skeleton"}
    pm, path = _make_project(
        tmp_path, "ad" if ad else "narration", generation_mode="reference_video" if ad else "storyboard"
    )
    service = WorkflowStateService(pm)
    if case == "empty":
        assert service.get_episode_next_steps("demo").episodes == []
        status = service.get_status("demo")
        assert status.target is None
        assert status.next_action.type == "collect_project_input"
        return
    if ad:
        unit = "E1U01"
        video = _commit_media_version(path, "reference_videos", unit)
        units = [_valid_video_unit(unit_id=unit, generated_assets={"video_clip": video})]
        if case == "needs_replan":
            units.append(
                _valid_video_unit(unit_id="E1U02", needs_replan=True, generated_assets={"video_clip": "../outside"})
            )
        _write_registered_script(path, {"episode": 1, "title": "广告", "content_mode": "ad", "video_units": units})
        _register_produced_artifacts(path)
    else:
        _one_complete_episode(pm, path)
    if case != "normal":
        _create_edit_timeline(pm)

    if case == "unfinished_tail":
        pm.update_project(
            "demo",
            lambda project: project["episodes"].append(
                {"episode": 2, "script_file": "scripts/episode_2.json", "ledger_status": "planned"}
            ),
        )
    elif case == "stale":
        pm.update_project("demo", lambda project: project["episodes"][0].update(ledger_status="stale"))
    elif case == "no_binding":
        pm.update_project("demo", lambda project: project["episodes"][0].pop("script_file"))
    elif case == "script":
        _edit_claimed_script(path, "{")
    elif case == "timeline":
        (path / "edit_timelines/episode_1/tl-deadbeef.json").write_text("{")
    elif case == "manifest":
        (path / ".arcreel_artifacts.json").write_text("{")
    elif case == "history":
        (path / "versions/history.sqlite3").write_bytes(b"broken history database")
    elif case == "mixed_skeleton":
        script = pm.load_script_readonly("demo", "episode_1.json")
        script["shots"] = [{"shot_id": ""}]
        _edit_claimed_script(path, script)
    elif case == "unreadable_video":
        video_path = path / resource_relative_path("videos", "E1S01")
        video_path.write_bytes(b"changed media")
        from lib.artifacts.artifact_manifest import ArtifactBlocker, ArtifactObservation

        inspect = ProjectArtifactManifestAdapter.inspect_artifact_content

        def unreadable(adapter, artifact_path, **kwargs):
            if artifact_path == video_path.relative_to(path).as_posix():
                blocker = ArtifactBlocker("artifact_unreadable", artifact_path, "injected media read error")
                return ArtifactObservation(artifact_path, present=False, blocker=blocker)
            return inspect(adapter, artifact_path, **kwargs)

        monkeypatch.setattr(ProjectArtifactManifestAdapter, "inspect_artifact_content", unreadable)
    elif case == "unsafe_video":
        script = pm.load_script_readonly("demo", "episode_1.json")
        script["segments"][0]["generated_assets"]["video_clip"] = "../outside"
        _edit_claimed_script(path, script)

    auto = service.get_status("demo")
    window = service.get_episode_next_steps("demo").episodes
    if case == "manifest":
        assert not window
        assert auto.blockers
        assert auto == service.get_status("demo", 1)
        return
    for row in window:
        explicit = service.get_status("demo", row.episode)
        assert explicit.content is not None
        assert (row.episode_complete, row.plan_stale) == (
            explicit.content.episode_complete,
            explicit.content.episode_plan_stale,
        )
        assert row.next_action == (None if row.episode_complete else explicit.next_action)
    expected = service.get_status("demo", 2 if case == "unfinished_tail" else 1)
    assert expected.content is not None
    if case in {"complete", "needs_replan", "ad", "stale"}:
        assert expected.content.episode_complete
    if case in {"history", "unsafe_video", "unreadable_video"}:
        assert expected.artifacts["videos"].get("state") == "blocked"
    if case == "mixed_skeleton":
        assert expected.artifacts["script"]["state"] == "blocked"
    if case == "timeline":
        assert any(issue.code == "invalid_edit_timelines" for issue in expected.issues)
    if case in {"complete", "stale"}:
        expected.content.project_complete = case == "complete"
        expected.next_action = expected.next_action.model_copy(
            update={
                "reason": "every episode has an edit timeline"
                if case == "complete"
                else "every episode awaits replanning"
            }
        )
        expected.next_alternatives = []
    assert auto == expected
