"""资产进出项目回收站：删除、衍生删除与资产合并成为删除记录，恢复按落地规则加回，名字被占用时走改名级联加后缀。"""

import errno
import json
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import time_machine
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.artifacts.artifact_registration import register_current_resource_artifact
from lib.artifacts.version_manager import VersionManager
from lib.generation.deleted_target import GenerationTargetDeletedError, trash_result_if_target_deleted
from lib.project import asset_trash, project_trash, trash_restore
from lib.project.project_manager import ProjectManager
from server.http.error_handlers import register_error_handlers
from server.routers.assets import asset_sheets, characters, derivative_uploads, scenes
from server.routers.projects import files, versions
from server.routers.projects import project_trash as trash_router
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.factories import export_exchange_history
from tests.fakes import use_project_manager
from tests.integration.server.derivative_sheet_support import read_project_json as _project
from tests.integration.server.derivative_sheet_support import solid_png_bytes

pytestmark = pytest.mark.usefixtures("bound_db_factory")

CHARACTERS = "/api/v1/projects/demo/characters"
TRASH = "/api/v1/projects/demo/trash"


@pytest.fixture(scope="module", params=["json", "sqlite"])
def asset_template(tmp_path_factory: pytest.TempPathFactory, request) -> Path:
    manager = ProjectManager(tmp_path_factory.mktemp("asset-trash"))
    manager.create_project("demo")
    manager.create_project_metadata("demo", "Demo", "Anime", "narration")
    if request.param == "json":
        export_exchange_history(manager.get_project_path("demo"))
    return manager.data_root


@pytest.fixture
def asset_pm(tmp_path: Path, asset_template: Path) -> ProjectManager:
    return ProjectManager(shutil.copytree(asset_template, tmp_path / "data"))


@pytest.fixture
def asset_dir(asset_pm: ProjectManager) -> Path:
    return asset_pm.get_project_path("demo")


@pytest.fixture
def asset_client(asset_pm: ProjectManager, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    use_project_manager(monkeypatch, asset_pm)
    app = FastAPI()
    for module in (characters, scenes, trash_router, asset_sheets, files, derivative_uploads, versions):
        app.include_router(module.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    override_auth(app)
    with TestClient(app) as test_client:
        yield test_client


def _create(asset_client: TestClient, name: str, description: str = "少女") -> dict:
    response = asset_client.post(CHARACTERS, json={"name": name, "description": description})
    assert response.status_code == 200, response.text
    return response.json()


def _with_sheet(asset_pm: ProjectManager, asset_dir: Path, name: str, content: bytes) -> None:
    """给角色装一张资产图，并留下两个版本（第二个是当前版本）。"""
    sheet = asset_dir / "characters" / f"{name}.png"
    sheet.parent.mkdir(parents=True, exist_ok=True)
    versions = VersionManager(asset_dir)
    for revision in (b"-v1", b""):
        sheet.write_bytes(content + revision)
        versions.add_version("characters", name, f"prompt{revision.decode()}", source_file=sheet, aspect_ratio="3:4")
    asset_pm.update_asset_entry(
        "character", "demo", name, lambda entry: entry.update(character_sheet=f"characters/{name}.png")
    )


def _only_record(asset_client: TestClient) -> dict:
    records = asset_client.get(TRASH).json()["records"]
    assert len(records) == 1, records
    return records[0]


def _record_of(asset_client: TestClient, **match) -> dict:
    records = asset_client.get(TRASH).json()["records"]
    found = [r for r in records if all(r["object"].get(k) == v for k, v in match.items())]
    assert len(found) == 1, records
    return found[0]


def _record_ids(asset_client: TestClient) -> set[str]:
    return {record["id"] for record in asset_client.get(TRASH).json()["records"]}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 把反斜杠当作路径分隔符，文件名里不会有它")
def test_a_source_file_with_a_backslash_in_its_name_does_not_block_deletion_or_restore(
    asset_client, asset_pm, asset_dir
):
    (asset_dir / "source/第一卷\\序章.txt").write_text("原文", encoding="utf-8")
    _create(asset_client, "阿岚")

    assert asset_client.delete(f"{CHARACTERS}/阿岚").status_code == 200
    restored = asset_client.post(f"{TRASH}/{_only_record(asset_client)['id']}/restore")

    assert restored.status_code == 200, restored.text
    assert "阿岚" in _project(asset_dir)["characters"]
    assert (asset_dir / "source/第一卷\\序章.txt").read_text(encoding="utf-8") == "原文"


def _with_reference_files(asset_pm: ProjectManager, asset_dir: Path, name: str) -> dict[str, str]:
    """给角色装上自己名下的参考图与参考音频，返回字段 → 路径。"""
    fields = {"reference_image": f"characters/refs/{name}.png", "reference_audio": f"characters/refs_audio/{name}.wav"}
    for field, rel in fields.items():
        (asset_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        (asset_dir / rel).write_bytes(f"{name}:{field}".encode())
    asset_pm.update_asset_entry("character", "demo", name, lambda entry: entry.update(fields))
    return fields


def test_reference_files_cannot_point_at_files_of_another_asset(asset_client, asset_pm, asset_dir):
    _create(asset_client, "阿岚")
    shared = _with_reference_files(asset_pm, asset_dir, "阿岚")
    _create(asset_client, "阿青")

    for field, rel in shared.items():
        response = asset_client.patch(f"{CHARACTERS}/阿青", json={field: rel})
        assert response.status_code == 422, response.text
        assert "阿青" in response.json()["detail"]
    created = asset_client.post(CHARACTERS, json={"name": "阿紫", "description": "", **shared})
    assert created.status_code == 422, created.text

    project = _project(asset_dir)
    assert "阿紫" not in project["characters"]
    assert (project["characters"]["阿青"]["reference_image"], project["characters"]["阿青"]["reference_audio"]) == (
        "",
        "",
    )
    own = asset_client.patch(f"{CHARACTERS}/阿青", json={"reference_audio": "characters/refs_audio/阿青.mp3"})
    assert own.status_code == 200, own.text
    unchanged = asset_client.patch(f"{CHARACTERS}/阿岚", json={"description": "新的", **shared})
    assert unchanged.status_code == 200, unchanged.text


def test_an_asset_sheet_cannot_point_at_files_of_another_asset(asset_client, asset_pm, asset_dir):
    _create(asset_client, "阿岚")
    _with_sheet(asset_pm, asset_dir, "阿岚", b"sheet")
    _create(asset_client, "阿青")

    for rel in ("characters/阿岚.png", "characters/refs/阿岚.png", "characters/../characters/阿岚.png"):
        response = asset_client.patch(f"{CHARACTERS}/阿青", json={"character_sheet": rel})
        assert response.status_code == 422, response.text
        assert "阿青" in response.json()["detail"]
    created = asset_client.post(
        CHARACTERS, json={"name": "阿紫", "description": "", "character_sheet": "characters/阿岚.png"}
    )
    assert created.status_code == 422, created.text

    project = _project(asset_dir)
    assert "阿紫" not in project["characters"]
    assert project["characters"]["阿青"]["character_sheet"] == ""
    own = asset_client.patch(f"{CHARACTERS}/阿青", json={"character_sheet": "characters/阿青.png"})
    assert own.status_code == 200, own.text
    unchanged = asset_client.patch(
        f"{CHARACTERS}/阿岚", json={"description": "新的", "character_sheet": "characters/阿岚.png"}
    )
    assert unchanged.status_code == 200, unchanged.text


@pytest.mark.parametrize("sheet_state", ["current", "stale", "uploaded"])
@pytest.mark.parametrize("other_sheet", [False, True])
def test_restore_with_free_name_brings_back_sheet_history_and_name(
    asset_client, asset_pm, asset_dir, sheet_state, other_sheet
):
    _create(asset_client, "阿岚")
    sheet = solid_png_bytes((200, 10, 10))
    _with_sheet(asset_pm, asset_dir, "阿岚", sheet)
    assert register_current_resource_artifact(asset_dir, resource_type="characters", resource_id="阿岚")
    if sheet_state == "uploaded":
        sheet = solid_png_bytes((10, 200, 10))
        uploaded = asset_client.post(
            "/api/v1/projects/demo/upload/character?name=阿岚",
            files={"file": ("sheet.png", sheet, "image/png")},
        )
        assert uploaded.status_code == 200, uploaded.text
    if other_sheet:
        _create(asset_client, "阿青")
        _with_sheet(asset_pm, asset_dir, "阿青", sheet)
        assert register_current_resource_artifact(asset_dir, resource_type="characters", resource_id="阿青")
    if sheet_state == "stale":
        asset_pm.update_asset_entry("character", "demo", "阿岚", lambda entry: entry.update(description="新的描述"))
    status_url = "/api/v1/projects/demo/asset-sheets/status"
    before = asset_client.get(status_url).json()
    assert before["assets"][0]["status"] == ("stale" if sheet_state == "stale" else "current")
    asset_client.delete(f"{CHARACTERS}/阿岚")

    restored = asset_client.post(f"{TRASH}/{_only_record(asset_client)['id']}/restore")

    assert restored.status_code == 200, restored.text
    assert restored.json()["object"]["name"] == "阿岚"
    entry = _project(asset_dir)["characters"]["阿岚"]
    assert (entry["description"], entry["character_sheet"]) == (
        "新的描述" if sheet_state == "stale" else "少女",
        "characters/阿岚.png",
    )
    assert (asset_dir / "characters/阿岚.png").read_bytes() == sheet
    history = VersionManager(asset_dir).get_versions("characters", "阿岚")
    version_count = 3 if sheet_state == "uploaded" else 2
    assert (history["current_version"], len(history["versions"])) == (version_count, version_count)
    assert history["versions"][0]["aspect_ratio"] == "3:4"
    assert asset_client.get(TRASH).json()["records"] == []
    after = asset_client.get(status_url).json()
    assert sorted(after["assets"], key=lambda row: row["unit_id"]) == sorted(
        before["assets"], key=lambda row: row["unit_id"]
    )


@pytest.mark.parametrize("target_first", [False, True])
def test_restoring_a_deleted_asset_before_its_late_generation_keeps_the_original_name(
    asset_client, asset_pm, asset_dir, tmp_path, target_first
):
    _create(asset_client, "阿岚")
    _with_sheet(asset_pm, asset_dir, "阿岚", b"old")
    asset_client.delete(f"{CHARACTERS}/阿岚")
    asset_record = _only_record(asset_client)
    staged = tmp_path / "generated.png"
    staged.write_bytes(b"late-generation")
    with pytest.raises(GenerationTargetDeletedError) as deleted:
        trash_result_if_target_deleted(asset_dir, resource_type="characters", resource_id="阿岚", staged_file=staged)
    generation_id = deleted.value.record.id
    order = [asset_record["id"], generation_id] if target_first else [generation_id, asset_record["id"]]
    results = {}
    for record_id in order:
        restored = asset_client.post(f"{TRASH}/{record_id}/restore")
        assert restored.status_code == 200, restored.text
        results[record_id] = restored.json()

    name = "阿岚" if target_first else "阿岚 (1)"
    assert results[asset_record["id"]]["object"]["name"] == name
    entry = _project(asset_dir)["characters"][name]
    assert (asset_dir / entry["character_sheet"]).read_bytes() == b"old"
    [result_file] = results[generation_id]["restored"]
    assert result_file["as_history"] is target_first
    assert (asset_dir / result_file["path"]).read_bytes() == b"late-generation"
    assert asset_client.get(TRASH).json()["records"] == []


def test_restore_reserves_room_for_suffix_on_a_long_name(asset_client, asset_dir):
    name = "x" * 252
    _create(asset_client, name, "原角色")
    assert asset_client.delete(f"{CHARACTERS}/{name}").status_code == 200
    record_id = _only_record(asset_client)["id"]
    _create(asset_client, name, "新角色")
    restored = asset_client.post(f"{TRASH}/{record_id}/restore")
    assert restored.status_code == 200, restored.text
    bucket = _project(asset_dir)["characters"]
    assert bucket[name]["description"] == "新角色"
    assert bucket["x" * 251 + " (1)"]["description"] == "原角色"


def test_deleting_a_legacy_kelvin_sign_by_its_ascii_name(asset_pm, asset_dir):
    project = _project(asset_dir)
    project["characters"] = {"K": {"description": "旧角色"}}
    (asset_dir / "project.json").write_text(json.dumps(project), encoding="utf-8")
    asset_pm.delete_asset("demo", "characters", "K")
    assert not _project(asset_dir)["characters"]
    [record] = project_trash.list_records(asset_dir)
    assert record.object["name"] == "K"


def test_recreating_a_deleted_name_points_at_the_trash_and_restore_takes_a_suffix(asset_client, asset_pm, asset_dir):
    _create(asset_client, "阿岚")
    _with_sheet(asset_pm, asset_dir, "阿岚", b"old")
    shared = _with_reference_files(asset_pm, asset_dir, "阿岚")
    assert asset_client.delete(f"{CHARACTERS}/阿岚").status_code == 200

    record = _only_record(asset_client)
    assert record["object"] == {"kind": "asset", "asset_type": "character", "name": "阿岚"}
    assert record["has_snapshot"] is True
    assert "characters/阿岚.png" in record["files"]
    assert sum(rel.startswith("versions/characters/") for rel in record["files"]) == 2
    assert not (asset_dir / "characters/阿岚.png").exists()
    assert not VersionManager(asset_dir).get_versions("characters", "阿岚")["versions"]
    assert "阿岚" not in _project(asset_dir)["characters"]
    assert set(shared.values()) <= set(record["files"])
    assert not any((asset_dir / rel).exists() for rel in shared.values())

    record_id = record["id"]
    recreated = _create(asset_client, "阿岚", description="新的阿岚")
    _with_sheet(asset_pm, asset_dir, "阿岚", b"new")
    assert recreated["trash_record_id"] == record_id
    current_before = VersionManager(asset_dir).get_versions("characters", "阿岚")

    restored = asset_client.post(f"{TRASH}/{record_id}/restore")

    assert restored.status_code == 200, restored.text
    assert restored.json()["object"]["name"] == "阿岚 (1)"
    bucket = _project(asset_dir)["characters"]
    assert bucket["阿岚"]["description"] == "新的阿岚"
    assert (asset_dir / "characters/阿岚.png").read_bytes() == b"new"
    assert VersionManager(asset_dir).get_versions("characters", "阿岚") == current_before
    renamed = bucket["阿岚 (1)"]
    assert (renamed["description"], renamed["character_sheet"]) == ("少女", "characters/阿岚 (1).png")
    assert (renamed["reference_image"], renamed["reference_audio"]) == (
        "characters/refs/阿岚 (1).png",
        "characters/refs_audio/阿岚 (1).wav",
    )
    for field in shared:
        assert (asset_dir / renamed[field]).read_bytes() == f"阿岚:{field}".encode()
    assert "阿岚" not in renamed.get("aliases", [])
    assert (asset_dir / "characters/阿岚 (1).png").read_bytes() == b"old"
    history = VersionManager(asset_dir).get_versions("characters", "阿岚 (1)")
    assert len(history["versions"]) == 2
    assert all((asset_dir / item["file"]).is_file() for item in history["versions"])
    assert all(Path(item["file"]).name.startswith("阿岚 (1)_v") for item in history["versions"])


def test_a_name_taken_by_another_asset_type_or_leftover_history_also_takes_a_suffix(asset_client, asset_pm, asset_dir):
    _create(asset_client, "Alan")
    asset_client.delete(f"{CHARACTERS}/Alan")
    record_id = _only_record(asset_client)["id"]
    assert asset_client.post("/api/v1/projects/demo/scenes", json={"name": "alan"}).status_code == 200

    restored = asset_client.post(f"{TRASH}/{record_id}/restore")

    assert restored.json()["object"]["name"] == "Alan (1)"
    assert "Alan (1)" in _project(asset_dir)["characters"]


def test_deleting_a_derivative_is_one_record_and_restores_onto_its_owner(asset_client, asset_pm, asset_dir):
    _create(asset_client, "阿岚")
    sheet = _with_derivative_sheet(asset_client, asset_dir)

    assert asset_client.delete(f"{CHARACTERS}/阿岚/derivatives/战甲").status_code == 200
    record = _only_record(asset_client)
    assert record["object"]["kind"] == "asset_derivative"
    assert not sheet.exists()
    assert "战甲" not in _project(asset_dir)["characters"]["阿岚"]["derivatives"]

    restored = asset_client.post(f"{TRASH}/{record['id']}/restore")

    assert restored.status_code == 200, restored.text
    assert _project(asset_dir)["characters"]["阿岚"]["derivatives"]["战甲"]["description"] == "穿战甲"
    assert sheet.read_bytes() == b"armor"
    assert VersionManager(asset_dir).get_versions("character_derivatives", "阿岚/战甲")["versions"]


def _with_derivative_sheet(asset_client, asset_dir) -> Path:
    added = asset_client.post(f"{CHARACTERS}/阿岚/derivatives", json={"name": "战甲", "description": "穿战甲"})
    assert added.status_code == 200, added.text
    sheet = asset_dir / "characters/derivatives/阿岚/战甲.png"
    sheet.parent.mkdir(parents=True)
    sheet.write_bytes(b"armor")
    VersionManager(asset_dir).add_version("character_derivatives", "阿岚/战甲", "p", source_file=sheet)
    return sheet


def test_a_derivative_deleted_before_its_owner_restores_only_after_the_owner_is_back(asset_client, asset_pm, asset_dir):
    _create(asset_client, "阿岚")
    sheet = _with_derivative_sheet(asset_client, asset_dir)
    asset_client.delete(f"{CHARACTERS}/阿岚/derivatives/战甲")
    derivative = _record_of(asset_client, kind="asset_derivative")["id"]
    asset_client.delete(f"{CHARACTERS}/阿岚")
    owner = _record_of(asset_client, kind="asset")["id"]

    too_early = asset_client.post(f"{TRASH}/{derivative}/restore")
    assert too_early.status_code == 409
    assert "阿岚" in too_early.json()["detail"]
    assert derivative in _record_ids(asset_client)

    assert asset_client.post(f"{TRASH}/{owner}/restore").status_code == 200
    restored = asset_client.post(f"{TRASH}/{derivative}/restore")

    assert restored.status_code == 200, restored.text
    assert restored.json()["degraded"] is False
    assert _project(asset_dir)["characters"]["阿岚"]["derivatives"]["战甲"]["description"] == "穿战甲"
    assert sheet.read_bytes() == b"armor"
    assert VersionManager(asset_dir).get_versions("character_derivatives", "阿岚/战甲")["versions"]


def test_a_derivative_whose_owner_was_purged_restores_only_its_files(asset_client, asset_pm, asset_dir):
    _create(asset_client, "阿岚")
    sheet = _with_derivative_sheet(asset_client, asset_dir)
    asset_client.delete(f"{CHARACTERS}/阿岚/derivatives/战甲")
    derivative = _record_of(asset_client, kind="asset_derivative")["id"]
    asset_client.delete(f"{CHARACTERS}/阿岚")
    assert asset_client.delete(f"{TRASH}/{_record_of(asset_client, kind='asset')['id']}").status_code == 200

    restored = asset_client.post(f"{TRASH}/{derivative}/restore")

    assert restored.status_code == 200, restored.text
    assert restored.json()["degraded"] is True
    assert sheet.read_bytes() == b"armor"


def test_deleting_an_asset_takes_its_derivatives_into_the_same_record(asset_client, asset_pm, asset_dir):
    _create(asset_client, "阿岚")
    asset_client.post(f"{CHARACTERS}/阿岚/derivatives", json={"name": "战甲", "description": "穿战甲"})
    sheet = asset_dir / "characters/derivatives/阿岚/战甲.png"
    sheet.parent.mkdir(parents=True)
    sheet.write_bytes(b"armor")

    asset_client.delete(f"{CHARACTERS}/阿岚")
    record = _only_record(asset_client)
    assert "characters/derivatives/阿岚/战甲.png" in record["files"]
    assert not sheet.parent.exists()

    asset_client.post(f"{TRASH}/{record['id']}/restore")
    assert sheet.read_bytes() == b"armor"
    assert "战甲" in _project(asset_dir)["characters"]["阿岚"]["derivatives"]


def test_merging_moves_the_merged_asset_into_the_trash_and_it_restores_beside_the_target(
    asset_client, asset_pm, asset_dir
):
    _create(asset_client, "阿岚")
    _create(asset_client, "小岚", description="别名")
    _with_sheet(asset_pm, asset_dir, "小岚", b"merged")

    merged = asset_client.post(f"{CHARACTERS}/小岚/merge", json={"target": "阿岚"})
    assert merged.status_code == 200, merged.text
    record = _only_record(asset_client)
    assert record["object"]["merged_into"] == "阿岚"
    assert not (asset_dir / "characters/小岚.png").exists()
    assert not VersionManager(asset_dir).get_versions("characters", "小岚")["versions"]

    restored = asset_client.post(f"{TRASH}/{record['id']}/restore")

    assert restored.json()["object"]["name"] == "小岚"
    assert (asset_dir / "characters/小岚.png").read_bytes() == b"merged"
    assert "小岚" in _project(asset_dir)["characters"]["阿岚"]["aliases"]


def test_a_failed_record_leaves_the_asset_in_place(asset_client, asset_pm, asset_dir):
    _create(asset_client, "阿岚")
    _with_sheet(asset_pm, asset_dir, "阿岚", b"sheet")
    before = VersionManager(asset_dir).get_versions("characters", "阿岚")
    project_trash.trash_dir(asset_dir).parent.mkdir(parents=True, exist_ok=True)
    project_trash.trash_dir(asset_dir).write_text("blocked")

    with TestClient(asset_client.app, raise_server_exceptions=False) as failing:
        assert failing.delete(f"{CHARACTERS}/阿岚").status_code == 500

    assert "阿岚" in _project(asset_dir)["characters"]
    assert (asset_dir / "characters/阿岚.png").read_bytes() == b"sheet"
    assert VersionManager(asset_dir).get_versions("characters", "阿岚") == before


def test_a_suffixed_restore_lands_even_when_the_snapshot_already_held_the_suffixed_name(
    asset_client, asset_pm, asset_dir
):
    """删除第二个「Alice」时项目里有「Alice (1)」（条目与历史）；之后它也被删，恢复时这个名字只在临时项目里被占。"""
    _create(asset_client, "Alice", "first")
    _with_sheet(asset_pm, asset_dir, "Alice", b"first")
    asset_client.delete(f"{CHARACTERS}/Alice")
    first = _record_of(asset_client, name="Alice")["id"]
    _create(asset_client, "Alice", "second")
    _with_sheet(asset_pm, asset_dir, "Alice", b"second")
    assert asset_client.post(f"{TRASH}/{first}/restore").json()["object"]["name"] == "Alice (1)"
    asset_client.delete(f"{CHARACTERS}/Alice")
    second = _record_of(asset_client, name="Alice")["id"]
    asset_client.delete(f"{CHARACTERS}/Alice (1)")
    _create(asset_client, "Alice", "third")

    restored = asset_client.post(f"{TRASH}/{second}/restore")

    assert restored.status_code == 200, restored.text
    landed = restored.json()["object"]["name"]
    assert _project(asset_dir)["characters"][landed]["description"] == "second"
    assert (asset_dir / f"characters/{landed}.png").read_bytes() == b"second"
    assert len(VersionManager(asset_dir).get_versions("characters", landed)["versions"]) == 2


@time_machine.travel("2026-12-01T00:00:00Z", tick=False)
def test_restore_skips_suffix_with_same_second_orphan_snapshot(asset_client, asset_pm, asset_dir):
    _create(asset_client, "Alice", "old")
    _with_sheet(asset_pm, asset_dir, "Alice", b"old")
    leftover = asset_dir / "characters" / "leftover.png"
    leftover.write_bytes(b"x")
    versions = VersionManager(asset_dir)
    versions.add_version("characters", "Alice (1)", "p", source_file=leftover)
    orphan = asset_dir / versions.get_versions("characters", "Alice (1)")["versions"][0]["file"]
    leftover.unlink()
    asset_client.delete(f"{CHARACTERS}/Alice")
    record = _record_of(asset_client, name="Alice")["id"]
    versions.detach_resources([("characters", "Alice (1)")])
    _create(asset_client, "Alice", "new")

    _with_sheet(asset_pm, asset_dir, "Alice", b"new")
    current = versions.get_versions("characters", "Alice")

    restored = asset_client.post(f"{TRASH}/{record}/restore")

    assert restored.status_code == 200, restored.text
    assert restored.json()["degraded"] is False
    assert orphan.read_bytes() == b"x"
    assert restored.json()["object"]["name"] == "Alice (2)"
    characters = _project(asset_dir)["characters"]
    assert characters["Alice"]["description"] == "new"
    assert (asset_dir / characters["Alice"]["character_sheet"]).read_bytes() == b"new"
    assert versions.get_versions("characters", "Alice") == current
    assert characters["Alice (2)"]["description"] == "old"
    assert (asset_dir / characters["Alice (2)"]["character_sheet"]).read_bytes() == b"old"
    history = versions.get_versions("characters", "Alice (2)")
    assert history["current_version"] == 2
    assert [(asset_dir / version["file"]).read_bytes() for version in history["versions"]] == [b"old-v1", b"old"]


def _deleted_with_sheet(asset_client, asset_pm, asset_dir) -> str:
    _create(asset_client, "阿岚")
    _with_sheet(asset_pm, asset_dir, "阿岚", b"sheet")
    asset_client.delete(f"{CHARACTERS}/阿岚")
    return _only_record(asset_client)["id"]


def _disk_full(*_args, **_kwargs):
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize(
    "failing_step",
    [
        (trash_restore, "_stage"),
        (trash_restore, "migrate_project_dir"),
        (asset_trash, "_read_project"),
        (trash_restore.Landing, "place"),
    ],
    ids=["staging", "migration", "take-rule", "placing"],
)
def test_an_io_error_keeps_the_record_for_a_retry(asset_client, asset_pm, asset_dir, monkeypatch, failing_step):
    """磁盘满等读写故障排除后重试就能按原结构恢复：哪一步出错都不降级、不消耗记录。"""
    record_id = _deleted_with_sheet(asset_client, asset_pm, asset_dir)

    with monkeypatch.context() as patched:
        patched.setattr(*failing_step, _disk_full)
        with TestClient(asset_client.app, raise_server_exceptions=False) as failing:
            assert failing.post(f"{TRASH}/{record_id}/restore").status_code == 500

    assert _only_record(asset_client)["has_snapshot"] is True
    assert "阿岚" not in _project(asset_dir).get("characters", {})
    restored = asset_client.post(f"{TRASH}/{record_id}/restore")
    assert restored.status_code == 200, restored.text
    assert restored.json()["degraded"] is False
    assert (asset_dir / "characters/阿岚.png").read_bytes() == b"sheet"


def test_a_missing_file_during_migration_still_degrades_to_restoring_the_files(
    asset_client, asset_pm, asset_dir, monkeypatch
):
    """记录里的文件缺失是永久状态，重试也不会成功：仍降级，至少把还在的文件加回。"""
    record_id = _deleted_with_sheet(asset_client, asset_pm, asset_dir)

    def missing(*_args, **_kwargs):
        raise FileNotFoundError(errno.ENOENT, "No such file or directory")

    monkeypatch.setattr(trash_restore, "migrate_project_dir", missing)
    restored = asset_client.post(f"{TRASH}/{record_id}/restore")

    assert restored.status_code == 200, restored.text
    assert restored.json()["degraded"] is True
    assert (asset_dir / "characters/阿岚.png").read_bytes() == b"sheet"


def test_owner_rename_keeps_derivative_snapshot_identity(asset_client, asset_pm, asset_dir):
    _create(asset_client, "阿岚")
    _with_derivative_sheet(asset_client, asset_dir)
    manager = VersionManager(asset_dir)
    prior = manager.get_versions("character_derivatives", "阿岚/战甲")["versions"][0]
    asset_pm.rename_asset("demo", "characters", "阿岚", "岚")
    moved = manager.get_versions("character_derivatives", "岚/战甲")["versions"][0]
    assert moved["content_version_id"] == prior["content_version_id"]
    assert (asset_dir / moved["file"]).read_bytes() == b"armor"
    assert not (asset_dir / prior["file"]).exists()


def test_scene_view_restores_uploaded_versions_after_owner_and_view_rename(asset_client, asset_pm, asset_dir):
    asset_pm.add_project_scene("demo", "客厅", "落地窗")
    project = "/api/v1/projects/demo"
    views = f"{project}/scenes/客厅/derivatives"
    created = asset_client.post(views, json={"name": "反打", "description": "朝门口看"})
    assert created.status_code == 200, created.text
    assert asset_client.patch(f"{views}/反打", json={"description": "从窗边朝门口看"}).status_code == 200
    first, second = solid_png_bytes((10, 20, 30)), solid_png_bytes((40, 50, 60))
    for data in (first, second):
        uploaded = asset_client.post(f"{views}/反打/upload", files={"file": ("view.png", data, "image/png")})
        assert uploaded.status_code == 200, uploaded.text
        assert uploaded.json()["path"] == "scenes/derivatives/客厅/反打.png"
    assert asset_client.post(f"{views}/反打/rename", json={"new_name": "窗边"}).status_code == 200
    asset_pm.rename_asset("demo", "scenes", "客厅", "大厅")
    views = f"{project}/scenes/大厅/derivatives"
    relative = "scenes/derivatives/大厅/窗边.png"
    view = asset_client.get(views).json()["derivatives"]["窗边"]
    assert (view["description"], view["scene_sheet"], view["artifact_status"]) == (
        "从窗边朝门口看",
        relative,
        "current",
    )
    history = f"{project}/versions/scene-derivative/大厅/窗边"
    assert asset_client.get(history).json()["current_version"] == 2
    assert asset_client.post(f"{history}/restore/1").status_code == 200
    assert (asset_dir / relative).read_bytes() == first
    assert asset_client.delete(f"{views}/窗边").status_code == 200
    record = _only_record(asset_client)
    assert record["object"] == {"kind": "asset_derivative", "asset_type": "scene", "owner": "大厅", "name": "窗边"}
    assert not (asset_dir / relative).exists()
    assert asset_client.post(f"{TRASH}/{record['id']}/restore").status_code == 200
    assert asset_client.get(views).json()["derivatives"]["窗边"]["scene_sheet"] == relative
    assert asset_client.post(f"{history}/restore/2").status_code == 200
    assert (asset_dir / relative).read_bytes() == second


def test_character_view_moves_with_look_and_history(asset_client, asset_pm, asset_dir):
    from lib.artifacts.artifact_activation import register_current_resource_artifact
    from lib.artifacts.artifact_manifest import ProjectArtifactManifestAdapter
    from lib.project.asset_views import AssetViewTarget

    _create(asset_client, "甲")
    _create(asset_client, "乙")
    assert (
        asset_client.post(f"{CHARACTERS}/甲/derivatives", json={"name": "closeup", "description": "蓝衣"}).status_code
        == 200
    )
    view = AssetViewTarget("character", "甲", "closeup", "side")
    path = asset_dir / view.path
    path.parent.mkdir(parents=True)
    path.write_bytes(b"side")
    VersionManager(asset_dir).add_version(view.resource_type, view.resource_id, "side", source_file=path)
    asset_pm.update_asset_entry(
        "character", "demo", "甲", lambda row: row["derivatives"]["closeup"].update(views={"side": view.path})
    )
    register_current_resource_artifact(
        asset_dir, resource_type=view.resource_type, resource_id=view.resource_id, artifact_path=view.path
    )
    asset_pm.rename_asset_derivative("character", "demo", "甲", "closeup", "base")
    asset_pm.rename_asset("demo", "characters", "甲", "丙")
    merged = asset_client.post(f"{CHARACTERS}/丙/merge", json={"target": "乙"})
    assert merged.status_code == 200, merged.text
    moved = AssetViewTarget("character", "乙", "base", "side")
    assert not path.exists()
    assert (asset_dir / moved.path).read_bytes() == b"side"
    assert asset_client.delete(f"{CHARACTERS}/乙").status_code == 200
    assert not (asset_dir / moved.path).exists()
    record = _record_of(asset_client, name="乙")
    response = asset_client.post(f"{TRASH}/{record['id']}/restore")
    assert response.status_code == 200, response.text
    assert (asset_dir / moved.path).read_bytes() == b"side"
    assert VersionManager(asset_dir).get_versions(moved.resource_type, moved.resource_id)
    assert ProjectArtifactManifestAdapter(asset_dir).get_entry(moved.artifact_key)
