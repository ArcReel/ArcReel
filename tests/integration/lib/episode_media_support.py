"""项目摘要、产物和工作流测试共用的分集与媒体夹具。"""

import asyncio
from pathlib import Path

from lib.artifacts.artifact_activation import (
    activate_artifact_target_state,
    register_current_artifact,
    register_current_artifact_if_provable,
)
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.edit_timeline import EditTimelineService, RevisionAuthor
from lib.episode.episode_ledger import SOURCE_FINGERPRINTS_KEY, compute_source_fingerprints
from lib.episode.episode_sources import discover_sources
from lib.infra.json_io import atomic_write_json
from lib.project.project_manager import ProjectManager
from lib.project.resource_paths import resource_relative_path
from lib.project.source_revision import SourceScope, compute_source_revision
from tests.factories import register_project_sources


def make_project(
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


def write_source(pm: ProjectManager, project_path: Path, text: str = "原文") -> str:
    register_project_sources(pm, "demo", whole_source={"novel.txt": text})
    scope = SourceScope(kind="all")
    revision = compute_source_revision(project_path, pm.load_project("demo"), scope).revision
    assert revision is not None
    return revision


def write_artifact(project_path: Path, relative_path: str) -> None:
    path = project_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"artifact")


def register_produced_artifacts(project_path: Path) -> None:
    """把已落盘的产物按规范目标态补录进产物清单。

    产物清单是读取已生成产物的唯一口径，落盘本身不代表已登记；这里走的是生产的补录路径。
    """
    activate_artifact_target_state(project_path, bump_schema=False)


def write_registered_script(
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


def write_episode_source(project_path: Path, episode: int = 1, text: str = "原文") -> None:
    """写分集原文——script_plan 的取证以它为输入，缺了 script_plan 就无法登记。"""
    path = project_path / "source" / f"episode_{episode}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def commit_media_version(project_path: Path, resource_type: str, resource_id: str) -> str:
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


def complete_episode_media(project_path: Path, resource_id: str = "E1S01") -> dict[str, str]:
    """落齐一个分镜的分镜图与视频（含版本记录），返回可写进 generated_assets 的指针。"""
    storyboard = resource_relative_path("storyboards", resource_id)
    write_artifact(project_path, storyboard)
    return {
        "storyboard_image": storyboard,
        "video_clip": commit_media_version(project_path, "videos", resource_id),
    }


def valid_narration_segment(**overrides: object) -> dict:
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


def valid_ad_shot(**overrides: object) -> dict:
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


def valid_video_unit(**overrides: object) -> dict:
    unit = {
        "unit_id": "E1U01",
        "duration_seconds": 8,
        "text": "镜头",
        "generated_assets": {},
    }
    unit.update(overrides)
    return unit


def create_edit_timeline(pm: ProjectManager, episode: int = 1) -> str:
    """按脚本机械新建一条剪辑时间线，让该集走完「剪辑」一步。"""

    readout = asyncio.run(
        EditTimelineService(pm).create_from_script(
            "demo", episode=episode, name="完整版", author=RevisionAuthor(kind="creator", user_id="u1")
        )
    )
    return readout.timeline.id


def episodes_with_media(pm: ProjectManager, project_path: Path, count: int) -> None:
    """``count`` 集，每集一个分镜，分镜图与视频齐备（视频带版本记录）并补录进清单。"""

    source_text = "完整原文"
    write_source(pm, project_path, source_text)

    def _plan(project: dict) -> None:
        project["episodes"] = [
            {"episode": episode, "script_file": f"scripts/episode_{episode}.json", "ledger_status": "planned"}
            for episode in range(1, count + 1)
        ]
        project[SOURCE_FINGERPRINTS_KEY] = compute_source_fingerprints(discover_sources(project_path, project))

    pm.update_project("demo", _plan)
    for episode in range(1, count + 1):
        draft_dir = project_path / "drafts" / f"episode_{episode}"
        draft_dir.mkdir(parents=True, exist_ok=True)
        write_episode_source(project_path, episode)
        atomic_write_json(draft_dir / "script_plan_segments.json", {"episode": episode, "segments": []})
        resource_id = f"E{episode}S01"
        write_registered_script(
            project_path,
            {
                "episode": episode,
                "title": f"第{episode}集",
                "content_mode": "narration",
                "segments": [
                    valid_narration_segment(
                        segment_id=resource_id,
                        generated_assets=complete_episode_media(project_path, resource_id),
                    )
                ],
            },
            episode=episode,
            filename=f"episode_{episode}.json",
        )
    register_produced_artifacts(project_path)
