"""带上传版本记录的资产图与衍生资产图：迁移补录与各种归档导入得出同一时效结论，无上传记录的存量结论不变。"""

import asyncio
import json
import shutil
import zipfile
from pathlib import Path

import pytest

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, activate_artifact_target_state
from lib.artifacts.artifact_manifest import MANIFEST_FILENAME, ArtifactKey
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.project.asset_derivatives import (
    DerivativeSheetTarget,
    derivative_artifact_key,
    derivative_sheet_relative_path,
)
from lib.project.asset_types import ASSET_SPECS
from lib.project.project_manager import ProjectManager
from server.services.currency.upload_finalize import (
    commit_manual_derivative_upload,
    install_manual_asset_sheet_upload,
    stage_uploaded_bytes,
)
from server.services.project.project_archive import ProjectArchiveService
from tests.factories import read_version_history
from tests.fakes import use_project_manager
from tests.integration.server.derivative_sheet_support import (
    run_derivative_generation,
    seed_derivative_project,
    solid_png_bytes,
    write_two_tone_png,
)
from tests.integration.server.services.project.archive_support import rewrite_archive_manifest, round_trip_sheets

pytestmark = pytest.mark.usefixtures("bound_db_factory")

_EXPECTED = {"Alice": "current", "Bob": "current", "Carol": "current", "Dave": "current", "Eve": "missing"}

_ADD_ASSET = {
    "character": ProjectManager.add_character,
    "scene": ProjectManager.add_project_scene,
    "prop": ProjectManager.add_prop,
    "product": ProjectManager.add_product,
}


def _statuses(project_dir: Path, names) -> dict[str, str]:
    resolver = ArtifactCurrencyResolver(project_dir)
    return {
        name: resolver.compare(
            ArtifactKey.asset_sheet("character", name), artifact_path=f"characters/{name}.png"
        ).status.value
        for name in names
    }


def _backfilled_project(pm: ProjectManager) -> Path:
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    project_dir = pm.get_project_path("demo")
    pm.add_character("demo", "Bob", "银发少女")
    pm.add_character("demo", "Carol", "存量角色")
    pm.add_character("demo", "Alice", "")
    pm.add_character("demo", "Dave", "")
    pm.add_character("demo", "Eve", "")
    uploads = [("Bob", (10, 200, 10)), ("Alice", (200, 10, 10))]
    unrecorded = [("Carol", (10, 10, 200)), ("Dave", (90, 90, 90))]
    for name, color in uploads:
        install_manual_asset_sheet_upload(
            project_manager=pm,
            project_name="demo",
            asset_type="character",
            name=name,
            sheet_path=f"characters/{name}.png",
            content=solid_png_bytes(color),
            original_filename=f"{name}.png",
        )
    for name, color in unrecorded:
        (project_dir / "characters" / f"{name}.png").write_bytes(solid_png_bytes(color))

    def _unrecorded(project: dict) -> None:
        for name, _color in unrecorded:
            project["characters"][name]["character_sheet"] = f"characters/{name}.png"
        project["characters"]["Bob"]["description"] = "黑发少年"

    pm.update_project("demo", _unrecorded)
    (project_dir / MANIFEST_FILENAME).unlink()
    activate_artifact_target_state(project_dir, bump_schema=False)
    return project_dir


def test_backfill_claims_uploaded_sheets_by_the_upload_and_leaves_unrecorded_sheets_unchanged(tmp_path):
    project_dir = _backfilled_project(ProjectManager(tmp_path / "projects"))

    assert _statuses(project_dir, _EXPECTED) == _EXPECTED


@pytest.mark.parametrize(
    ("scope", "envelope"),
    [("current", True), ("full", False)],
)
def test_archive_import_reaches_the_backfill_conclusion(tmp_path, scope, envelope):
    pm = ProjectManager(tmp_path / "projects")
    _backfilled_project(pm)

    round_trip_sheets(pm, tmp_path, scope=scope, envelope=envelope)

    imported_dir = pm.get_project_path("demo")
    assert _statuses(imported_dir, _EXPECTED) == _EXPECTED

    def _edit(project: dict) -> None:
        project["characters"]["Bob"]["description"] = "白发老者"
        project["characters"]["Carol"]["description"] = "改写后的角色"
        project["style_description"] = "胶片颗粒"

    pm.update_project("demo", _edit)
    assert _statuses(imported_dir, _EXPECTED) == {**_EXPECTED, "Carol": "stale", "Dave": "stale"}


def test_envelope_without_a_claim_for_a_gapped_sheet_backfills_it_and_keeps_the_other_claims(tmp_path):
    """较早导出的归档没有为空描述的 Dave 留 claim：导入按生成缺口补录口径登记它，其余 claim 原样恢复。"""
    pm = ProjectManager(tmp_path / "projects")
    project_dir = _backfilled_project(pm)
    archive_path, _ = ProjectArchiveService(pm).export_project("demo", scope="full")
    dave = ArtifactKey.asset_sheet("character", "Dave").encode()
    older = tmp_path / "older.zip"
    rewrite_archive_manifest(archive_path, older, lambda envelope: envelope["artifact_manifest"]["entries"].pop(dave))
    source_entries = json.loads((project_dir / MANIFEST_FILENAME).read_text(encoding="utf-8"))["entries"]
    shutil.rmtree(project_dir)

    ProjectArchiveService(pm).import_project_archive(older, uploaded_filename="demo.zip")

    imported_dir = pm.get_project_path("demo")
    imported_entries = json.loads((imported_dir / MANIFEST_FILENAME).read_text(encoding="utf-8"))["entries"]
    assert imported_entries == source_entries
    assert _statuses(imported_dir, _EXPECTED) == _EXPECTED


@pytest.mark.parametrize("asset_type", sorted(ASSET_SPECS))
def test_current_package_carries_only_the_selected_upload_and_keeps_the_source_conclusion(tmp_path, asset_type):
    spec = ASSET_SPECS[asset_type]
    sheet_path = f"{spec.subdir}/Hero.png"
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    _ADD_ASSET[asset_type](pm, "demo", "Hero", "银发少女")
    project_dir = pm.get_project_path("demo")
    (project_dir / sheet_path).parent.mkdir(parents=True, exist_ok=True)
    (project_dir / sheet_path).write_bytes(solid_png_bytes((90, 90, 90)))
    VersionManager(project_dir).add_version(spec.bucket_key, "Hero", "生成", source_file=project_dir / sheet_path)
    install_manual_asset_sheet_upload(
        project_manager=pm,
        project_name="demo",
        asset_type=asset_type,
        name="Hero",
        sheet_path=sheet_path,
        content=solid_png_bytes((10, 200, 10)),
        original_filename="hero.png",
    )
    pm.update_asset_entry(asset_type, "demo", "Hero", lambda entry: entry.update(description="黑发少年"))
    key = ArtifactKey.asset_sheet(asset_type, "Hero")
    source_status = ArtifactCurrencyResolver(project_dir).compare(key, artifact_path=sheet_path).status.value
    history = read_version_history(project_dir)
    [upload] = [
        record
        for record in history[spec.bucket_key]["Hero"]["versions"]
        if record.get("source") == MANUAL_UPLOAD_VERSION_SOURCE
    ]
    service = ProjectArchiveService(pm)

    archive_path, _ = service.export_project("demo", scope="current")

    with zipfile.ZipFile(archive_path) as archive:
        packed = {name for name in archive.namelist() if name.startswith(f"demo/versions/{spec.bucket_key}/")}
        payload = json.loads(archive.read("demo/versions/versions.json"))
    assert packed == {f"demo/versions/{spec.bucket_key}/", f"demo/{upload['file']}"}
    assert payload[spec.bucket_key] == {
        "Hero": {
            "current_version": upload["version"],
            "manual_selection_at": history[spec.bucket_key]["Hero"]["manual_selection_at"],
            "versions": [upload],
        }
    }

    shutil.rmtree(project_dir)
    service.import_project_archive(archive_path, uploaded_filename="demo.zip")
    imported_dir = pm.get_project_path("demo")
    resolver = ArtifactCurrencyResolver(imported_dir)
    assert resolver.compare(key, artifact_path=sheet_path).status.value == source_status == "current"
    pm.update_asset_entry(asset_type, "demo", "Hero", lambda entry: entry.update(description="白发老者"))
    assert ArtifactCurrencyResolver(imported_dir).compare(key, artifact_path=sheet_path).status.value == "current"


def _upload_derivative_sheet(project_dir: Path, content: bytes, asset_type: str) -> None:
    target = DerivativeSheetTarget(asset_type, owner_key="阿岚", derivative_key="战斗装")
    current_image = project_dir / target.sheet_path
    upload = commit_manual_derivative_upload(
        project_name="demo",
        target=target,
        staged_image=stage_uploaded_bytes(content, current_image),
        current_image=current_image,
        versions=VersionManager(project_dir),
        original_filename="armor.png",
    )
    asyncio.run(upload)


@pytest.mark.parametrize(
    ("scope", "envelope", "asset_type"),
    [
        ("full", True, "character"),
        ("full", False, "scene"),
        ("current", True, "scene"),
        ("current", False, "character"),
    ],
)
def test_uploaded_derivative_sheet_survives_archive_round_trip_as_finished_content(
    tmp_path, monkeypatch, scope, envelope, asset_type
):
    pm, project_dir = seed_derivative_project(tmp_path, asset_type=asset_type)
    run_derivative_generation(pm, project_dir, monkeypatch, asset_type=asset_type)
    use_project_manager(monkeypatch, pm)
    uploaded = solid_png_bytes((200, 120, 10))
    _upload_derivative_sheet(project_dir, uploaded, asset_type)
    key = derivative_artifact_key(asset_type, "阿岚", "战斗装")
    sheet_path = derivative_sheet_relative_path(asset_type, "阿岚", "战斗装")

    round_trip_sheets(pm, tmp_path, scope=scope, envelope=envelope)

    imported_dir = pm.get_project_path("demo")
    assert (imported_dir / sheet_path).read_bytes() == uploaded
    assert ArtifactCurrencyResolver(imported_dir).compare(key, artifact_path=sheet_path).status.value == "current"
    write_two_tone_png(imported_dir / f"{asset_type}s/阿岚.png", left=(10, 10, 10), right=(240, 240, 240))
    pm.update_asset_entry(
        asset_type, "demo", "阿岚", lambda entry: entry["derivatives"]["战斗装"].update(description="银色轻甲")
    )
    assert ArtifactCurrencyResolver(imported_dir).compare(key, artifact_path=sheet_path).status.value == "current"


@pytest.mark.parametrize("scope", ["full", "current"])
def test_view_round_trip_and_primary_currency(tmp_path, scope):
    from lib.artifacts.artifact_activation import register_current_resource_artifact
    from lib.project.asset_views import AssetViewTarget
    from server.services.currency.asset_regeneration_impact import asset_regeneration_impact

    pm = ProjectManager(tmp_path / "projects")
    root = _backfilled_project(pm)
    view = AssetViewTarget("character", "Bob", None, "side")
    path = root / view.path
    path.parent.mkdir(parents=True)
    data = solid_png_bytes((0, 60, 100))
    path.write_bytes(data)
    VersionManager(root).add_version(view.resource_type, view.resource_id, "side", source_file=path)
    pm.update_asset_entry("character", "demo", "Bob", lambda row: row.update(views={"side": view.path}))
    assert register_current_resource_artifact(root, resource_type=view.resource_type, resource_id=view.resource_id)
    round_trip_sheets(pm, tmp_path, scope=scope, envelope=True)
    assert path.read_bytes() == data
    assert VersionManager(root).has_versions(view.resource_type, view.resource_id)
    assert asset_regeneration_impact(pm, "demo", "character", "Bob").views == 1
    (root / "characters/Bob.png").write_bytes(solid_png_bytes((200, 3, 70)))
    assert ArtifactCurrencyResolver(root).compare(view.artifact_key, artifact_path=view.path).status.value == "stale"


def test_legacy_character_canvas_does_not_hide_description_changes(tmp_path):
    from dataclasses import replace

    from lib.artifacts.artifact_activation import register_current_resource_artifact
    from lib.artifacts.generation_input import asset_sheet_input, project_input_observation

    pm = ProjectManager(tmp_path / "projects")
    root = _backfilled_project(pm)
    assembled = asset_sheet_input(
        pm.load_project("demo"), asset_type="character", name="Carol", observation=project_input_observation(root)
    )
    legacy = replace(assembled, canvas_ratio="16:9").expected_basis()
    register_current_resource_artifact(root, resource_type="characters", resource_id="Carol", basis=legacy)
    assert _statuses(root, ["Carol"]) == {"Carol": "current"}
    pm.update_asset_entry("character", "demo", "Carol", lambda row: row.update(description="new"))
    assert _statuses(root, ["Carol"]) == {"Carol": "stale"}
