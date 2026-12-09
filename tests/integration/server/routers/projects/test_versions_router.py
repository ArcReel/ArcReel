"""Real-ProjectManager / real-VersionManager integration tests for versions router."""

import builtins
import json
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import (
    HASH_ALGORITHM,
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA_VERSION,
    ArtifactBasis,
    ArtifactBasisDescriptor,
    ArtifactKey,
    ArtifactManifest,
    ArtifactManifestEntry,
    ArtifactManifestError,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.visual_artifact_provenance import (
    build_asset_sheet_visual_basis,
    build_storyboard_image_visual_basis,
)
from lib.generation.generation_queue import GenerationQueue
from lib.infra.api_errors import BadRequestError
from lib.project.project_manager import ProjectManager
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.projects import versions
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import add_typed_video_version
from tests.fakes import bind_session_factory, use_project_manager


def _make_client(monkeypatch, pm: ProjectManager, db_factory) -> TestClient:
    bind_session_factory(monkeypatch, db_factory)
    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(versions.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    return TestClient(app)


def _create_project(
    tmp_path: Path,
    *,
    content_mode: str = "narration",
    generation_mode: str = "storyboard",
    grid_storyboard: bool = False,
    scripts: dict[str, dict] | None = None,
) -> tuple[ProjectManager, Path]:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata(
        "demo",
        "Demo",
        "Anime",
        content_mode,
        extras={"generation_mode": generation_mode, "grid_storyboard": grid_storyboard},
    )
    project = pm.load_project("demo")
    if scripts:
        project["episodes"] = [
            {"episode": payload["episode"], "script_file": f"scripts/{name}"} for name, payload in scripts.items()
        ]
        pm.save_project("demo", project)
        scripts_dir = pm.get_project_path("demo") / "scripts"
        for name, payload in scripts.items():
            (scripts_dir / name).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return pm, pm.get_project_path("demo")


def _seed_audio_project(tmp_path: Path) -> tuple[ProjectManager, Path]:
    pm, project_path = _create_project(
        tmp_path,
        scripts={
            "episode_1.json": {
                "episode": 1,
                "title": "E1",
                "content_mode": "narration",
                "segments": [{"segment_id": "E1S01", "novel_text": "旁白", "generated_assets": {}}],
            }
        },
    )
    current = project_path / "audio" / "segment_E1S01.wav"
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_bytes(b"audio-v1")
    basis = ArtifactBasisDescriptor.from_basis(
        ArtifactBasis.build("narration-delivery/tts-audio", kind_version=2, inputs={"text": "旁白"})
    )
    VersionManager(project_path).add_version(
        "audio",
        "E1S01",
        "旁白",
        source_file=current,
        artifact_episode=1,
        artifact_audio_basis=basis.to_dict(),
        execution_script_file="episode_1.json",
        tts_actual_duration_seconds=3.0,
        tts_provider_id="dashscope",
        tts_model_id="qwen3-tts-flash",
        tts_voice="Cherry",
        tts_speed=None,
        tts_basis_digest=basis.digest,
    )
    return pm, project_path


@pytest.mark.parametrize(
    ("resource_type", "resource_id", "project_bucket", "sheet_key", "expected_rel"),
    [
        ("characters", "Alice", "characters", "character_sheet", "characters/Alice.png"),
        ("scenes", "庙宇", "scenes", "scene_sheet", "scenes/庙宇.png"),
        ("props", "玉佩", "props", "prop_sheet", "props/玉佩.png"),
        ("products", "保温杯", "products", "product_sheet", "products/保温杯.png"),
    ],
)
def test_get_and_restore_asset_sheet_versions_with_fingerprints(
    tmp_path, monkeypatch, db_factory, resource_type, resource_id, project_bucket, sheet_key, expected_rel
):
    pm, project_path = _create_project(tmp_path)
    project = pm.load_project("demo")
    project[project_bucket] = {resource_id: {"description": "desc", sheet_key: expected_rel}}
    pm.save_project("demo", project)

    current = project_path / expected_rel
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_bytes(b"v1-bytes")
    vm = VersionManager(project_path)
    vm.add_version(resource_type, resource_id, "v1", source_file=current)
    current.write_bytes(b"v2-bytes")
    vm.add_version(resource_type, resource_id, "v2", source_file=current)

    with _make_client(monkeypatch, pm, db_factory) as client:
        got = client.get(f"/api/v1/projects/demo/versions/{resource_type}/{resource_id}")
        assert got.status_code == 200
        assert got.json()["current_version"] == 2

        restored = client.post(f"/api/v1/projects/demo/versions/{resource_type}/{resource_id}/restore/1")
        assert restored.status_code == 200
        body = restored.json()
        assert body["current_version"] == 1
        assert body["file_path"] == expected_rel
        assert isinstance(body["asset_fingerprints"][expected_rel], int)

    assert current.read_bytes() == b"v1-bytes"


def test_versions_error_mapping_and_path_traversal_guard(tmp_path, monkeypatch, db_factory):
    pm, project_path = _create_project(tmp_path)
    with _make_client(monkeypatch, pm, db_factory) as client:
        assert client.get("/api/v1/projects/demo/versions/bad/Alice").status_code == 400
        assert client.post("/api/v1/projects/demo/versions/characters/Alice/restore/99").status_code == 404
        assert client.post("/api/v1/projects/demo/versions/unknown/Alice/restore/1").status_code == 400

    with pytest.raises(BadRequestError) as exc:
        versions._resolve_resource_path("characters", "../../../../etc/passwd", project_path)
    assert exc.value.status_code == 400

    current_file, relative = versions._resolve_resource_path(
        "characters", "Alice", Path(tempfile.gettempdir()) / "demo"
    )
    assert relative == "characters/Alice.png"
    assert current_file == Path(os.path.realpath(Path(tempfile.gettempdir()) / "demo")) / "characters" / "Alice.png"


def test_storyboard_restore_registers_frozen_basis_and_marks_stale_on_prompt_drift(tmp_path, monkeypatch, db_factory):
    pm, project_path = _create_project(
        tmp_path,
        scripts={
            "episode_1.json": {
                "episode": 1,
                "content_mode": "narration",
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "novel_text": "旁白",
                        "image_prompt": "old prompt",
                        "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
                    }
                ],
            }
        },
    )
    current = project_path / "storyboards" / "scene_E1S01.png"
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_bytes(b"old-image")
    old_basis = build_storyboard_image_visual_basis(
        resource_id="E1S01", image_prompt="old prompt", style="Anime", aspect_ratio="9:16"
    )
    vm = VersionManager(project_path)
    old_version = vm.add_version(
        "storyboards",
        "E1S01",
        "old prompt",
        source_file=current,
        artifact_image_basis=old_basis.to_evidence_dict(),
    )
    current.write_bytes(b"new-image")
    vm.add_version("storyboards", "E1S01", "new prompt", source_file=current)
    script = pm.load_script("demo", "episode_1.json")
    script["segments"][0]["image_prompt"] = "new prompt"
    pm.save_script("demo", script, "episode_1.json", validate=False)

    with _make_client(monkeypatch, pm, db_factory) as client:
        resp = client.post(f"/api/v1/projects/demo/versions/storyboards/E1S01/restore/{old_version}")
        assert resp.status_code == 200

    key = ArtifactKey.episode_storyboard(1, "E1S01")
    entry = ProjectArtifactManifestAdapter(project_path).get_entry(key)
    assert entry is not None
    assert entry.basis_digest == old_basis.digest
    assert (
        ArtifactCurrencyResolver(project_path).compare(key, artifact_path="storyboards/scene_E1S01.png").status
        is ArtifactStatus.STALE
    )


def test_unverifiable_and_deleted_asset_restore_clears_or_skips_manifest_claim(tmp_path, monkeypatch, db_factory):
    pm, project_path = _create_project(tmp_path)
    project = pm.load_project("demo")
    project["characters"] = {"Alice": {"description": "hero", "character_sheet": "characters/Alice.png"}}
    pm.save_project("demo", project)

    alice = project_path / "characters" / "Alice.png"
    alice.parent.mkdir(parents=True, exist_ok=True)
    alice.write_bytes(b"legacy-old")
    vm = VersionManager(project_path)
    old_v = vm.add_version("characters", "Alice", "old", source_file=alice)
    alice.write_bytes(b"new")
    vm.add_version("characters", "Alice", "new", source_file=alice)
    alice_key = ArtifactKey.asset_sheet("character", "Alice")
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        alice_key,
        artifact_path="characters/Alice.png",
        basis=ArtifactBasis.build("artifact-visual/asset-sheet", kind_version=1, inputs={"new": True}),
    )

    # Also seed a deleted character Bob whose old version has a basis
    bob = project_path / "characters" / "Bob.png"
    bob.write_bytes(b"bob-v1")
    bob_basis = build_asset_sheet_visual_basis(
        asset_type="character",
        asset_id="Bob",
        description="gone",
        style="Anime",
        style_description="",
        aspect_ratio="9:16",
    )
    bob_v1 = vm.add_version(
        "characters", "Bob", "old", source_file=bob, artifact_image_basis=bob_basis.to_evidence_dict()
    )
    bob.write_bytes(b"bob-v2")
    vm.add_version("characters", "Bob", "new", source_file=bob)

    with _make_client(monkeypatch, pm, db_factory) as client:
        assert client.post(f"/api/v1/projects/demo/versions/characters/Alice/restore/{old_v}").status_code == 200
        assert client.post(f"/api/v1/projects/demo/versions/characters/Bob/restore/{bob_v1}").status_code == 200

    adapter = ProjectArtifactManifestAdapter(project_path)
    assert adapter.get_entry(alice_key) is None
    assert adapter.get_entry(ArtifactKey.asset_sheet("character", "Bob")) is None


def test_restore_rolls_back_media_pointer_metadata_and_holds_lock_on_manifest_failure(
    tmp_path, monkeypatch, db_factory
):
    pm, project_path = _create_project(
        tmp_path,
        scripts={
            "episode_1.json": {
                "episode": 1,
                "content_mode": "narration",
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "novel_text": "旁白",
                        "image_prompt": "画面",
                        "generated_assets": {
                            "storyboard_image": "storyboards/old.png",
                            "video_clip": None,
                        },
                    }
                ],
            }
        },
    )
    current = project_path / "storyboards" / "scene_E1S01.png"
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_bytes(b"old")
    vm = VersionManager(project_path)
    old_v = vm.add_version("storyboards", "E1S01", "old", source_file=current)
    current.write_bytes(b"new")
    vm.add_version("storyboards", "E1S01", "new", source_file=current)
    history_before = vm.get_versions("storyboards", "E1S01")

    manifest = ArtifactManifest(ProjectArtifactManifestAdapter(project_path))
    manifest.register(
        ArtifactKey.episode_storyboard(1, "E1S01"),
        artifact_path="storyboards/scene_E1S01.png",
        basis=ArtifactBasis.build("test/sb", kind_version=1, inputs={}),
    )
    manifest.register(
        ArtifactKey.episode_script(1),
        artifact_path="scripts/episode_1.json",
        basis=ArtifactBasis.build("test/script", kind_version=1, inputs={}),
    )

    registration_started = threading.Event()
    release_registration = threading.Event()
    edit_started = threading.Event()
    edit_finished = threading.Event()
    real_replace = os.replace
    failed_once = False

    def _fail_manifest_replace(src, dst, **kwargs):
        nonlocal failed_once
        if not failed_once and Path(dst).name == MANIFEST_FILENAME:
            failed_once = True
            registration_started.set()
            assert release_registration.wait(timeout=5)
            raise OSError("manifest commit failed")
        return real_replace(src, dst, **kwargs)

    use_project_manager(monkeypatch, pm)
    monkeypatch.setattr(os, "replace", _fail_manifest_replace)

    def _restore() -> None:
        versions._restore_non_typed_version(
            versions=vm,
            resource_type="storyboards",
            project_name="demo",
            resource_id="E1S01",
            version=old_v,
            current_file=current,
            file_path="storyboards/scene_E1S01.png",
            project_path=project_path,
        )

    def _concurrent_edit() -> None:
        edit_started.set()
        pm.update_scene_asset("demo", "episode_1.json", "E1S01", "video_clip", "videos/concurrent.mp4")
        edit_finished.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        restore_future = pool.submit(_restore)
        assert registration_started.wait(timeout=5)
        edit_future = pool.submit(_concurrent_edit)
        assert edit_started.wait(timeout=5)
        assert not edit_finished.wait(timeout=0.1)
        release_registration.set()
        with pytest.raises(ArtifactManifestError, match="manifest commit failed"):
            restore_future.result(timeout=5)
        edit_future.result(timeout=5)

    assert current.read_bytes() == b"new"
    assert vm.get_versions("storyboards", "E1S01") == history_before
    assert vm.get_current_version("storyboards", "E1S01") == 2
    assets = pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]
    assert assets["storyboard_image"] == "storyboards/old.png"
    assert assets["video_clip"] == "videos/concurrent.mp4"


def test_storyboard_restore_duplicate_identity_and_dirty_sibling_roll_back(tmp_path, monkeypatch, db_factory):
    pm, project_path = _create_project(
        tmp_path,
        scripts={
            "episode_1.json": {
                "episode": 1,
                "content_mode": "narration",
                "segments": [
                    {"segment_id": "DUP", "novel_text": "旁白", "generated_assets": {"storyboard_image": "a.png"}}
                ],
            },
            "episode_2.json": {
                "episode": 2,
                "content_mode": "narration",
                "segments": [
                    {"segment_id": "DUP", "novel_text": "旁白", "generated_assets": {"storyboard_image": "b.png"}}
                ],
            },
        },
    )
    current = project_path / "storyboards" / "scene_DUP.png"
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_bytes(b"old")
    vm = VersionManager(project_path)
    vm.add_version("storyboards", "DUP", "old", source_file=current)
    current.write_bytes(b"new")
    vm.add_version("storyboards", "DUP", "new", source_file=current)

    with _make_client(monkeypatch, pm, db_factory) as client:
        resp = client.post("/api/v1/projects/demo/versions/storyboards/DUP/restore/1")
    assert resp.status_code == 400
    assert current.read_bytes() == b"new"
    assert vm.get_current_version("storyboards", "DUP") == 2
    assert not (project_path / MANIFEST_FILENAME).exists()

    # Dirty sibling script also blocks restore with 400
    (project_path / "scripts" / "episode_2.json").write_text(
        json.dumps({"episode": 2, "content_mode": "narration", "segments": None}), encoding="utf-8"
    )
    with _make_client(monkeypatch, pm, db_factory) as client:
        dirty_resp = client.post("/api/v1/projects/demo/versions/storyboards/DUP/restore/1")
    assert dirty_resp.status_code == 400


def test_storyboard_cross_episode_sync_orphan_and_transient_sibling_io(tmp_path, monkeypatch, db_factory):
    pm, project_path = _create_project(
        tmp_path,
        scripts={
            "episode_1.json": {
                "episode": 1,
                "content_mode": "narration",
                "segments": [{"segment_id": "E1S01", "generated_assets": {"storyboard_image": None}}],
            },
            "episode_2.json": {
                "episode": 2,
                "content_mode": "narration",
                "segments": [{"segment_id": "E2S01", "generated_assets": {"storyboard_image": None}}],
            },
        },
    )
    sb = project_path / "storyboards" / "scene_E1S01.png"
    sb.parent.mkdir(parents=True, exist_ok=True)
    sb.write_bytes(b"sb-v1")
    vm = VersionManager(project_path)
    vm.add_version("storyboards", "E1S01", "v1", source_file=sb)

    orphan = project_path / "storyboards" / "scene_ORPHAN.png"
    orphan.write_bytes(b"orphan")
    vm.add_version("storyboards", "ORPHAN", "v1", source_file=orphan)
    orphan_key = ArtifactKey.episode_storyboard(1, "ORPHAN")
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        orphan_key,
        artifact_path="storyboards/scene_ORPHAN.png",
        basis=ArtifactBasis.build("test/orphan", kind_version=1, inputs={}),
    )

    ep2_path = (project_path / "scripts" / "episode_2.json").resolve()
    real_open = builtins.open
    ep2_reads = 0

    def _flaky_ep2_open(file, mode="r", *args, **kwargs):
        nonlocal ep2_reads
        try:
            resolved = Path(file).resolve()
        except TypeError, OSError:
            resolved = None
        if resolved == ep2_path and str(mode) == "r":
            ep2_reads += 1
            if ep2_reads == 1:
                raise OSError("transient flock timeout")
        return real_open(file, mode, *args, **kwargs)

    with _make_client(monkeypatch, pm, db_factory) as client:
        orphan_resp = client.post("/api/v1/projects/demo/versions/storyboards/ORPHAN/restore/1")
        assert orphan_resp.status_code == 200
        assert ProjectArtifactManifestAdapter(project_path).get_entry(orphan_key) is None

        monkeypatch.setattr(builtins, "open", _flaky_ep2_open)
        sync_resp = client.post("/api/v1/projects/demo/versions/storyboards/E1S01/restore/1")
        monkeypatch.setattr(builtins, "open", real_open)

    assert sync_resp.status_code == 200
    assert pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]["storyboard_image"] == (
        "storyboards/scene_E1S01.png"
    )
    assert pm.load_script("demo", "episode_2.json")["segments"][0]["generated_assets"]["storyboard_image"] is None


def test_grid_restore_lifecycle_in_flight_orphan_cleanup_and_write_gate(tmp_path, monkeypatch, db_factory):
    pm, project_path = _create_project(
        tmp_path,
        grid_storyboard=True,
        scripts={
            "episode_1.json": {
                "episode": 1,
                "content_mode": "narration",
                "segments": [],
            }
        },
    )
    grid = GridGeneration.create(
        episode=1,
        script_file="episode_1.json",
        scene_ids=["a", "b"],
        rows=2,
        cols=2,
        grid_size="grid_4",
        provider="p",
        model="m",
        video_aspect_ratio="16:9",
    )
    grid.status = "failed"
    grid.error_message = "boom"
    grid.split_at = "2026-01-01T00:00:00+00:00"
    frame_chain_before = [c.to_dict() for c in grid.frame_chain]
    GridManager(project_path).save(grid)

    grid_img = project_path / "grids" / f"{grid.id}.png"
    grid_img.write_bytes(b"grid-v1")
    vm = VersionManager(project_path)
    vm.add_version("grids", grid.id, "v1", source_file=grid_img)
    grid_img.write_bytes(b"grid-v2")
    vm.add_version("grids", grid.id, "v2", source_file=grid_img)

    with _make_client(monkeypatch, pm, db_factory) as client:
        resp = client.post(f"/api/v1/projects/demo/versions/grids/{grid.id}/restore/1")
        assert resp.status_code == 200
        assert f"grids/{grid.id}.png" in resp.json()["asset_fingerprints"]

        saved = GridManager(project_path).get(grid.id)
        assert saved is not None
        assert saved.status == "completed"
        assert saved.error_message is None
        assert saved.split_at is None
        assert [c.to_dict() for c in saved.frame_chain] == frame_chain_before

        # In-flight generating status is preserved while split_at is cleared
        saved.status = "generating"
        saved.split_at = "2026-01-01T00:00:00+00:00"
        GridManager(project_path).save(saved)
        assert client.post(f"/api/v1/projects/demo/versions/grids/{grid.id}/restore/1").status_code == 200
        in_flight = GridManager(project_path).get(grid.id)
        assert in_flight is not None
        assert in_flight.status == "generating"
        assert in_flight.split_at is None

        # Corrupt grid record clears orphan manifest claims while keeping unrelated entries
        (project_path / "grids" / f"{grid.id}.json").write_bytes(b"{broken")
        unrelated_key = ArtifactKey.episode_script(3)
        unrelated_entry = ArtifactManifestEntry(
            artifact_path="scripts/episode_3.json", basis_digest=f"sha256-v1:{3:064x}"
        )
        (project_path / MANIFEST_FILENAME).write_text(
            json.dumps(
                {
                    "entries": {
                        ArtifactKey.episode_grid(1, grid.id).encode(): {
                            "artifact_path": f"grids/{grid.id}.png",
                            "basis_digest": f"sha256-v1:{1:064x}",
                        },
                        unrelated_key.encode(): {
                            "artifact_path": unrelated_entry.artifact_path,
                            "basis_digest": unrelated_entry.basis_digest,
                        },
                    },
                    "hash_algorithm": HASH_ALGORITHM,
                    "schema_version": MANIFEST_SCHEMA_VERSION,
                }
            ),
            encoding="utf-8",
        )
        assert client.post(f"/api/v1/projects/demo/versions/grids/{grid.id}/restore/1").status_code == 200
        adapter = ProjectArtifactManifestAdapter(project_path)
        assert adapter.get_entry(ArtifactKey.episode_grid(1, grid.id)) is None
        assert adapter.get_entry(unrelated_key) == unrelated_entry


@pytest.mark.parametrize(
    ("content_mode", "grid_storyboard", "expected_detail"),
    [("ad", True, "广告/短片项目"), ("narration", False, "项目未启用多宫格分镜")],
)
def test_grid_restore_rejected_when_grid_writes_disabled(
    tmp_path, monkeypatch, db_factory, content_mode, grid_storyboard, expected_detail
):
    pm, project_path = _create_project(tmp_path, content_mode=content_mode, grid_storyboard=False)
    if grid_storyboard:
        raw = json.loads((project_path / "project.json").read_text(encoding="utf-8"))
        raw["grid_storyboard"] = True
        (project_path / "project.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    grid = GridGeneration.create(
        episode=1,
        script_file="episode_1.json",
        scene_ids=["a", "b"],
        rows=2,
        cols=2,
        grid_size="grid_4",
        provider="p",
        model="m",
        video_aspect_ratio="9:16",
    )
    grid.split_at = "2026-01-01T00:00:00+00:00"
    GridManager(project_path).save(grid)
    img = project_path / "grids" / f"{grid.id}.png"
    img.write_bytes(b"original-bytes")
    VersionManager(project_path).add_version("grids", grid.id, "v1", source_file=img)

    with _make_client(monkeypatch, pm, db_factory) as client:
        resp = client.post(f"/api/v1/projects/demo/versions/grids/{grid.id}/restore/1")

    assert resp.status_code == 400
    assert expected_detail in resp.json()["detail"]
    assert img.read_bytes() == b"original-bytes"
    saved = GridManager(project_path).get(grid.id)
    assert saved is not None
    assert saved.split_at == "2026-01-01T00:00:00+00:00"


def test_typed_video_and_reference_video_restore_clears_stale_uri_and_preserves_legacy_signature(
    tmp_path, monkeypatch, db_factory
):
    pm, project_path = _create_project(
        tmp_path,
        scripts={
            "episode_1.json": {
                "episode": 1,
                "title": "E1",
                "content_mode": "narration",
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "novel_text": "t",
                        "duration_seconds": 5,
                        "generated_assets": {
                            "storyboard_image": "storyboards/scene_E1S01.png",
                            "video_clip": "videos/scene_E1S01.mp4",
                            "video_uri": "https://stale-provider-uri",
                            "video_thumbnail": "thumbnails/scene_E1S01.jpg",
                            "status": "completed",
                        },
                    }
                ],
                "video_units": [
                    {
                        "unit_id": "E1U1",
                        "generated_assets": {
                            "video_clip": "reference_videos/E1U1.mp4",
                            "video_uri": "https://stale",
                            "video_thumbnail": "reference_videos/thumbnails/E1U1.jpg",
                            "source_signature": "signature-of-current-product",
                            "status": "completed",
                        },
                    }
                ],
            }
        },
    )
    sb_thumb = project_path / "thumbnails" / "scene_E1S01.jpg"
    sb_thumb.parent.mkdir(parents=True, exist_ok=True)
    sb_thumb.write_bytes(b"jpg")
    ref_thumb = project_path / "reference_videos" / "thumbnails" / "E1U1.jpg"
    ref_thumb.parent.mkdir(parents=True, exist_ok=True)
    ref_thumb.write_bytes(b"jpg")

    add_typed_video_version(project_path, "videos", "E1S01")
    add_typed_video_version(project_path, "reference_videos", "E1U1")

    with _make_client(monkeypatch, pm, db_factory) as client:
        v_resp = client.post("/api/v1/projects/demo/versions/videos/E1S01/restore/1")
        assert v_resp.status_code == 200
        assert v_resp.json()["asset_fingerprints"]["thumbnails/scene_E1S01.jpg"] == 0

        r_resp = client.post("/api/v1/projects/demo/versions/reference_videos/E1U1/restore/1")
        assert r_resp.status_code == 200
        assert r_resp.json()["asset_fingerprints"]["reference_videos/thumbnails/E1U1.jpg"] == 0

    assert not sb_thumb.exists()
    assert not ref_thumb.exists()
    script = pm.load_script("demo", "episode_1.json")
    v_ga = script["segments"][0]["generated_assets"]
    assert v_ga["video_uri"] is None
    assert v_ga["video_thumbnail"] is None
    r_ga = script["video_units"][0]["generated_assets"]
    assert "video_uri" not in r_ga
    assert "video_thumbnail" not in r_ga
    assert r_ga["source_signature"] == "signature-of-current-product"


async def test_typed_audio_restore_succeeds_when_idle_and_409_while_tts_active(tmp_path, monkeypatch, db_factory):
    pm, _project_path = _seed_audio_project(tmp_path)
    queue = GenerationQueue(session_factory=db_factory)
    bind_session_factory(monkeypatch, db_factory)
    use_project_manager(monkeypatch, pm)

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(versions.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)

    from httpx2 import ASGITransport, AsyncClient

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        ok = await client.post("/api/v1/projects/demo/versions/audio/E1S01/restore/1")
        assert ok.status_code == 200
        assert ok.json()["file_path"] == "audio/segment_E1S01.wav"

        await queue.enqueue_task(
            project_name="demo",
            task_type="tts",
            media_type="audio",
            resource_id="E1S01",
            payload={"prompt": "旁白", "script_file": "episode_1.json"},
            script_file="episode_1.json",
        )
        blocked = await client.post("/api/v1/projects/demo/versions/audio/E1S01/restore/1")
        assert blocked.status_code == 409
