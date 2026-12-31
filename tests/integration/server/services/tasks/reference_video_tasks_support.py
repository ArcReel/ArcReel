"""server.services.tasks.reference_video_tasks 测试共享的替身与 helper。"""

import asyncio
import json
import threading
from pathlib import Path

import pytest

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x04\x00\x00\x00\x04"
    b"\x08\x02\x00\x00\x00&\x93\t)\x00\x00\x00\x13IDATx\x9cc<\x91b\xc4\x00"
    b"\x03Lp\x16^\x0e\x00E\xf6\x01f\xac\xf5\x15\xfa\x00\x00\x00\x00IEND\xaeB`\x82"
)


def seed_real_ref_project(tmp_path: Path, *, register_script: bool = True):
    from lib.project.project_manager import ProjectManager

    pm = ProjectManager(tmp_path)
    proj_dir = pm.projects_dir / "demo"
    project = {
        "title": "T",
        "content_mode": "narration",
        "generation_mode": "reference_video",
        "style": "s",
        "narration_delivery": "use_tts",
        "audio_backend": "dashscope/actual-tts",
        "narration_voice": "Cherry",
        "narration_speed": 1.1,
        "characters": {"张三": {"description": "x", "character_sheet": "characters/张三.png"}},
        "scenes": {"酒馆": {"description": "x", "scene_sheet": "scenes/酒馆.png"}},
        "props": {},
        "episodes": [{"episode": 1, "title": "E1", "script_file": "scripts/episode_1.json"}],
    }
    script = {
        "episode": 1,
        "title": "E1",
        "content_mode": "narration",
        "generation_mode": "reference_video",
        "summary": "x",
        "novel": {"title": "t", "chapter": "c"},
        "duration_seconds": 8,
        "video_units": [
            {
                "unit_id": "E1U1",
                "text": "@张三 推门，走进 @酒馆",
                "duration_seconds": 3,
                "note": None,
                "generated_assets": {
                    "storyboard_image": None,
                    "storyboard_last_image": None,
                    "grid_id": None,
                    "grid_cell_index": None,
                    "video_clip": None,
                    "video_uri": None,
                    "status": "pending",
                },
            },
        ],
    }
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    (proj_dir / "scripts").mkdir(exist_ok=True)
    (proj_dir / "scripts" / "episode_1.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    (proj_dir / "characters").mkdir(exist_ok=True)
    (proj_dir / "characters" / "张三.png").write_bytes(_TINY_PNG)
    (proj_dir / "scenes").mkdir(exist_ok=True)
    (proj_dir / "scenes" / "酒馆.png").write_bytes(_TINY_PNG)
    _activate_project_manifest(proj_dir, register_script=register_script)
    return pm, proj_dir


def register_asset_sheet(proj_dir: Path, asset_type: str, name: str, relative_path: str) -> None:
    """把新增资产补成生产形态：sheet 文件在盘上，且在产物清单里登记。

    调用前 project.json 必须已经写盘并带上该资产的 sheet 指针——清单登记的依据来自
    project.json 的当前指针，只改内存里的 project 副本不构成一个可登记的资产。
    """

    from lib.artifacts.artifact_activation import register_current_artifact
    from lib.artifacts.artifact_manifest import ArtifactKey

    path = proj_dir / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(_TINY_PNG)
    register_current_artifact(proj_dir, ArtifactKey.asset_sheet(asset_type, name))


def _activate_project_manifest(proj_dir: Path, *, register_script: bool = True) -> None:
    """Activate the fixture at current schema version and optionally register the episode script."""

    from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
    from tests.factories import activate_project_manifest
    from tests.integration.server.services.tasks.generation_tasks_support import register_episode_script_artifact

    activate_project_manifest(proj_dir)
    if register_script:
        register_episode_script_artifact(proj_dir)
    else:
        ProjectArtifactManifestAdapter(proj_dir).delete_entry(ArtifactKey.episode_script(1))


async def cancel_during_staging(monkeypatch: pytest.MonkeyPatch, operation, *, twice: bool = False) -> None:
    from server.services.tasks import reference_video_tasks as rvt

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    stage = rvt.stage_provider_media

    def delayed_stage(*args, **kwargs):
        try:
            staged = stage(*args, **kwargs)
            started.set()
            release.wait(timeout=5)
            return staged
        finally:
            finished.set()

    with monkeypatch.context() as patch:
        patch.setattr(rvt, "stage_provider_media", delayed_stage)
        task = asyncio.create_task(operation)
        try:
            assert await asyncio.to_thread(started.wait, 5)
            assert not finished.is_set()
            assert task.cancel()
            if twice:
                await asyncio.sleep(0)
                assert task.cancel()
        finally:
            release.set()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5)
        assert finished.is_set()
