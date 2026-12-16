"""导演台按分镜身份归属；应用后的快照只读，可随项目离线搬迁。"""

import asyncio
import copy
import hashlib
import io
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from lib.director.composition import composition_image_path, composition_scene_path
from lib.director.scene import DirectorScene
from lib.director.store import DirectorStore
from lib.episode.episode_deletion import delete_episode, episode_deletion_impact
from lib.infra.json_io import atomic_write_json
from lib.material.project_media import commit_unversioned_media_bytes, get_unversioned_media_locator
from lib.project import project_trash
from lib.project.asset_merge import AssetMergeRejectedError
from lib.project.project_manager import ProjectManager, bind_project_manager
from lib.project.reference_index import FileOwner, FileRole, ReferenceIndex
from lib.project.trash_restore import restore_structural
from server.services.director.compositions import applied
from server.services.director.scenes import SaveDraft, Shot, read_state, save_draft
from server.services.project.project_archive import ProjectArchiveService
from tests.integration.server.routers.episodes.test_director import SCENE, make_project
from tests.integration.server.routers.projects import test_project_archive_remote_materials as remote
from tests.integration.server.services.director.test_compositions import png

SHOT = Shot("demo", 1, "E1S01")
DRAFT = "director/drafts/1/E1S01.json"


@pytest.fixture
def pm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ProjectManager]:
    monkeypatch.setenv("ARCREEL_DIRECTOR_ENABLED", "1")
    manager = ProjectManager(tmp_path / "projects")
    make_project(manager)
    with manager.locked_script("demo", SHOT.filename) as script:
        first = script["segments"][0]
        first["generated_assets"] = {}
        script["segments"].append({**first, "segment_id": "E1S02", "characters_in_segment": []})
    with bind_project_manager(manager):
        yield manager


def _apply(pm: ProjectManager, *, second: str = "顾辰") -> dict:
    raw = copy.deepcopy(SCENE)
    raw["objects"][1]["asset"]["name"] = second
    scene = DirectorScene.model_validate(raw)
    current = read_state(SHOT)
    saved = save_draft(SHOT, SaveDraft(binding_token=current.binding_token, expected_revision=0, scene=scene))
    root = pm.get_project_path("demo")
    store = DirectorStore(root, 1, "E1S01")
    image = png()
    digest = hashlib.sha256(image).hexdigest()
    ref = {
        "schema_version": 1,
        "camera_id": "wide",
        "aspect_ratio": "16:9",
        "scene_digest": saved.scene_digest,
        "image_digest": digest,
        "mapping": [{"object_id": a["id"], "proxy": a["proxy"], "name": a["asset"]["name"]} for a in raw["objects"]],
    }
    with pm.locked_project_script_snapshot("demo", SHOT.filename) as (_, script):
        store.publish_snapshot(scene)
        commit_unversioned_media_bytes(root, composition_image_path(digest), image)
        pm.commit_composition_locked("demo", SHOT.filename, script, script["segments"][0], ref)
    return ref


def test_reference_index_protects_draft_binding_and_applied_content(pm: ProjectManager):
    root = pm.get_project_path("demo")
    DirectorStore(root, 1, "E1S01").invalidate()
    ref = _apply(pm)
    index = ReferenceIndex.build(root)
    owner = FileOwner("segment", id="E1S01", episode=1)
    for path in (DRAFT, "director/bindings/1/E1S01"):
        assert index.role_of(path) == FileRole.STRUCTURE
        assert index.reference_of(path).owner == owner
    for path in (composition_image_path(ref["image_digest"]), composition_scene_path(ref["scene_digest"])):
        assert index.role_of(path) == FileRole.REFERENCED
        assert index.reference_of(path).owner == owner
    assert index.role_of("director/snapshots/unrelated.png") == FileRole.UNREFERENCED


@pytest.mark.parametrize("scope", ["full", "current"])
def test_offline_archive_renamed_import_keeps_bound_draft_and_snapshots(pm: ProjectManager, scope: str):
    ref = _apply(pm)
    root = pm.get_project_path("demo")
    old = composition_image_path(hashlib.sha256(png(color="red")).hexdigest())
    commit_unversioned_media_bytes(root, old, png(color="red"))
    service = ProjectArchiveService(pm)
    archive, _ = service.export_project("demo", scope=scope)
    try:
        with zipfile.ZipFile(archive) as z:
            assert f"demo/{DRAFT}" in z.namelist()
            assert (f"demo/{old}" in z.namelist()) == (scope == "full")
        imported = service.import_project_archive(archive, conflict_policy="rename", confirm_report=True)
    finally:
        archive.unlink()
    target = pm.get_project_path(imported.project_name)
    shot = Shot(imported.project_name, 1, "E1S01")
    state = read_state(shot)
    assert state.scene is not None
    assert state.scene_digest == ref["scene_digest"]
    assert state.applied
    assert state.applied.model_dump() == ref
    assert DirectorStore(target, 1, "E1S01").read_snapshot(ref["scene_digest"]) == state.scene
    image = composition_image_path(ref["image_digest"])
    assert (target / image).read_bytes() == png()
    locator = get_unversioned_media_locator(target, image)
    assert locator
    assert locator.digest == ref["image_digest"]
    assert locator.stored is None
    assert (
        save_draft(shot, SaveDraft(binding_token=state.binding_token, expected_revision=1, scene=state.scene)).revision
        == 2
    )


@pytest.mark.parametrize("scope", ["full", "current"])
async def test_archive_roundtrip_via_object_storage_after_cache_eviction(
    pm: ProjectManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_db_factory,
    scope: str,
):
    remote._memory_tos(monkeypatch)
    ref = await asyncio.to_thread(_apply, pm)
    relative = composition_image_path(ref["image_digest"])
    archive, _ = await asyncio.to_thread(ProjectArchiveService(pm).export_project, "demo", scope=scope)
    try:
        with remote._serving(monkeypatch, tmp_path / "remote", file_db_factory) as target:
            await remote._use_storage(
                file_db_factory, "object_storage", remote._connection(remote.TARGET_BUCKET, remote.TARGET_SK)
            )
            response = remote._import(target.api, archive.read_bytes())
            assert response.status_code == 200, response.text
            root = target.projects.get_project_path("demo")
            locator = get_unversioned_media_locator(root, relative)
            assert locator
            assert locator.stored
            assert remote._cleanup(target.api) == 1
            assert not (root / relative).exists()
            exported = remote._export(target.api, scope)
            assert exported.status_code == 200, exported.text
            with zipfile.ZipFile(io.BytesIO(exported.content)) as package:
                assert package.read(f"demo/{relative}") == png()
                assert f"demo/{DRAFT}" in package.namelist()
    finally:
        archive.unlink()


def test_stale_draft_is_not_migrated_by_rename_or_revived_on_import(pm: ProjectManager):
    _apply(pm)
    root = pm.get_project_path("demo")
    original = (root / DRAFT).read_bytes()
    script = pm.load_script("demo", SHOT.filename)
    first = script["segments"].pop(0)
    pm.save_script("demo", script, SHOT.filename)
    first.pop("composition_ref")
    script["segments"].append(first)
    pm.save_script("demo", script, SHOT.filename)
    pm.rename_asset("demo", "characters", "顾辰", "顾一")
    assert (root / DRAFT).read_bytes() == original
    service = ProjectArchiveService(pm)
    archive, _ = service.export_project("demo")
    try:
        result = service.import_project_archive(archive, conflict_policy="rename", confirm_report=True)
    finally:
        archive.unlink()
    assert read_state(Shot(result.project_name, 1, "E1S01")).scene is None


def test_cascade_renames_draft_and_mapping_not_snapshot(pm: ProjectManager):
    ref = _apply(pm, second="顾辰/É")
    root = pm.get_project_path("demo")
    path = root / composition_scene_path(ref["scene_digest"])
    original = path.read_bytes()
    preview = pm.rename_asset("demo", "characters", "顾辰", "顾一", dry_run=True)
    assert preview.references == pm.preview_asset_deletion("demo", "characters", "顾辰").references == 4
    assert read_state(SHOT).revision == 1
    pm.rename_asset("demo", "characters", "顾辰", "顾一")
    pm.rename_asset_derivative("character", "demo", "顾一", "É", "夏装")
    state = read_state(SHOT)
    assert state.scene
    assert state.scene.objects[1].asset
    assert state.scene.objects[1].asset.name == "顾一/夏装"
    assert state.revision == 3
    assert state.invalid_assets == []
    assert state.applied
    assert state.applied.mapping[1].name == "顾一/夏装"
    assert state.applied.scene_digest == ref["scene_digest"]
    snapshot = applied(SHOT)
    assert snapshot
    assert snapshot[0] == state.scene
    assert path.read_bytes() == original


def test_rename_when_legacy_script_gets_first_creation_timestamp(pm: ProjectManager):
    script = pm.load_script("demo", SHOT.filename)
    script["metadata"].pop("created_at")
    atomic_write_json(pm.get_project_path("demo") / "scripts" / SHOT.filename, script)
    save_draft(
        SHOT,
        SaveDraft(
            binding_token=read_state(SHOT).binding_token, expected_revision=0, scene=DirectorScene.model_validate(SCENE)
        ),
    )
    pm.rename_asset("demo", "characters", "林晚", "小林")
    state = read_state(SHOT)
    assert state.revision == 2
    assert state.scene
    assert state.scene.objects[0].asset
    assert state.scene.objects[0].asset.name == "小林"


@pytest.mark.parametrize("as_derivative", [True, False])
@pytest.mark.parametrize("draft_only", [True, False])
def test_merge_requires_review_if_proxies_would_collide(
    pm: ProjectManager,
    as_derivative: bool,
    draft_only: bool,
):
    _apply(pm)
    if draft_only:
        with pm.locked_project_script_snapshot("demo", SHOT.filename) as (_, script):
            pm.commit_composition_locked("demo", SHOT.filename, script, script["segments"][0], None)
    before = read_state(SHOT)
    for preview in (True, False):
        with pytest.raises(AssetMergeRejectedError, match="E1S01"):
            pm.merge_asset("demo", "characters", "林晚", "顾辰", as_derivative=as_derivative, dry_run=preview)
    assert read_state(SHOT) == before
    assert "林晚" in pm.load_project("demo")["characters"]


def test_merge_unambiguous_actor_to_derivative(pm: ProjectManager):
    _apply(pm)
    pm.update_project("demo", lambda p: p["characters"].update(小林={"description": "青年"}))
    report = pm.merge_asset("demo", "characters", "林晚", "小林", as_derivative=True)
    assert report.episodes[0].draft == 1
    state = read_state(SHOT)
    assert state.applied
    assert state.applied.mapping[0].name == "小林/林晚"
    assert state.scene
    assert state.scene.objects[0].asset
    assert state.scene.objects[0].asset.name == "小林/林晚"


def test_reorder_remove_recreate_and_explicit_restore(pm: ProjectManager):
    ref = _apply(pm)
    root = pm.get_project_path("demo")
    before = read_state(SHOT)
    script = pm.load_script("demo", SHOT.filename)
    script["segments"].reverse()
    pm.save_script("demo", script, SHOT.filename)
    assert read_state(SHOT).scene == before.scene
    assert read_state(Shot("demo", 1, "E1S02")).applied is None
    removed = script["segments"].pop()
    pm.save_script("demo", script, SHOT.filename)
    [record] = project_trash.list_records(root)
    removed.pop("composition_ref")
    script["segments"].append(removed)
    pm.save_script("demo", script, SHOT.filename)
    new = read_state(SHOT)
    assert new.scene is new.applied is None
    assert new.binding_token != before.binding_token
    restored = restore_structural(root, record)
    assert not restored.degraded
    assert restored.object["id"] != "E1S01"
    output = read_state(Shot("demo", 1, str(restored.object["id"])))
    assert output.applied
    assert output.applied.model_dump() == ref
    assert read_state(SHOT).applied is None


def test_episode_trash_moves_only_owned_state_and_restores(pm: ProjectManager):
    root = pm.get_project_path("demo")
    DirectorStore(root, 1, "E1S01").invalidate()
    ref = _apply(pm)
    before = read_state(SHOT)
    impact = episode_deletion_impact(root, pm.load_project("demo"), 1)
    delete_episode(pm, "demo", 1, revision=impact.revision)
    assert not (root / DRAFT).exists()
    assert not (root / "director/bindings/1/E1S01").exists()
    assert (root / composition_scene_path(ref["scene_digest"])).exists()
    [record] = project_trash.list_records(root)
    assert not restore_structural(root, record).degraded
    assert read_state(SHOT).scene == before.scene
