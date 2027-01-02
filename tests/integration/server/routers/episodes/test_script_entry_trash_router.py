"""移除分镜再从项目回收站恢复：剧本条目路由与项目回收站路由串起来，在真实项目目录上验证。"""

import json
import threading
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.artifacts.artifact_currency import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus, ProjectArtifactManifestAdapter
from lib.artifacts.artifact_planner import TargetStatePlanner
from lib.artifacts.artifact_registration import register_current_artifact
from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.visual_artifact_provenance import GridStoryboardVisual, build_grid_member_storyboard_visual_basis
from lib.episode.episode_deletion import delete_episode
from lib.infra.api_errors import ApiError
from lib.project import project_trash
from lib.project.project_manager import ProjectManager
from lib.project.resource_paths import resource_relative_path
from lib.script.script_batch_edit import ScriptBatchEditor
from server.routers.projects import project_trash as trash_router
from server.routers.projects import projects
from tests.factories import export_exchange_history as use_legacy_history
from tests.integration.server.routers.projects_router_support import build_projects_client, override

pytestmark = pytest.mark.usefixtures("bound_db_factory")

_SHOT = {
    "duration_seconds": 6,
    "novel_text": "风吹过旷野。",
    "characters_in_segment": [],
    "image_prompt": "荒野",
    "video_prompt": "转身",
}


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, sqlite=False) -> tuple[ProjectManager, TestClient]:
    """解说项目 ``demo``：第 1 集三个分镜，E1S02 与 E1S03 各有一张带版本历史的分镜图。"""
    manager = ProjectManager(str(tmp_path))
    manager.create_project("demo", content_mode="narration")
    manager.create_project_metadata("demo", "Demo", "Anime", "narration")
    project_dir = manager.get_project_path("demo")
    if not sqlite:
        use_legacy_history(project_dir)
    segments = []
    for item_id in ("E1S01", "E1S02", "E1S03"):
        assets: dict[str, Any] = {}
        if item_id != "E1S01":
            image = resource_relative_path("storyboards", item_id)
            (project_dir / image).parent.mkdir(parents=True, exist_ok=True)
            (project_dir / image).write_bytes(f"image-{item_id}".encode())
            VersionManager(project_dir).add_version(
                "storyboards", item_id, f"提示词 {item_id}", source_file=project_dir / image
            )
            assets = {"storyboard_image": image}
        segments.append({"segment_id": item_id, **_SHOT, "generated_assets": assets})
    manager.save_script(
        "demo", {"episode": 1, "title": "第一集", "content_mode": "narration", "segments": segments}, "episode_1.json"
    )
    http = build_projects_client(monkeypatch, manager)
    override(http, projects.get_script_batch_editor_factory, lambda: lambda pm=None: ScriptBatchEditor(pm or manager))
    cast(FastAPI, http.app).include_router(trash_router.router, prefix="/api/v1")
    return manager, http


def _segments(manager: ProjectManager) -> list[dict[str, Any]]:
    return manager.load_script("demo", "episode_1.json")["segments"]


def _revision(http: TestClient) -> int:
    return http.get("/api/v1/projects/demo/scripts/episode_1.json").json()["revision"]


def _remove(http: TestClient, item_id: str) -> dict[str, Any]:
    removed = http.delete(
        f"/api/v1/projects/demo/script-items/{item_id}?script_file=episode_1.json&base_revision={_revision(http)}"
    )
    assert removed.status_code == 200, removed.text
    [record] = [r for r in http.get("/api/v1/projects/demo/trash").json()["records"] if r["object"]["id"] == item_id]
    return record


@pytest.mark.parametrize("changed_input", [False, True])
@pytest.mark.parametrize("sqlite", [False, True])
def test_a_removed_shot_comes_back_after_its_predecessor_under_a_new_id_with_media_and_history(
    sqlite: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed_input: bool
) -> None:
    manager, http = _project(tmp_path, monkeypatch, sqlite=sqlite)
    project_dir = manager.get_project_path("demo")
    manager.update_script_locked(
        "demo", "episode_1.json", lambda script: script["segments"][1].update(novel_text="videos/scene_E1S02.mp4")
    )
    history = VersionManager(project_dir).get_versions("storyboards", "E1S02")
    key = ArtifactKey.episode_storyboard(1, "E1S02")
    register_current_artifact(project_dir, key)
    adapter = ProjectArtifactManifestAdapter(project_dir)
    claim = adapter.get_entry(key)
    assert claim is not None
    with http:
        record = _remove(http, "E1S02")

        assert [s["segment_id"] for s in _segments(manager)] == ["E1S01", "E1S03"]
        assert (record["object"]["kind"], record["object"]["episode"], record["has_snapshot"]) == (
            "script_entry",
            1,
            True,
        )
        assert {"storyboards/scene_E1S02.png", history["versions"][0]["file"]} <= set(record["files"])
        assert not (project_dir / "storyboards" / "scene_E1S02.png").exists()
        assert not VersionManager(project_dir).get_versions("storyboards", "E1S02")["versions"]
        assert adapter.get_entry(key) is None
        if changed_input:
            manager.update_project("demo", lambda project: project.update(style="水彩"))

        restored = http.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

        assert restored.status_code == 200, restored.text
        assert (restored.json()["object"]["id"], restored.json()["degraded"]) == ("E1S04", False)
        obj = restored.json()["object"]
        assert (obj["episode"], obj["item_id"], obj["position"]) == (1, "E1S04", 2)
        segments = _segments(manager)
        assert [s["segment_id"] for s in segments] == ["E1S01", "E1S04", "E1S03"]
        assert segments[1]["generated_assets"]["storyboard_image"] == "storyboards/scene_E1S04.png"
        assert segments[1]["novel_text"] == "videos/scene_E1S02.mp4"
        assert (project_dir / "storyboards" / "scene_E1S04.png").read_bytes() == b"image-E1S02"
        assert not (project_dir / "storyboards" / "scene_E1S02.png").exists()
        [snapshot] = VersionManager(project_dir).get_versions("storyboards", "E1S04")["versions"]
        assert snapshot["prompt"] == history["versions"][0]["prompt"]
        assert (project_dir / snapshot["file"]).read_bytes() == b"image-E1S02"
        assert adapter.get_entry(key) is None
        new_key = ArtifactKey.episode_storyboard(1, "E1S04")
        new_claim = adapter.get_entry(new_key)
        assert new_claim is not None
        assert (new_claim.artifact_path, new_claim.basis_digest) == ("storyboards/scene_E1S04.png", claim.basis_digest)
        status = ArtifactCurrencyResolver(project_dir).compare(new_key, artifact_path=new_claim.artifact_path).status
        assert status is ArtifactStatus.STALE
        assert http.get("/api/v1/projects/demo/trash").json()["records"] == []


def test_a_removed_last_shot_keeps_its_id_out_of_new_items_and_comes_back_under_a_new_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, http = _project(tmp_path, monkeypatch)
    project_dir = manager.get_project_path("demo")
    with http:
        record = _remove(http, "E1S03")
        inserted = http.post(
            "/api/v1/projects/demo/script-items",
            json={
                "base_revision": _revision(http),
                "script_file": "episode_1.json",
                "after_id": "E1S01",
                "novel_text": "新的一镜。",
            },
        )
        assert inserted.json()["item"]["segment_id"] == "E1S04"

        restored = http.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

    assert restored.status_code == 200, restored.text
    assert restored.json()["object"]["id"] == "E1S05"
    segments = _segments(manager)
    assert [s["segment_id"] for s in segments] == ["E1S01", "E1S04", "E1S02", "E1S05"]
    assert segments[3]["generated_assets"]["storyboard_image"] == "storyboards/scene_E1S05.png"
    assert segments[1]["generated_assets"] == {}
    assert (project_dir / "storyboards" / "scene_E1S05.png").read_bytes() == b"image-E1S03"
    assert not (project_dir / "storyboards" / "scene_E1S03.png").exists()
    versions = VersionManager(project_dir)
    assert not versions.get_versions("storyboards", "E1S03")["versions"]
    [snapshot] = versions.get_versions("storyboards", "E1S05")["versions"]
    assert Path(snapshot["file"]).name.startswith("E1S05_v1_")
    assert (project_dir / snapshot["file"]).read_bytes() == b"image-E1S03"


def test_a_renumbered_grid_member_comes_back_as_a_plain_shot_that_the_planner_plans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, http = _project(tmp_path, monkeypatch)
    project_dir = manager.get_project_path("demo")
    composite = project_dir / "grids/grid_123456789abc.png"
    composite.parent.mkdir(exist_ok=True)
    composite.write_bytes(b"grid")
    basis = build_grid_member_storyboard_visual_basis(
        group_id=composite.stem,
        members=[
            GridStoryboardVisual(s["segment_id"], s["image_prompt"], s["video_prompt"]) for s in _segments(manager)
        ],
        cell_index=2,
        composite_image=composite,
        rows=2,
        columns=2,
        style="Anime",
        member_aspect_ratio="9:16",
    )
    versions = VersionManager(project_dir)
    versions.add_version(
        "storyboards",
        "E1S03",
        "",
        source_file=project_dir / "storyboards/scene_E1S03.png",
        source="grid_split",
        artifact_image_basis=basis.to_evidence_dict(),
    )
    with http:
        record = _remove(http, "E1S03")
        http.post(
            "/api/v1/projects/demo/script-items",
            json={
                "base_revision": _revision(http),
                "script_file": "episode_1.json",
                "after_id": "E1S01",
                "novel_text": "新的一镜。",
            },
        )
        restored = http.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

    assert restored.json()["object"]["id"] == "E1S05", restored.text
    selected = versions.get_current_record("storyboards", "E1S05")
    assert selected is not None
    assert selected["artifact_image_basis"] == basis.to_evidence_dict()
    restored_basis = TargetStatePlanner(project_dir).resolve_basis(ArtifactKey.episode_storyboard(1, "E1S05"))
    assert restored_basis is not None
    assert restored_basis.kind == "artifact-visual/storyboard-image"


@pytest.mark.parametrize("degraded", [False, True])
def test_two_concurrent_restores_of_one_record_put_it_back_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, degraded: bool
) -> None:
    manager, http = _project(tmp_path, monkeypatch)
    project_dir = manager.get_project_path("demo")
    source = project_dir / "source" / "race.txt"
    source.write_text("恢复时的迁移屏障", encoding="utf-8")
    with http:
        if degraded:
            impact = delete_episode(manager, "demo", 1)
            delete_episode(manager, "demo", 1, revision=impact.impact.revision)
            [record] = http.get("/api/v1/projects/demo/trash").json()["records"]
        else:
            record = _remove(http, "E1S03")
    outcomes: list[object] = []
    staged = threading.Barrier(2)
    read_bytes = Path.read_bytes

    def read_staged_source(path: Path) -> bytes:
        if path.name == source.name and any(p.name.startswith(".restore-") for p in path.parents):
            staged.wait(timeout=30)
            if degraded:
                raise FileNotFoundError(path)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_staged_source)

    def restore() -> None:
        try:
            outcomes.append(project_trash.restore(project_dir, record["id"]))
        except ApiError as exc:
            outcomes.append(exc)

    racers = [threading.Thread(target=restore) for _ in range(2)]
    for racer in racers:
        racer.start()
    for racer in racers:
        racer.join(timeout=30)
        assert not racer.is_alive()

    [failure] = [o for o in outcomes if isinstance(o, ApiError)]
    assert failure.key == ("trash_restore_download_only" if degraded else "trash_record_not_found")
    assert len(outcomes) == 2
    if degraded:
        [kept] = project_trash.list_records(project_dir)
        assert kept.download_only
        assert kept.files == ("scripts/episode_1.json",)
        assert not (project_dir / "scripts/episode_1.json").exists()
        assert manager.load_project("demo")["episodes"] == []
        assert sorted(p.name for p in (project_dir / "storyboards").iterdir()) == [
            "scene_E1S02.png",
            "scene_E1S03.png",
        ]
    else:
        assert [s["segment_id"] for s in _segments(manager)] == ["E1S01", "E1S02", "E1S04"]
        assert sorted(p.name for p in (project_dir / "storyboards").iterdir()) == [
            "scene_E1S02.png",
            "scene_E1S04.png",
        ]
    assert not VersionManager(project_dir).get_versions("storyboards", "E1S05")["versions"]


@pytest.mark.parametrize("sqlite", [False, True])
def test_a_shot_whose_episode_was_deleted_too_can_only_come_back_with_the_episode(
    sqlite: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, http = _project(tmp_path, monkeypatch, sqlite=sqlite)
    with http:
        record = _remove(http, "E1S02")
        impact = delete_episode(manager, "demo", 1)
        delete_episode(manager, "demo", 1, revision=impact.impact.revision)

        refused = http.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

        assert refused.status_code == 409
        assert "只能随集恢复" in refused.json()["detail"]
        records = {r["object"]["kind"]: r for r in http.get("/api/v1/projects/demo/trash").json()["records"]}
        assert records["script_entry"]["id"] == record["id"]

        episode_back = http.post(f"/api/v1/projects/demo/trash/{records['episode']['id']}/restore")
        shot_back = http.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

    assert episode_back.status_code == 200, episode_back.text
    assert shot_back.status_code == 200, shot_back.text
    assert shot_back.json()["degraded"] is False
    assert [s["segment_id"] for s in _segments(manager)] == ["E1S01", "E1S04", "E1S03"]


def test_a_failure_while_moving_the_media_leaves_the_script_media_and_trash_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, http = _project(tmp_path, monkeypatch)
    project_dir = manager.get_project_path("demo")
    script_before = (project_dir / "scripts" / "episode_1.json").read_bytes()
    versions_before = (project_dir / "versions" / "versions.json").read_bytes()

    detach_attempted = False

    def broken_detach(self: VersionManager, resources: object) -> None:
        nonlocal detach_attempted
        detach_attempted = True
        raise OSError("disk full")

    monkeypatch.setattr(  # audit-tests: io-fault-injection -- 注入磁盘满 IO 失败以验证废纸篓与剧本零落盘
        VersionManager, "detach_resources", broken_detach
    )
    with http:
        removed = http.delete(
            f"/api/v1/projects/demo/script-items/E1S02?script_file=episode_1.json&base_revision={_revision(http)}"
        )
        records = http.get("/api/v1/projects/demo/trash").json()["records"]

    assert detach_attempted
    assert removed.status_code == 500, removed.text
    assert removed.json()["detail"]["problems"][0]["code"] == "commit_failed"
    assert (project_dir / "scripts" / "episode_1.json").read_bytes() == script_before
    assert (project_dir / "versions" / "versions.json").read_bytes() == versions_before
    assert (project_dir / "storyboards" / "scene_E1S02.png").read_bytes() == b"image-E1S02"
    assert records == []


def test_a_removed_shot_without_media_still_becomes_a_record_and_returns_to_the_front(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, http = _project(tmp_path, monkeypatch)
    with http:
        record = _remove(http, "E1S01")
        assert record["files"] == []

        restored = http.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

    assert restored.status_code == 200, restored.text
    assert [s["segment_id"] for s in _segments(manager)] == ["E1S04", "E1S02", "E1S03"]


def test_a_shot_without_media_that_cannot_be_taken_out_keeps_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没有被删文件的记录降级后什么都加回不了：恢复失败、记录保留，修好后可以重试。"""
    manager, http = _project(tmp_path, monkeypatch)
    project_dir = manager.get_project_path("demo")
    with http:
        record = _remove(http, "E1S01")
        snapshot_script = (
            project_trash.trash_dir(project_dir)
            / record["id"]
            / project_trash.SNAPSHOT_DIRNAME
            / "scripts"
            / "episode_1.json"
        )
        intact = snapshot_script.read_bytes()
        snapshot_script.write_text("{broken", encoding="utf-8")

        refused = http.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")
        kept = [r["id"] for r in http.get("/api/v1/projects/demo/trash").json()["records"]]
        snapshot_script.write_bytes(intact)
        retried = http.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

    assert refused.status_code == 409, refused.text
    assert kept == [record["id"]]
    assert retried.status_code == 200, retried.text
    assert [s["segment_id"] for s in _segments(manager)] == ["E1S04", "E1S02", "E1S03"]


def test_a_renumbered_shot_does_not_take_the_history_its_new_id_had_when_it_was_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """快照里残留的 E1S05 历史不能随 E1S01 一起恢复。"""
    manager, http = _project(tmp_path, monkeypatch)
    project_dir = manager.get_project_path("demo")
    versions = VersionManager(project_dir)
    versions.add_version("storyboards", "E1S05", "旧分镜", source_file=project_dir / "storyboards/scene_E1S03.png")
    with http:
        record = _remove(http, "E1S01")
        snapshot = project_trash.trash_dir(project_dir) / record["id"] / project_trash.SNAPSHOT_DIRNAME
        assert VersionManager(snapshot).get_versions("storyboards", "E1S05")["versions"]
        versions.detach_resources([("storyboards", "E1S05")])
        _remove(http, "E1S02")
        _remove(http, "E1S03")
        inserted = http.post(
            "/api/v1/projects/demo/script-items",
            json={"base_revision": _revision(http), "script_file": "episode_1.json", "novel_text": "新的一镜。"},
        )
        assert inserted.json()["item"]["segment_id"] == "E1S04", inserted.text

        restored = http.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

    assert restored.status_code == 200, restored.text
    assert restored.json()["degraded"] is False
    assert restored.json()["object"]["id"] == "E1S05"
    assert [s["segment_id"] for s in _segments(manager)] == ["E1S05", "E1S04"]
    assert not VersionManager(project_dir).get_versions("storyboards", "E1S05")["versions"]


def test_records_name_removed_shots_by_their_position_and_text_at_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回收站按删除时的位置与正文摘录称呼条目：同一集删掉的多条记录凭它们区分，不靠内部编号。"""
    manager, http = _project(tmp_path, monkeypatch)
    with manager.locked_script("demo", "episode_1.json") as script:
        script["segments"][2]["novel_text"] = "夜色里  一盏灯\n亮了很久很久，直到天明。"
    with http:
        last = _remove(http, "E1S03")
        first = _remove(http, "E1S01")

    assert (last["object"]["item_position"], last["object"]["item_excerpt"]) == (3, "夜色里 一盏灯 亮了很久很久，直…")
    assert (first["object"]["item_position"], first["object"]["item_excerpt"]) == (1, "风吹过旷野。")


def test_overwriting_the_script_records_each_dropped_shot_at_its_position_before_the_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, _http = _project(tmp_path, monkeypatch)
    script = manager.load_script("demo", "episode_1.json")

    manager.save_script("demo", {**script, "segments": script["segments"][:1]}, "episode_1.json")

    records = project_trash.list_records(manager.get_project_path("demo"))
    assert sorted((r.object["id"], r.object["item_position"], r.object["item_excerpt"]) for r in records) == [
        ("E1S02", 2, "风吹过旷野。"),
        ("E1S03", 3, "风吹过旷野。"),
    ]


def test_overwritten_shots_keep_independent_restorable_histories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    manager, http = _project(tmp_path, monkeypatch, sqlite=True)
    directory = manager.get_project_path("demo")
    source = directory / "source" / "episode_1.txt"
    source.write_text("before replacement")
    script = manager.load_script("demo", "episode_1.json")
    manager.save_script("demo", {**script, "segments": script["segments"][:1]}, "episode_1.json")
    source.write_text("after replacement")

    records = project_trash.list_records(directory)
    assert len(records) == 2
    with http:
        for record in records:
            snapshot = project_trash.trash_dir(directory) / record.id / project_trash.SNAPSHOT_DIRNAME
            assert (snapshot / "source/episode_1.txt").read_text() == "before replacement"
            restored = http.post(f"/api/v1/projects/demo/trash/{record.id}/restore")
            assert restored.status_code == 200, restored.text
            assert not restored.json()["degraded"]
            new_id = restored.json()["object"]["id"]
            history = VersionManager(directory).get_versions("storyboards", new_id)
            assert history["versions"][0]["prompt"] == f"提示词 {record.object['id']}"


@pytest.mark.parametrize("confirm", [False, True])
def test_rolled_back_script_replacement_removes_every_new_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, confirm: bool
):
    manager, _http = _project(tmp_path, monkeypatch, sqlite=True)
    directory = manager.get_project_path("demo")
    versions = VersionManager(directory)
    script = manager.load_script("demo", "episode_1.json")
    script_path = directory / "scripts" / "episode_1.json"
    before = script_path.read_bytes()
    histories = {item_id: versions.get_versions("storyboards", item_id) for item_id in ("E1S02", "E1S03")}

    def abort_replacement() -> None:
        with project_metadata_lock(directory):
            manager.save_script(
                "demo", {**script, "segments": script["segments"][:1]}, "episode_1.json", new_script_version=confirm
            )
            assert len(project_trash.list_records(directory)) == (1 if confirm else 2)
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        abort_replacement()

    assert script_path.read_bytes() == before
    for item_id, history in histories.items():
        assert versions.get_versions("storyboards", item_id) == history
        media = directory / resource_relative_path("storyboards", item_id)
        assert media.read_bytes() == f"image-{item_id}".encode()
    assert not any(path.is_file() for path in project_trash.trash_dir(directory).rglob("*"))


@pytest.mark.parametrize("sqlite", [False, True])
def test_failed_overwrite_manifest_commit_withdraws_only_moved_files(tmp_path, monkeypatch, sqlite):
    from lib.project.script_entry_cleanup import archive_script_overwrite

    manager, _http = _project(tmp_path, monkeypatch, sqlite=sqlite)
    project = manager.get_project_path("demo")
    versions = VersionManager(project)
    rel = "scripts/episode_1.json"
    current_script = (project / rel).read_bytes()
    key = ("storyboards", "E1S02")
    history = versions.resource_records([key])
    paths = [resource_relative_path(*key), *versions.snapshot_files(history)]
    original = {path: (project / path).read_bytes() for path in paths}

    def refuse_manifest():
        assert not versions.get_versions(*key)["versions"]
        assert len(project_trash.list_records(project)) == 1
        raise RuntimeError("manifest conflict")

    with project_metadata_lock(project), pytest.raises(RuntimeError, match="manifest conflict"):
        archive_script_overwrite(project, 1, "episode_1.json", [key[1]], {rel: b"old script"}, refuse_manifest)

    assert versions.resource_records([key]) == history
    assert {path: (project / path).read_bytes() for path in paths} == original
    assert (project / rel).read_bytes() == current_script
    assert project_trash.list_records(project) == []


def test_a_record_without_a_position_snapshot_still_lists_and_restores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """位置与摘录是可选字段；缺少这些字段的记录照常列出与恢复。"""
    manager, http = _project(tmp_path, monkeypatch)
    project_dir = manager.get_project_path("demo")
    with http:
        record = _remove(http, "E1S02")
        stored_path = project_trash.trash_dir(project_dir) / record["id"] / "record.json"
        stored = json.loads(stored_path.read_text(encoding="utf-8"))
        del stored["object"]["item_position"], stored["object"]["item_excerpt"]
        stored_path.write_text(json.dumps(stored), encoding="utf-8")
        [listed] = http.get("/api/v1/projects/demo/trash").json()["records"]
        assert "item_position" not in listed["object"]

        restored = http.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")

    assert restored.status_code == 200, restored.text
    assert [s["segment_id"] for s in _segments(manager)] == ["E1S01", "E1S04", "E1S03"]
