"""资产级联重命名端到端测试：真实 ProjectManager 走 扫描 → 校验 → 落盘 全路径。

覆盖四类资产、各 content_mode 骨架的引用改写（引用数组 / speaker / mention）、script_plan 草稿、
关联文件与版本历史迁移、NFC/NFD 冲突拒绝与 dry-run 预览一致性，以及复用同一套扫描的删除前引用预览。speaker 与 mention 不在
DataValidator 引用扫描范围内，须直接断言改写结果，不能只看校验无新增 error。
"""

import json
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_manifest import (
    ArtifactKey,
    ArtifactManifestEntry,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.version_manager import VersionManager
from lib.episode.episode_paths import (
    DRAMA_SCRIPT_PLAN_QUARANTINE_FILENAME,
    NARRATION_SCRIPT_PLAN_QUARANTINE_FILENAME,
    REFERENCE_VIDEO_PROMPT_AUTHORING_QUARANTINE_FILENAME,
    REFERENCE_VIDEO_SCRIPT_PLAN_QUARANTINE_FILENAME,
)
from lib.infra.json_io import atomic_write_json
from lib.project.asset_rename import (
    AssetRenameConflictError,
    AssetRenameFileCollisionError,
    AssetRenameHistoryCollisionError,
)
from lib.project.project_manager import ProjectManager
from lib.script.formal_script import content_fingerprint
from lib.script.script_plan_files import apply_confirmation, script_plan_path
from lib.script.script_review import (
    formal_script_plan_confirmed,
    review_status,
)
from tests.asset_rename_scripts import ad_script, drama_script, make_reference_script, narration_script
from tests.fakes import fail_project_json_write


@pytest.fixture
def pm_with_assets(tmp_path: Path) -> ProjectManager:
    manager = ProjectManager(str(tmp_path))
    manager.create_project("demo")
    manager.create_project_metadata("demo", "Demo", "Anime", "narration")
    manager.upsert_assets("demo", "characters", {"角色A": {"description": "主角"}})
    manager.upsert_assets("demo", "scenes", {"场景A": {"description": "村口"}})
    manager.upsert_assets("demo", "props", {"道具A": {"description": "长剑"}})
    return manager


def _project_dir(pm_with_assets: ProjectManager) -> Path:
    return pm_with_assets.get_project_path("demo")


def _load_script(pm_with_assets: ProjectManager) -> dict[str, Any]:
    return pm_with_assets.load_script("demo", "episode_1.json")


def _write_confirmed_plan(manager: ProjectManager, plan: dict[str, Any]) -> Path:
    """写下第 1 集的正式脚本规划并确认它。"""
    manager.save_script("demo", narration_script(), "episode_1.json")
    path = script_plan_path(_project_dir(manager), manager.load_project("demo"), 1)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, plan)
    fingerprint = content_fingerprint(path)
    assert fingerprint is not None

    def confirm(project: dict[str, Any]) -> None:
        apply_confirmation(project, 1, fingerprint, "2026-10-01T00:00:00+00:00")

    manager.update_project("demo", confirm)
    return path


def _plan_review(manager: ProjectManager) -> tuple[str, bool]:
    """第 1 集的内容确认状态，以及正式脚本规划是否因已确认而只读。"""
    project = manager.load_project("demo")
    project_dir = _project_dir(manager)
    return review_status(project_dir, project, 1), formal_script_plan_confirmed(project_dir, project, 1)


class TestRenameAssetCascade:
    def test_character_rename_cascades_across_modes(self, pm_with_assets: ProjectManager) -> None:
        pm_with_assets.save_script("demo", narration_script(), "episode_1.json")
        pm_with_assets.save_script("demo", make_reference_script(2), "episode_2.json")

        project_dir = _project_dir(pm_with_assets)
        sheet = project_dir / "characters" / "角色A.png"
        sheet.write_bytes(b"png")
        ref_dir = project_dir / "characters" / "refs"
        ref_dir.mkdir(parents=True)
        (ref_dir / "角色A.png").write_bytes(b"ref")

        def _set_paths(project: dict) -> None:
            entry = project["characters"]["角色A"]
            entry["character_sheet"] = "characters/角色A.png"
            entry["reference_image"] = "characters/refs/角色A.png"

        pm_with_assets.update_project("demo", _set_paths)

        report = pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲")

        assert report.episodes == 2
        assert report.references == 2
        assert report.files == 2

        project = pm_with_assets.load_project("demo")
        assert "角色A" not in project["characters"]
        entry = project["characters"]["主角甲"]
        assert entry["character_sheet"] == "characters/主角甲.png"
        assert entry["reference_image"] == "characters/refs/主角甲.png"
        assert (project_dir / "characters" / "主角甲.png").exists()
        assert not sheet.exists()
        assert (ref_dir / "主角甲.png").exists()

        assert _load_script(pm_with_assets)["segments"][0]["characters_in_segment"] == ["主角甲"]
        unit = pm_with_assets.load_script("demo", "episode_2.json")["video_units"][0]
        assert unit["text"] == "@[主角甲] 走进 @[场景A]"

    def test_confirmed_episode_stays_confirmed_and_its_merge_target_follows(
        self, pm_with_assets: ProjectManager
    ) -> None:
        """改名只换名字：已确认的集不退回待确认，规划里并入该资产的新增项随之改指新名。"""
        path = _write_confirmed_plan(
            pm_with_assets,
            {
                "segments": [{"segment_id": "E1S01", "characters_in_segment": ["角色A"], "scenes": [], "props": []}],
                "new_assets": [
                    {"type": "character", "name": "小A", "decision": "merge", "reason": "同一人", "target": "角色A"}
                ],
            },
        )
        assert _plan_review(pm_with_assets) == ("confirmed", True)

        report = pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲")

        assert _plan_review(pm_with_assets) == ("confirmed", True)
        plan = json.loads(path.read_text(encoding="utf-8"))
        assert plan["segments"][0]["characters_in_segment"] == ["主角甲"]
        assert plan["new_assets"][0]["target"] == "主角甲"
        assert report.references == 3

    def test_product_sequenced_files_and_paths(self, tmp_path: Path) -> None:
        pm_with_assets = ProjectManager(str(tmp_path))
        pm_with_assets.create_project("demo", content_mode="ad")
        pm_with_assets.create_project_metadata("demo", "Demo", "Anime", "ad")
        pm_with_assets.upsert_assets("demo", "products", {"商品A": {"description": "饮料"}})
        pm_with_assets.upsert_assets("demo", "characters", {"角色A": {"description": "代言人"}})
        pm_with_assets.save_script("demo", ad_script(), "episode_1.json")

        project_dir = pm_with_assets.get_project_path("demo")
        refs = project_dir / "products" / "refs"
        refs.mkdir(parents=True)
        (refs / "商品A_1.png").write_bytes(b"a")
        (refs / "商品A_2.png").write_bytes(b"b")

        def _set_paths(project: dict) -> None:
            project["products"]["商品A"]["reference_images"] = [
                "products/refs/商品A_1.png",
                "products/refs/商品A_2.png",
            ]

        pm_with_assets.update_project("demo", _set_paths)

        report = pm_with_assets.rename_asset("demo", "products", "商品A", "爆款")

        assert report.files == 2
        assert sorted(f.name for f in refs.iterdir() if f.is_file() and not f.name.startswith(".")) == [
            "爆款_1.png",
            "爆款_2.png",
        ]
        project = pm_with_assets.load_project("demo")
        assert project["products"]["爆款"]["reference_images"] == [
            "products/refs/爆款_1.png",
            "products/refs/爆款_2.png",
        ]
        assert pm_with_assets.load_script("demo", "episode_1.json")["shots"][0]["products_in_shot"] == ["爆款"]

    def test_version_history_migrated(self, pm_with_assets: ProjectManager) -> None:
        project_dir = _project_dir(pm_with_assets)
        sheet = project_dir / "characters" / "角色A.png"
        sheet.write_bytes(b"v1")
        vm = VersionManager(project_dir)
        vm.add_version("characters", "角色A", "第一版", source_file=sheet)

        report = pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲")

        assert report.files == 2
        info = vm.get_versions("characters", "主角甲")
        assert info["current_version"] == 1
        version_file = project_dir / info["versions"][0]["file"]
        assert version_file.exists()
        assert version_file.name.startswith("主角甲_v1_")
        assert vm.get_versions("characters", "角色A") == {"current_version": 0, "versions": []}

    def test_active_manifest_claim_migrates_with_sheet_identity(self, pm_with_assets: ProjectManager) -> None:
        project_dir = _project_dir(pm_with_assets)
        sheet = project_dir / "characters" / "角色A.png"
        sheet.write_bytes(b"current-sheet")
        pm_with_assets.update_project(
            "demo",
            lambda project: project["characters"]["角色A"].update({"character_sheet": "characters/角色A.png"}),
        )
        adapter = ProjectArtifactManifestAdapter(project_dir)
        old_key = ArtifactKey.asset_sheet("character", "角色A")
        old_entry = ArtifactManifestEntry(
            artifact_path="characters/角色A.png",
            basis_digest="sha256-v1:" + "a" * 64,
        )
        adapter.put_entry(old_key, old_entry)

        pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲")

        assert adapter.get_entry(old_key) is None
        assert adapter.get_entry(ArtifactKey.asset_sheet("character", "主角甲")) == ArtifactManifestEntry(
            artifact_path="characters/主角甲.png",
            basis_digest=old_entry.basis_digest,
        )

    def test_retry_recovers_claim_after_project_binding_committed_first(self, pm_with_assets: ProjectManager) -> None:
        project_dir = _project_dir(pm_with_assets)
        old_sheet = project_dir / "characters" / "角色A.png"
        new_sheet = project_dir / "characters" / "主角甲.png"
        old_sheet.write_bytes(b"current-sheet")
        pm_with_assets.update_project(
            "demo",
            lambda project: project["characters"]["角色A"].update({"character_sheet": "characters/角色A.png"}),
        )
        adapter = ProjectArtifactManifestAdapter(project_dir)
        old_key = ArtifactKey.asset_sheet("character", "角色A")
        new_key = ArtifactKey.asset_sheet("character", "主角甲")
        old_entry = ArtifactManifestEntry("characters/角色A.png", "sha256-v1:" + "a" * 64)
        adapter.put_entry(old_key, old_entry)
        old_sheet.replace(new_sheet)

        def _commit_project_binding(project: dict[str, object]) -> None:
            characters = project["characters"]
            assert isinstance(characters, dict)
            entry = characters.pop("角色A")
            assert isinstance(entry, dict)
            entry["character_sheet"] = "characters/主角甲.png"
            characters["主角甲"] = entry

        pm_with_assets.update_project("demo", _commit_project_binding)

        report = pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲")

        assert (report.episodes, report.references, report.files, report.dry_run) == (0, 0, 0, False)
        assert adapter.get_entry(old_key) is None
        assert adapter.get_entry(new_key) == ArtifactManifestEntry(
            "characters/主角甲.png",
            old_entry.basis_digest,
        )

    def test_project_write_failure_compensates_manifest_claim_rekey(
        self,
        pm_with_assets: ProjectManager,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        project_dir = _project_dir(pm_with_assets)
        sheet = project_dir / "characters" / "角色A.png"
        sheet.write_bytes(b"current-sheet")
        pm_with_assets.update_project(
            "demo",
            lambda project: project["characters"]["角色A"].update({"character_sheet": "characters/角色A.png"}),
        )
        adapter = ProjectArtifactManifestAdapter(project_dir)
        old_key = ArtifactKey.asset_sheet("character", "角色A")
        old_entry = ArtifactManifestEntry(
            artifact_path="characters/角色A.png",
            basis_digest="sha256-v1:" + "a" * 64,
        )
        adapter.put_entry(old_key, old_entry)
        project_before = (project_dir / "project.json").read_bytes()
        fail_project_json_write(monkeypatch, project_dir / "project.json", after_write=True)

        with pytest.raises(OSError, match="injected project write failure"):
            pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲")

        assert adapter.get_entry(old_key) == old_entry
        assert adapter.get_entry(ArtifactKey.asset_sheet("character", "主角甲")) is None
        assert (project_dir / "project.json").read_bytes() == project_before
        assert "角色A" in pm_with_assets.load_project("demo")["characters"]

    def test_conflict_rejected_atomically(self, pm_with_assets: ProjectManager) -> None:
        pm_with_assets.save_script("demo", narration_script(), "episode_1.json")
        nfd = unicodedata.normalize("NFD", "café")

        def _add_nfd_key(project: dict) -> None:
            project["characters"][nfd] = {"description": "存量 NFD key"}

        pm_with_assets.update_project("demo", _add_nfd_key)

        with pytest.raises(AssetRenameConflictError) as exc_info:
            pm_with_assets.rename_asset("demo", "characters", "角色A", "café")

        assert exc_info.value.conflict_name == nfd
        project = pm_with_assets.load_project("demo")
        assert "角色A" in project["characters"]
        assert _load_script(pm_with_assets)["segments"][0]["characters_in_segment"] == ["角色A"]

    def test_orphan_destination_file_rejected_atomically(self, pm_with_assets: ProjectManager) -> None:
        """新名下的孤儿文件没有对应资产，资产桶冲突检查看不见它，须在迁移前独立拦下。"""
        pm_with_assets.save_script("demo", narration_script(), "episode_1.json")
        project_dir = _project_dir(pm_with_assets)
        sheet = project_dir / "characters" / "角色A.png"
        sheet.write_bytes(b"sheet")
        orphan = project_dir / "characters" / "主角甲.png"
        orphan.write_bytes(b"orphan")

        with pytest.raises(AssetRenameFileCollisionError):
            pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲", dry_run=True)

        with pytest.raises(AssetRenameFileCollisionError) as exc_info:
            pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲")

        assert exc_info.value.destination == orphan
        assert orphan.read_bytes() == b"orphan"
        assert sheet.read_bytes() == b"sheet"
        assert "角色A" in pm_with_assets.load_project("demo")["characters"]
        assert _load_script(pm_with_assets)["segments"][0]["characters_in_segment"] == ["角色A"]

    def test_legacy_quarantine_drafts_are_not_scanned_or_modified(self, pm_with_assets: ProjectManager) -> None:
        """废弃的 4 个 *.invalid.json 已从资产级联扫描清单剔除，改名不扫描、不改写也不删除它们。"""
        draft_dir = _project_dir(pm_with_assets) / "drafts" / "episode_1"
        draft_dir.mkdir(parents=True)
        drafts = {
            REFERENCE_VIDEO_SCRIPT_PLAN_QUARANTINE_FILENAME: {
                "kind": "reference_video_script_plan",
                "episode": 1,
                "meta": {},
                "violations": [],
                "content": {"units": [{"duration_seconds": 8, "source_text": "原文", "text": "@[角色A] 在河边"}]},
            },
            REFERENCE_VIDEO_PROMPT_AUTHORING_QUARANTINE_FILENAME: {
                "kind": "reference_video_prompt_authoring",
                "episode": 1,
                "meta": {},
                "violations": [],
                "content": {"title": "标题", "units": [{"text": "@[角色A] 抬头"}]},
            },
            DRAMA_SCRIPT_PLAN_QUARANTINE_FILENAME: {
                "kind": "drama_script_plan",
                "episode": 1,
                "meta": {},
                "violations": [],
                "content": {
                    "title": "标题",
                    "scenes": [
                        {
                            "scene_id": "E1S01",
                            "duration_seconds": 8,
                            "segment_break": False,
                            "characters_in_scene": ["角色A"],
                            "scenes": [],
                            "props": [],
                            "scene_description": "河边",
                            "utterances": [{"kind": "dialogue", "speaker": "角色A", "text": "我来了"}],
                            "source_text": "原文",
                        }
                    ],
                },
            },
            NARRATION_SCRIPT_PLAN_QUARANTINE_FILENAME: {
                "kind": "narration_script_plan",
                "episode": 1,
                "meta": {},
                "violations": [],
                "content": {
                    "segments": [
                        {
                            "segment_id": "E1S01",
                            "novel_text": "原文",
                            "duration_seconds": 8,
                            "segment_break": False,
                            "characters_in_segment": ["角色A"],
                            "scenes": [],
                            "props": [],
                        }
                    ]
                },
            },
        }
        before_bytes: dict[str, bytes] = {}
        for filename, payload in drafts.items():
            path = draft_dir / filename
            atomic_write_json(path, payload)
            before_bytes[filename] = path.read_bytes()

        report = pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲")

        assert report.references == 0
        assert report.episodes == 0
        for filename, raw in before_bytes.items():
            assert (draft_dir / filename).read_bytes() == raw

    def test_history_under_new_name_rejected_atomically(self, pm_with_assets: ProjectManager) -> None:
        """删除资产只删资产桶 key、版本历史留存，改名过去会不可恢复地覆盖它——整体拒绝。"""
        project_dir = _project_dir(pm_with_assets)
        pm_with_assets.upsert_assets("demo", "characters", {"角色B": {"description": "配角"}})
        sheet_b = project_dir / "characters" / "角色B.png"
        sheet_b.write_bytes(b"b1")
        vm = VersionManager(project_dir)
        vm.add_version("characters", "角色B", "配角初版", source_file=sheet_b)
        pm_with_assets.update_project("demo", lambda project: project["characters"].pop("角色B"))
        sheet_b.unlink()

        sheet_a = project_dir / "characters" / "角色A.png"
        sheet_a.write_bytes(b"a1")
        vm.add_version("characters", "角色A", "主角初版", source_file=sheet_a)

        for dry_run in (True, False):
            with pytest.raises(AssetRenameHistoryCollisionError):
                pm_with_assets.rename_asset("demo", "characters", "角色A", "角色B", dry_run=dry_run)

        assert vm.get_versions("characters", "角色B")["current_version"] == 1
        assert vm.get_versions("characters", "角色A")["current_version"] == 1
        assert "角色A" in pm_with_assets.load_project("demo")["characters"]


class TestDerivativeReferenceCascade:
    """``角色/衍生`` 的级联改名（ADR 0006）：本体改名连带，衍生改名只动自己那一套。"""

    @staticmethod
    def _register(manager: ProjectManager, *derivatives: str) -> None:
        def _add(project: dict) -> None:
            project["characters"]["角色A"]["derivatives"] = {
                name: {"description": f"{name}的变化", "character_sheet": ""} for name in derivatives
            }

        manager.update_project("demo", _add)

    @staticmethod
    def _script_with_derivative_references() -> dict[str, Any]:
        script = narration_script()
        script["segments"][0]["characters_in_segment"] = ["角色A", "角色A/劲装"]
        return script

    def test_character_rename_rewrites_every_derivative_form(self, pm_with_assets: ProjectManager) -> None:
        self._register(pm_with_assets, "劲装")
        pm_with_assets.save_script("demo", self._script_with_derivative_references(), "episode_1.json")
        reference_script = make_reference_script(2)
        reference_script["video_units"][0]["text"] = "@[角色A/劲装] 推门。@[角色A/劲装]{我来了}"
        pm_with_assets.save_script("demo", reference_script, "episode_2.json")

        pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲")

        assert _load_script(pm_with_assets)["segments"][0]["characters_in_segment"] == ["主角甲", "主角甲/劲装"]
        unit = pm_with_assets.load_script("demo", "episode_2.json")["video_units"][0]
        assert unit["text"] == "@[主角甲/劲装] 推门。@[主角甲/劲装]{我来了}"
        assert list(pm_with_assets.load_project("demo")["characters"]["主角甲"]["derivatives"]) == ["劲装"]

    def test_derivative_rename_rewrites_only_that_form(self, pm_with_assets: ProjectManager) -> None:
        self._register(pm_with_assets, "劲装", "兽化")
        script = self._script_with_derivative_references()
        script["segments"][0]["characters_in_segment"] = ["角色A", "角色A/劲装", "角色A/兽化"]
        pm_with_assets.save_script("demo", script, "episode_1.json")
        reference_script = make_reference_script(2)
        reference_script["video_units"][0]["text"] = "@[角色A] @[角色A/劲装] @[角色A/兽化]"
        pm_with_assets.save_script("demo", reference_script, "episode_2.json")

        entry = pm_with_assets.rename_asset_derivative("character", "demo", "角色A", "劲装", "夜行衣")

        assert list(entry["derivatives"]) == ["夜行衣", "兽化"]
        assert _load_script(pm_with_assets)["segments"][0]["characters_in_segment"] == [
            "角色A",
            "角色A/夜行衣",
            "角色A/兽化",
        ]
        unit = pm_with_assets.load_script("demo", "episode_2.json")["video_units"][0]
        assert unit["text"] == "@[角色A] @[角色A/夜行衣] @[角色A/兽化]"

    def test_derivative_rename_leaves_the_speaker_field_alone(self, pm_with_assets: ProjectManager) -> None:
        """``speaker`` 只承载本体名，衍生改名不该动它。"""
        self._register(pm_with_assets, "劲装")
        pm_with_assets.save_script("demo", drama_script(), "episode_1.json")

        pm_with_assets.rename_asset_derivative("character", "demo", "角色A", "劲装", "夜行衣")

        assert _load_script(pm_with_assets)["scenes"][0]["utterances"][0]["speaker"] == "角色A"


class TestAssetDeletionPreview:
    """删除资产的 dry_run：只读扫描，引用数与重命名同一套扫描，按集列出。"""

    @staticmethod
    def _snapshot(project_dir: Path) -> dict[str, bytes]:
        """项目目录下全部文件的字节，包括已有锁文件。"""
        return {
            str(path.relative_to(project_dir)): path.read_bytes() for path in project_dir.rglob("*") if path.is_file()
        }

    def test_preview_lists_references_by_episode_without_writing(self, pm_with_assets: ProjectManager) -> None:
        TestDerivativeReferenceCascade._register(pm_with_assets, "劲装")
        pm_with_assets.save_script("demo", drama_script(), "episode_1.json")
        reference_script = make_reference_script(3)
        reference_script["video_units"][0]["text"] = "@[角色A] 回头，@[角色A/劲装] 推门"
        pm_with_assets.save_script("demo", reference_script, "episode_3.json")
        draft_path = _project_dir(pm_with_assets) / "drafts" / "episode_2" / "script_plan_reference_units.json"
        draft_path.parent.mkdir(parents=True)
        atomic_write_json(draft_path, {"units": [{"unit_id": "E2U1", "text": "@[角色A] 在河边"}]})
        project_dir = _project_dir(pm_with_assets)
        before = self._snapshot(project_dir)

        preview = pm_with_assets.preview_asset_deletion("demo", "characters", "角色A")

        after = self._snapshot(project_dir)
        added = after.keys() - before.keys()
        assert all(Path(path).suffix == ".lock" and after[path] == b"" for path in added)
        assert {path: content for path, content in after.items() if path not in added} == before
        assert preview.name == "角色A"
        assert [(item.episode, item.references) for item in preview.episodes] == [(1, 2), (2, 1), (3, 2)]
        renamed = pm_with_assets.rename_asset("demo", "characters", "角色A", "主角甲", dry_run=True)
        assert preview.references == renamed.references == 5
        assert self._snapshot(project_dir) == after
