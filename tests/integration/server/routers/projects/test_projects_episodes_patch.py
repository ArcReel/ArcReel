"""Tests for projects_episodes_patch."""

import json

import pytest

from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestEntry, ProjectArtifactManifestAdapter
from lib.episode.episode_management import create_episode
from lib.i18n.zh import errors as zh_errors
from lib.project.project_manager import ProjectManager
from lib.script.blank_script import start_blank_script
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _narration_script(resource_id: str, *, episode: int = 1, title: str = "Episode 1") -> dict:
    return {
        "episode": episode,
        "title": title,
        "content_mode": "narration",
        "duration_seconds": 4,
        "summary": "",
        "novel": {"title": "Demo", "chapter": "Chapter 1"},
        "segments": [
            {
                "segment_id": resource_id,
                "duration_seconds": 4,
                "segment_break": False,
                "novel_text": "text",
                "characters_in_segment": [],
                "scenes": [],
                "props": [],
                "image_prompt": "image",
                "video_prompt": "video",
                "generated_assets": {},
            }
        ],
    }


def _drama_script(episode: int = 1, title: str = "第一集") -> dict:
    return {
        "episode": episode,
        "title": title,
        "content_mode": "drama",
        "scenes": [{"scene_id": "001", "duration_seconds": 8, "characters_in_scene": []}],
    }


class TestProjectsRouter:
    def test_patch_project_episode_rebinding_forgets_unbound_resource_claims(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = create_real_project(
            pm,
            "demo",
            title="Demo",
            content_mode="narration",
            episodes=[{"episode": 1, "title": "Episode 1", "script_file": "scripts/old.json"}],
        )
        scripts_dir = project_dir / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "old.json").write_text(json.dumps(_narration_script("E1S01")), encoding="utf-8")
        (scripts_dir / "new.json").write_text(json.dumps(_narration_script("E1S02")), encoding="utf-8")

        adapter = ProjectArtifactManifestAdapter(project_dir)
        old_keys = ArtifactKey.episode_resource_artifacts(1, "E1S01")
        for index, key in enumerate(old_keys):
            adapter.put_entry(
                key,
                ArtifactManifestEntry(
                    artifact_path=f"formal/old-{index}.bin",
                    basis_digest=f"sha256-v1:{index:064x}",
                ),
            )
        unrelated = ArtifactKey.asset_sheet("character", "Unrelated")
        unrelated_entry = ArtifactManifestEntry(
            artifact_path="characters/Unrelated.png",
            basis_digest=f"sha256-v1:{99:064x}",
        )
        adapter.put_entry(unrelated, unrelated_entry)

        with build_projects_client(monkeypatch, pm) as client:
            response = client.patch(
                "/api/v1/projects/demo",
                json={"episodes": [{"episode": 1, "script_file": "scripts/new.json"}]},
            )

        assert response.status_code == 200, response.text
        assert pm.load_project("demo")["episodes"][0]["script_file"] == "scripts/new.json"
        assert all(adapter.get_entry(key) is None for key in old_keys)
        assert adapter.get_entry(unrelated) == unrelated_entry

    def test_patch_project_episodes_whitelist_strips_computed_fields_and_skips_unknown(self, tmp_path, monkeypatch):
        """PATCH /projects/{name} with episodes[] 仅写白名单字段，剥离统计字段与 generation_mode/title，并忽略未知集号。"""
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            episodes=[
                {"episode": 1, "title": "原标题", "script_file": "scripts/ep1.json"},
                {"episode": 2, "title": "第二集", "script_file": "scripts/ep2.json"},
            ],
        )

        with build_projects_client(monkeypatch, pm) as client:
            resp = client.patch(
                "/api/v1/projects/ready",
                json={
                    "episodes": [
                        {
                            "episode": 1,
                            "script_file": "scripts/ep1_v2.json",
                            "generation_mode": "reference_video",
                            "title": "新标题",
                            "item_count": 999,
                            "scenes_count": 999,
                            "status": "completed",
                            "storyboards": {"total": 5, "available": 3, "stale": 0},
                            "videos": {"total": 5, "available": 5, "stale": 1},
                            "script_status": "segmented",
                            "duration_seconds": 120,
                        },
                        {"episode": 999, "script_file": "scripts/ep999.json"},
                    ]
                },
            )
            assert resp.status_code == 200

        episodes = pm.load_project("ready")["episodes"]
        assert len(episodes) == 2
        ep1, ep2 = episodes[0], episodes[1]
        assert ep1["script_file"] == "scripts/ep1_v2.json"
        assert ep1["title"] == "原标题"
        assert ep2["script_file"] == "scripts/ep2.json"
        for stripped in (
            "generation_mode",
            "item_count",
            "scenes_count",
            "status",
            "storyboards",
            "videos",
            "script_status",
            "duration_seconds",
        ):
            assert stripped not in ep1

    def test_update_episode_title_renames_clears_and_reports_404(self, tmp_path, monkeypatch):
        """PATCH /episodes/{episode}：裁剪空白、清空标题同步剧本与账本；缺失集/项目返回 404 且不写盘。"""
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            episodes=[{"episode": 1, "title": "原标题", "script_file": "scripts/episode_1.json"}],
            scripts={"episode_1.json": _drama_script(1, "原标题")},
        )

        with build_projects_client(monkeypatch, pm) as client:
            resp = client.patch("/api/v1/projects/ready/episodes/1", json={"title": "  新集名  "})
            assert resp.status_code == 200
            assert resp.json()["episode"]["title"] == "新集名"
            assert pm.load_script("ready", "episode_1.json")["title"] == "新集名"
            assert pm.load_project("ready")["episodes"][0]["title"] == "新集名"

            for blank in ("", "   "):
                cleared = client.patch("/api/v1/projects/ready/episodes/1", json={"title": blank})
                assert cleared.status_code == 200
                assert cleared.json()["episode"]["title"] == ""
                assert pm.load_script("ready", "episode_1.json")["title"] == ""
                assert pm.load_project("ready")["episodes"][0]["title"] == ""

            before_project = pm.load_project("ready")
            before_script = pm.load_script("ready", "episode_1.json")
            assert client.patch("/api/v1/projects/ready/episodes/99", json={"title": "x"}).status_code == 404
            missing_project = client.patch("/api/v1/projects/nope/episodes/1", json={"title": "x"})
            assert missing_project.status_code == 404
            assert missing_project.json()["detail"] == zh_errors.MESSAGES["project_not_found"].format(name="nope")
            assert pm.load_project("ready") == before_project
            assert pm.load_script("ready", "episode_1.json") == before_script

    def test_update_episode_title_without_script_is_kept_on_the_ledger_entry(self, tmp_path, monkeypatch):
        """还没有剧本的集改标题记在账本条目上，之后从空白开始建出的剧本以它为标题。"""
        pm = ProjectManager(tmp_path / "projects")
        create_real_project(pm, "demo", title="Demo", content_mode="narration")
        episode = create_episode(pm, "demo")

        with build_projects_client(monkeypatch, pm) as client:
            resp = client.patch(f"/api/v1/projects/demo/episodes/{episode}", json={"title": "番外：雪夜"})

        assert resp.status_code == 200, resp.text
        assert pm.load_project("demo")["episodes"][0]["title"] == "番外：雪夜"
        filename = start_blank_script(pm, "demo", episode)
        assert pm.load_script("demo", filename)["title"] == "番外：雪夜"
