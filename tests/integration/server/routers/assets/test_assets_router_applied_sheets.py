"""从全局资产库应用到项目的资产图即成品：清单按图本身认领，时效不随描述与画风变化。"""

import asyncio
import unicodedata

import pytest
from fastapi.testclient import TestClient

from lib.artifacts.artifact_manifest import ArtifactStatus, ProjectArtifactManifestAdapter
from lib.artifacts.version_manager import VersionManager
from lib.project.asset_derivatives import (
    DerivativeSheetTarget,
    derivative_artifact_key,
    derivative_sheet_relative_path,
)
from lib.project.asset_types import DERIVATIVES_FIELD
from lib.project.project_manager import ProjectManager
from lib.project.resource_paths import CHARACTER_DERIVATIVE_RESOURCE_TYPE
from server.services.currency.upload_finalize import (
    commit_manual_derivative_upload,
    stage_uploaded_bytes,
)
from tests.factories import read_version_history
from tests.fakes import use_project_manager
from tests.integration.server.asset_library_support import (
    character_sheet_statuses,
)
from tests.integration.server.derivative_sheet_support import solid_png_bytes


@pytest.fixture
def library(assets_env) -> tuple[TestClient, ProjectManager]:
    """资产库路由客户端，与已建好的目标项目 demo。"""

    pm = assets_env["pm"]
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    return assets_env["client"], pm


def _apply(client: TestClient, asset_id: str, *, policy: str = "skip") -> list[dict]:
    response = client.post(
        "/api/v1/assets/apply-to-project",
        json={"asset_ids": [asset_id], "target_project": "demo", "conflict_policy": policy},
    )
    assert response.status_code == 200, response.text
    return response.json()["succeeded"]


def _restyle(project: dict) -> None:
    project["style"] = "Photographic"
    project["style_description"] = "胶片颗粒"


def _rewrite_descriptions(entry: dict) -> None:
    entry["description"] = "黑发老者"
    for derivative in entry[DERIVATIVES_FIELD].values():
        derivative["description"] = "改写后的衍生"


def test_overwrite_onto_an_nfd_key_records_the_history_under_the_existing_key(library):
    client, pm = library
    owner_nfc, owner_nfd = unicodedata.normalize("NFC", "Café"), unicodedata.normalize("NFD", "Café")
    derivative_nfc, derivative_nfd = unicodedata.normalize("NFC", "Robé"), unicodedata.normalize("NFD", "Robé")
    pm.create_project("source")
    pm.create_project_metadata("source", "Source", "Anime", "narration")
    pm.add_character("source", owner_nfc, "白衣少年")
    pm.install_asset_sheet_bytes(
        "character", "source", owner_nfc, f"characters/{owner_nfc}.png", solid_png_bytes((30, 30, 30))
    )
    relative = derivative_sheet_relative_path("character", owner_nfc, derivative_nfc)
    (pm.get_project_path("source") / relative).parent.mkdir(parents=True, exist_ok=True)
    (pm.get_project_path("source") / relative).write_bytes(solid_png_bytes((120, 0, 0)))
    pm.update_asset_entry(
        "character",
        "source",
        owner_nfc,
        lambda entry: entry.__setitem__(
            DERIVATIVES_FIELD, {derivative_nfc: {"description": "黑甲", "character_sheet": relative}}
        ),
    )
    stored = client.post(
        "/api/v1/assets/from-project",
        json={"project_name": "source", "resource_type": "character", "resource_id": owner_nfc},
    )
    assert stored.status_code == 200, stored.text

    def _seed_nfd(project: dict) -> None:
        project["characters"][owner_nfd] = {
            "description": "项目里的",
            DERIVATIVES_FIELD: {derivative_nfd: {"description": "旧甲", "character_sheet": ""}},
        }

    pm.update_project("demo", _seed_nfd)

    _apply(client, stored.json()["asset"]["id"], policy="overwrite")

    history = read_version_history(pm.get_project_path("demo"))
    assert list(history["characters"]) == [owner_nfd]
    assert list(history[CHARACTER_DERIVATIVE_RESOURCE_TYPE]) == [f"{owner_nfd}/{derivative_nfd}"]
    pm.update_asset_entry("character", "demo", owner_nfd, _rewrite_descriptions)
    pm.update_project("demo", _restyle)
    assert character_sheet_statuses(pm, "demo", owner_nfd) == {
        owner_nfd: ArtifactStatus.CURRENT,
        derivative_nfd: ArtifactStatus.CURRENT,
    }


def test_overwrite_folds_a_case_only_derivative_into_the_existing_one(library):
    client, pm = library
    pm.create_project("source")
    pm.create_project_metadata("source", "Source", "Anime", "narration")
    pm.add_character("source", "王", "白衣少年")
    library_sheet = solid_png_bytes((0, 0, 160))
    relative = derivative_sheet_relative_path("character", "王", "Coat")
    (pm.get_project_path("source") / relative).parent.mkdir(parents=True, exist_ok=True)
    (pm.get_project_path("source") / relative).write_bytes(library_sheet)
    pm.update_asset_entry(
        "character",
        "source",
        "王",
        lambda entry: entry.__setitem__(
            DERIVATIVES_FIELD, {"Coat": {"description": "新大衣", "character_sheet": relative}}
        ),
    )
    stored = client.post(
        "/api/v1/assets/from-project",
        json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
    )
    assert stored.status_code == 200, stored.text
    pm.add_character("demo", "王", "项目里的")
    pm.update_asset_entry(
        "character",
        "demo",
        "王",
        lambda entry: entry.__setitem__(DERIVATIVES_FIELD, {"coat": {"description": "旧大衣", "character_sheet": ""}}),
    )

    _apply(client, stored.json()["asset"]["id"], policy="overwrite")

    project_dir = pm.get_project_path("demo")
    existing = derivative_sheet_relative_path("character", "王", "coat")
    assert pm.load_project("demo")["characters"]["王"][DERIVATIVES_FIELD] == {
        "coat": {"description": "新大衣", "character_sheet": existing}
    }
    assert (project_dir / existing).read_bytes() == library_sheet
    assert sorted(path.name for path in (project_dir / existing).parent.iterdir()) == ["coat.png"]
    history = read_version_history(project_dir)
    assert list(history[CHARACTER_DERIVATIVE_RESOURCE_TYPE]) == ["王/coat"]
    entry = ProjectArtifactManifestAdapter(project_dir).get_entry(derivative_artifact_key("character", "王", "coat"))
    assert entry is not None
    assert entry.artifact_path == existing
    assert (
        ProjectArtifactManifestAdapter(project_dir).get_entry(derivative_artifact_key("character", "王", "Coat"))
        is None
    )


def test_case_only_derivatives_from_the_library_land_as_one(library):
    client, pm = library
    pm.create_project("source")
    pm.create_project_metadata("source", "Source", "Anime", "narration")
    pm.add_character("source", "王", "白衣少年")
    table = {}
    for name, description, color in (("Coat", "蓝大衣", (0, 0, 160)), ("coat", "绿大衣", (0, 160, 0))):
        relative = derivative_sheet_relative_path("character", "王", name)
        (pm.get_project_path("source") / relative).parent.mkdir(parents=True, exist_ok=True)
        (pm.get_project_path("source") / relative).write_bytes(solid_png_bytes(color))
        table[name] = {"description": description, "character_sheet": relative}
    pm.update_asset_entry("character", "source", "王", lambda entry: entry.__setitem__(DERIVATIVES_FIELD, table))
    stored = client.post(
        "/api/v1/assets/from-project",
        json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
    )
    assert stored.status_code == 200, stored.text
    assert sorted(item["name"] for item in stored.json()["asset"]["derivatives"]) == ["Coat", "coat"]

    _apply(client, stored.json()["asset"]["id"])

    project_dir = pm.get_project_path("demo")
    landed = derivative_sheet_relative_path("character", "王", "Coat")
    assert pm.load_project("demo")["characters"]["王"][DERIVATIVES_FIELD] == {
        "Coat": {"description": "绿大衣", "character_sheet": landed}
    }
    assert (project_dir / landed).read_bytes() == solid_png_bytes((0, 160, 0))
    history = read_version_history(project_dir)
    assert list(history[CHARACTER_DERIVATIVE_RESOURCE_TYPE]) == ["王/Coat"]


def test_an_uploaded_derivative_sheet_round_trips_through_the_library_as_finished_content(library, monkeypatch):
    """项目里上传的衍生资产图存入资产库时带上上传的字节，再应用到项目仍按图本身登记。"""
    client, pm = library
    pm.create_project("source")
    pm.create_project_metadata("source", "Source", "Anime", "narration")
    pm.add_character("source", "王", "白衣少年")
    pm.install_asset_sheet_bytes("character", "source", "王", "characters/王.png", solid_png_bytes((30, 30, 30)))
    pm.update_asset_entry(
        "character",
        "source",
        "王",
        lambda entry: entry.__setitem__(DERIVATIVES_FIELD, {"战斗装": {"description": "黑甲", "character_sheet": ""}}),
    )
    source_dir = pm.get_project_path("source")
    target = DerivativeSheetTarget("character", owner_key="王", derivative_key="战斗装")
    uploaded = solid_png_bytes((200, 120, 10))
    use_project_manager(monkeypatch, pm)
    asyncio.run(
        commit_manual_derivative_upload(
            project_name="source",
            target=target,
            staged_image=stage_uploaded_bytes(uploaded, source_dir / target.sheet_path),
            current_image=source_dir / target.sheet_path,
            versions=VersionManager(source_dir),
            original_filename="armor.png",
        )
    )
    response = client.post(
        "/api/v1/assets/from-project",
        json={"project_name": "source", "resource_type": "character", "resource_id": "王"},
    )
    assert response.status_code == 200, response.text

    _apply(client, response.json()["asset"]["id"])

    project_dir = pm.get_project_path("demo")
    assert (project_dir / target.sheet_path).read_bytes() == uploaded
    statuses = {"王": ArtifactStatus.CURRENT, "战斗装": ArtifactStatus.CURRENT}
    assert character_sheet_statuses(pm, "demo", "王") == statuses
    pm.update_asset_entry("character", "demo", "王", _rewrite_descriptions)
    assert character_sheet_statuses(pm, "demo", "王") == statuses


def test_global_library_round_trip_keeps_scene_view_bytes_and_history(library):
    client, pm = library
    pm.create_project("source")
    pm.create_project_metadata("source", "Source", "Anime", "narration")
    pm.add_project_scene("source", "客厅", "落地窗")
    relative = "scenes/derivatives/客厅/反打.png"
    data = solid_png_bytes((70, 80, 90))
    path = pm.get_project_path("source") / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    pm.update_asset_entry(
        "scene",
        "source",
        "客厅",
        lambda row: row.update(derivatives={"反打": {"description": "望向门口", "scene_sheet": relative}}),
    )
    stored = client.post(
        "/api/v1/assets/from-project", json={"project_name": "source", "resource_type": "scene", "resource_id": "客厅"}
    )
    assert stored.status_code == 200, stored.text
    assert _apply(client, stored.json()["asset"]["id"])
    directory = pm.get_project_path("demo")
    assert (directory / relative).read_bytes() == data
    assert pm.load_project("demo")["scenes"]["客厅"]["derivatives"]["反打"] == {
        "description": "望向门口",
        "scene_sheet": relative,
    }
    assert VersionManager(directory).has_versions("scene_derivatives", "客厅/反打")
