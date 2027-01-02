import json
import shutil
from pathlib import Path

import pytest

from lib.artifacts.artifact_activation import register_current_artifact
from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.project.project_manager import ProjectManager
from lib.script.script_structure_validator import ScriptStructureValidationError
from tests.integration.lib.artifact_claim_support import item_claims

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _narration_script(resource_id: str) -> dict:
    return {
        "episode": 1,
        "title": "Episode 1",
        "content_mode": "narration",
        "duration_seconds": 4,
        "summary": "",
        "novel": {"title": "Demo", "chapter": "Chapter 1"},
        "segments": [
            {
                "segment_id": resource_id,
                "duration_seconds": 4,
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


class TestProjectManager:
    @pytest.mark.parametrize("operation", ["clear", "replace", "install"])
    def test_sheet_setters_retire_the_previous_path_claim(self, tmp_path, operation):
        pm = ProjectManager(tmp_path)
        root = pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        pm.add_character("demo", "Hero", "Lead")
        pm.install_asset_sheet_bytes("character", "demo", "Hero", "characters/Hero.png", b"original")
        key = ArtifactKey.asset_sheet("character", "Hero")
        register_current_artifact(root, key)
        adapter = ProjectArtifactManifestAdapter(root)
        assert adapter.get_entry(key) is not None

        path = "" if operation == "clear" else "characters/replacement.png"
        if operation == "install":
            result = pm.install_asset_sheet_bytes("character", "demo", "Hero", path, b"replacement")
        else:
            result = pm.update_project_character_sheet("demo", "Hero", path)

        assert result["characters"]["Hero"]["character_sheet"] == path
        assert adapter.get_entry(key) is None

    @pytest.mark.parametrize("write_mode", ["fresh", "save", "locked"])
    def test_script_structure_guard_rejects_invalid_writes_unless_validation_is_disabled(self, tmp_path, write_mode):
        pm = ProjectManager(tmp_path)
        project_dir = pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        if write_mode != "fresh":
            pm.save_script("demo", _narration_script("E1S01"), "episode_1.json")
        script_path = project_dir / "scripts" / "episode_1.json"
        before_script = script_path.read_bytes() if script_path.exists() else None
        before_project = (project_dir / "project.json").read_bytes()
        invalid = _narration_script("E1S01")
        invalid["segments"][0]["duration_seconds"] = -1

        if write_mode == "locked":
            with pytest.raises(ScriptStructureValidationError), pm.locked_script("demo", "episode_1.json") as script:
                script["segments"][0]["duration_seconds"] = -1
        else:
            with pytest.raises(ScriptStructureValidationError):
                pm.save_script("demo", invalid, "episode_1.json")

        assert (script_path.read_bytes() if script_path.exists() else None) == before_script
        assert (project_dir / "project.json").read_bytes() == before_project

        if write_mode == "locked":
            with pm.locked_script("demo", "episode_1.json", validate=False) as script:
                script["segments"][0]["duration_seconds"] = -1
        else:
            pm.save_script("demo", invalid, "episode_1.json", validate=False)

        assert pm.load_script("demo", "episode_1.json")["segments"][0]["duration_seconds"] == -1

    def test_delete_continues_after_a_concurrent_cleanup_removed_an_empty_subdirectory(self, tmp_path, monkeypatch):
        """删除中途并发的残余目录清理先删掉了一个空目录：rmtree 报目录不存在，但项目目录还在，要接着删净。"""
        pm = ProjectManager(tmp_path / "projects")
        project_dir = pm.create_project("demo")
        real_rmtree = shutil.rmtree
        raced: list[Path] = []

        def _rmtree_raced_by_cleanup(path):
            if not raced:
                raced.append(path)
                raise FileNotFoundError(path / "videos")
            real_rmtree(path)

        monkeypatch.setattr(shutil, "rmtree", _rmtree_raced_by_cleanup)
        pm.delete_project_directory("demo")
        assert raced == [project_dir]
        assert not project_dir.exists()

    @pytest.mark.parametrize("operation", ["sync", "save"])
    def test_script_binding_forgets_unbound_resource_claims(self, tmp_path, operation):
        pm = ProjectManager(tmp_path / "projects")
        project_dir = pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        script = _narration_script("E1S02")
        if operation == "sync":
            (project_dir / "scripts" / "episode_1.json").write_text(json.dumps(script), encoding="utf-8")

        adapter = ProjectArtifactManifestAdapter(project_dir)
        old_claims = item_claims("E1S01")
        for key, entry in old_claims.items():
            adapter.put_entry(key, entry)
            assert adapter.get_entry(key) == entry

        if operation == "sync":
            pm.sync_episode_from_script("demo", "episode_1.json")
        else:
            pm.save_script("demo", script, "episode_1.json", validate=False)

        assert pm.load_project("demo")["episodes"][0]["script_file"] == "scripts/episode_1.json"
        for key in old_claims:
            assert adapter.get_entry(key) is None

    def test_save_script_rejects_mismatch_before_write(self, tmp_path):
        """save_script 在 filename/内部 episode 不一致时必须写盘前 fail-fast。

        回归（codex 评审）：旧版把校验放在 sync_episode_from_script，会造成
        脚本文件已原子写、project.json 未同步的部分提交状态。
        """
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")

        bad = {
            "episode": 1,
            "title": "第十集错误标题",
            "content_mode": "narration",
            "summary": "摘要",
            "novel": {"title": "小说", "chapter": "第一章"},
            "segments": [],
        }
        with pytest.raises(ValueError, match="不一致"):
            pm.save_script("demo", bad, "episode_10.json")

        scripts_dir = pm.get_project_path("demo") / "scripts"
        assert not (scripts_dir / "episode_10.json").exists()

    @pytest.mark.parametrize("bogus_episode", [True, 0, -1])
    def test_malformed_script_episode_does_not_reach_the_ledger(self, tmp_path, bogus_episode):
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        script = {**_narration_script("E1S01"), "episode": bogus_episode}

        root = pm.get_project_path("demo")
        before = (root / "project.json").read_bytes()
        with pytest.raises(ValueError, match="正整数"):
            pm.save_script("demo", script, "episode_1.json", validate=False)
        assert (root / "project.json").read_bytes() == before
        assert not (root / "scripts/episode_1.json").exists()

    def test_resolve_positive_episode(self):
        assert ProjectManager.resolve_episode_from_script({"episode": -1}, "episode-2.json") == 2
        with pytest.raises(ValueError, match="无法确定集号"):
            ProjectManager.resolve_episode_from_script({"episode": True}, "episode_0.json")

    @pytest.mark.parametrize(
        "filename", ["custom.json", "scripts/ep1.json", "episode_1_old.json", "scripts/drafts/episode_1.json"]
    )
    def test_filename_that_is_not_the_canonical_name_is_rejected(self, tmp_path, filename):
        """文件名不是规范名时拒绝：写盘前不落盘，外部落盘的文件也不登记为集绑定。"""
        pm = ProjectManager(tmp_path / "projects")
        project_dir = pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")
        script = _narration_script("E1S01")
        stored = project_dir / "scripts" / ProjectManager.normalize_script_filename(filename)

        with pytest.raises(ValueError, match="不是规范名"):
            ProjectManager.require_filename_episode_consistency({}, filename)
        with pytest.raises(ValueError, match="不是规范名"):
            pm.save_script("demo", script, filename, validate=False)
        assert not stored.exists()

        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_text(json.dumps(script), encoding="utf-8")
        with pytest.raises(ValueError, match="不是规范名"):
            pm.sync_episode_from_script("demo", filename)
        assert pm.load_project("demo").get("episodes", []) == []

    def test_sync_episode_rejects_filename_episode_mismatch(self, tmp_path):
        """文件名隐含集号与脚本内 episode 字段不一致时必须拒绝同步。

        回归：AI 生成 episode_10.json 但内部 episode=1 曾导致第 1 集条目被覆盖、
        第 10 集丢失，并触发 SSE 循环不停 touch metadata.updated_at。
        """
        pm = ProjectManager(tmp_path / "projects")
        pm.create_project("demo")
        pm.create_project_metadata("demo", "Demo", "Anime", "narration")

        ep1 = {
            "episode": 1,
            "title": "第一集原标题",
            "content_mode": "narration",
            "segments": [{"segment_id": "E1S01", "duration_seconds": 4}],
        }
        pm.save_script("demo", ep1, "episode_1.json", validate=False)

        corrupted = {
            "episode": 1,
            "title": "第十集错误标题",
            "content_mode": "narration",
            "segments": [{"segment_id": "E10S01", "duration_seconds": 4}],
        }
        scripts_dir = pm.get_project_path("demo") / "scripts"
        (scripts_dir / "episode_10.json").write_text(json.dumps(corrupted, ensure_ascii=False), encoding="utf-8")

        with pytest.raises(ValueError, match="不一致"):
            pm.sync_episode_from_script("demo", "episode_10.json")

        proj = pm.load_project("demo")
        ep1_entry = next(ep for ep in proj["episodes"] if ep["episode"] == 1)
        assert ep1_entry["title"] == "第一集原标题"
        assert ep1_entry["script_file"] == "scripts/episode_1.json"


def test_episode_one_skips_boolean_ledger_entry(tmp_path):
    pm = ProjectManager(tmp_path)
    root = pm.create_project("demo")
    project = pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    invalid = {"episode": True, "title": "invalid"}
    project["episodes"] = [invalid, {"episode": 1, "title": "before"}]
    (root / "project.json").write_text(json.dumps(project), encoding="utf-8")

    (root / "scripts" / "episode_1.json").write_text(json.dumps(_narration_script("E1S01")), encoding="utf-8")
    pm.sync_episode_from_script("demo", "episode_1.json")

    first, second = pm.load_project("demo")["episodes"]
    assert first == invalid
    assert second["title"] == "Episode 1"
    assert second["script_file"] == "scripts/episode_1.json"


def test_partial_file_copy_is_removed_on_failure(tmp_path, monkeypatch):
    pm = ProjectManager(tmp_path)
    root = pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    destination = root / "characters" / "avatar.png"
    destination.write_bytes(b"original")

    def partial_copy(source, target):
        target.write_bytes(b"partial")
        raise OSError("full")

    monkeypatch.setattr(shutil, "copyfile", partial_copy)
    with pytest.raises(OSError, match="full"):
        pm.update_project_with_file_copies("demo", lambda project: None, [(tmp_path / "source", destination)])
    assert destination.read_bytes() == b"original"
    assert not list(destination.parent.glob("*.tmp"))
