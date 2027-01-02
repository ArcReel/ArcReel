"""Real-ProjectManager / real-VersionManager integration tests for versions router."""

import builtins
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver
from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactBasis,
    ArtifactKey,
    ArtifactManifest,
    ArtifactManifestError,
    ArtifactStatus,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.visual_artifact_provenance import (
    build_storyboard_image_visual_basis,
)
from lib.generation.result_sink import CandidateSelection
from lib.infra.ffmpeg import FfmpegUnavailableError
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.episodes import shot_status
from server.routers.projects import versions
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import add_typed_video_version, make_test_video
from tests.fakes import bind_session_factory, use_project_manager


def _make_client(monkeypatch, pm: ProjectManager, db_factory) -> TestClient:
    bind_session_factory(monkeypatch, db_factory)
    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(shot_status.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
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

    from server.services.currency.non_typed_media_restore import restore_non_typed_version

    monkeypatch.setattr(os, "replace", _fail_manifest_replace)

    def _restore() -> None:
        restore_non_typed_version(
            project_manager=pm,
            change_source="webui",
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
        pm.batch_update_scene_assets("demo", "episode_1.json", [("E1S01", "video_clip", "videos/concurrent.mp4")])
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

    assert ep2_reads > 0, "restore did not encounter the injected sibling I/O error"
    assert sync_resp.status_code == 200
    assert pm.load_script("demo", "episode_1.json")["segments"][0]["generated_assets"]["storyboard_image"] == (
        "storyboards/scene_E1S01.png"
    )
    assert pm.load_script("demo", "episode_2.json")["segments"][0]["generated_assets"]["storyboard_image"] is None


@pytest.mark.parametrize(
    ("resource_type", "resource_id", "items", "thumb_rel"),
    [
        ("videos", "E1S01", "segments", "thumbnails/scene_E1S01.jpg"),
        ("reference_videos", "E1U1", "video_units", "reference_videos/thumbnails/E1U1.jpg"),
    ],
)
@pytest.mark.parametrize("extraction", ["success", "failed", "unavailable"])
def test_typed_video_and_reference_video_restore_clears_stale_uri_and_preserves_legacy_signature(
    tmp_path, monkeypatch, db_factory, resource_type, resource_id, items, thumb_rel, extraction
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
    thumb = project_path / thumb_rel
    thumb.parent.mkdir(parents=True, exist_ok=True)
    thumb.write_bytes(b"stale")
    historical = tmp_path / "historical.mp4"
    make_test_video(historical)
    add_typed_video_version(project_path, resource_type, resource_id, content=historical.read_bytes())
    add_typed_video_version(project_path, resource_type, resource_id, content=b"current")

    if extraction == "failed":
        monkeypatch.setattr("lib.infra.thumbnail.run_with_deadline", AsyncMock(side_effect=OSError("failed")))
    elif extraction == "unavailable":
        monkeypatch.setattr("lib.infra.thumbnail.ffmpeg_executable", Mock(side_effect=FfmpegUnavailableError))

    with _make_client(monkeypatch, pm, db_factory) as client:
        response = client.post(f"/api/v1/projects/demo/versions/{resource_type}/{resource_id}/restore/1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["current_version"] == 1
    assert (project_path / body["file_path"]).read_bytes() == historical.read_bytes()
    assets = pm.load_script("demo", "episode_1.json")[items][0]["generated_assets"]
    if resource_type == "reference_videos":
        assert "video_uri" not in assets
        assert assets["source_signature"] == "signature-of-current-product"
    else:
        assert assets["video_uri"] is None

    fingerprint = body["asset_fingerprints"][thumb_rel]
    if extraction == "success":
        assert assets["video_thumbnail"] == thumb_rel
        assert fingerprint == thumb.stat().st_mtime_ns > 0
        with Image.open(thumb) as image:
            assert image.format == "JPEG"
            assert image.size == (64, 64)
    else:
        assert fingerprint == 0
        assert not thumb.exists()
        if resource_type == "reference_videos":
            assert "video_thumbnail" not in assets
        else:
            assert assets["video_thumbnail"] is None


def test_video_restore_rolls_back_thumbnail_on_manifest_failure(tmp_path, monkeypatch, db_factory):
    pm, root = _create_project(
        tmp_path,
        scripts={"episode_1.json": {"episode": 1, "content_mode": "narration", "segments": [{"segment_id": "E1S01"}]}},
    )
    video = tmp_path / "historical.mp4"
    make_test_video(video)
    add_typed_video_version(root, "videos", "E1S01", content=video.read_bytes())
    add_typed_video_version(root, "videos", "E1S01", content=b"current")
    thumb = root / "thumbnails" / "scene_E1S01.jpg"
    thumb.parent.mkdir(parents=True, exist_ok=True)
    thumb.write_bytes(b"current thumbnail")

    with (
        _make_client(monkeypatch, pm, db_factory) as client,
        patch.object(
            ArtifactManifest, "register_descriptor_transactionally", side_effect=RuntimeError("manifest failed")
        ),
        pytest.raises(RuntimeError, match="manifest failed"),
    ):
        client.post("/api/v1/projects/demo/versions/videos/E1S01/restore/1")

    assert thumb.read_bytes() == b"current thumbnail"
    assert list(thumb.parent.iterdir()) == [thumb]
    assert (root / "videos" / "scene_E1S01.mp4").read_bytes() == b"current"
    assert VersionManager(root).get_current_version("videos", "E1S01") == 2


def test_reselect_video_retries_missing_measurement(tmp_path, monkeypatch, db_factory):
    from lib.infra.media_probe import MediaProbeError

    pm, root = _create_project(
        tmp_path,
        scripts={"episode_1.json": {"episode": 1, "content_mode": "narration", "segments": [{"segment_id": "E1S01"}]}},
    )
    video = tmp_path / "paid.mp4"
    make_test_video(video, duration_sec=1.5)
    with patch("lib.artifacts.version_media.probe_media_sync", side_effect=MediaProbeError("timeout")):
        add_typed_video_version(root, "videos", "E1S01", content=video.read_bytes())
    before = VersionManager(root).get_current_record("videos", "E1S01")
    assert before
    assert "media_info" not in before
    with _make_client(monkeypatch, pm, db_factory) as client:
        url = "/api/v1/projects/demo/versions/videos/E1S01/restore/1"
        assert client.post(url).status_code == 200
        with patch("lib.artifacts.version_media.probe_media_sync", side_effect=AssertionError("already measured")):
            assert client.post(url).status_code == 200
    record = VersionManager(root).get_current_record("videos", "E1S01")
    assert record
    assert record["content_version_id"] == before["content_version_id"]
    assert record["media_info"]["video_us"] == 1_500_000


def test_shot_currency_keep_and_restore(tmp_path, monkeypatch, db_factory):
    filename = "episode_1.json"
    path = "storyboards/scene_E1S01.png"
    pm, root = _create_project(
        tmp_path,
        scripts={
            filename: {
                "episode": 1,
                "content_mode": "narration",
                "segments": [
                    {
                        "segment_id": "E1S01",
                        "novel_text": "旁白",
                        "image_prompt": "雨天",
                        "generated_assets": {"storyboard_image": path},
                    },
                    {"segment_id": "E1S02", "novel_text": "另一镜", "image_prompt": "雪天"},
                ],
            }
        },
    )
    (root / path).write_bytes(b"rain")
    key = ArtifactKey.episode_storyboard(1, "E1S01")
    basis = ArtifactCurrencyResolver(root).resolve_basis(key)
    assert basis
    vm = VersionManager(root)
    vm.add_version(
        "storyboards", "E1S01", "rendered", source_file=root / path, artifact_image_basis=basis.to_evidence_dict()
    )
    vm.add_version("storyboards", "E1S01", "legacy", source_file=root / path)
    url = "/api/v1/projects/demo"
    history = f"{url}/versions/storyboards/E1S01"
    keep = f"{url}/storyboards/keep"
    with _make_client(monkeypatch, pm, db_factory) as client:

        def status():
            return client.get(f"{url}/episodes/1/shot-status").json()["shots"]

        def edit(prompt):
            script = pm.load_script("demo", filename)
            script["segments"][0]["image_prompt"] = prompt
            pm.save_script("demo", script, filename, validate=False)

        assert client.post(f"{history}/restore/1").is_success
        assert status()["E1S02"]["storyboard_status"] == "missing"
        initial = status()["E1S01"]
        assert initial["storyboard_status"] == "current"
        assert initial["storyboard_version_count"] == 2
        assert initial["video_status"] == "missing"
        assert initial["video_version_count"] == 0
        pm.update_project("demo", lambda project: project.update(style_description="淡彩"))
        assert status()["E1S01"]["storyboard_stale_diff"]["reasons"] == ["style_changed"]
        pm.update_project("demo", lambda project: project.pop("style_description"))
        edit("晴天")
        stale = status()["E1S01"]
        assert stale["storyboard_status"] == "stale"
        diff = stale["storyboard_stale_diff"]
        assert diff["previous_text"] == "雨天"
        assert diff["current_text"] == "晴天"
        assert diff["reasons"] == ["prompt_changed"]
        assert diff["prompt_changed"]
        assert diff["snapshot"]
        assert len(diff["keep_token"]) == 64
        body = {"episode_id": 1, "unit_id": "E1S01", "keep_token": diff["keep_token"]}
        edit("阴天")
        candidate = CandidateSelection("group", 1, "batch", datetime.now(UTC).isoformat())

        def may_select():
            records = vm.resource_records([("storyboards", "E1S01")])
            return candidate.may_select(records["storyboards"]["E1S01"])

        assert client.post(keep, json=body).status_code == 409
        assert may_select()
        body["keep_token"] = status()["E1S01"]["storyboard_stale_diff"]["keep_token"]
        assert client.post(keep, json=body).json() == {"unit_id": "E1S01"}
        assert not may_select()
        assert client.post(keep, json=body).status_code == 409
        assert status()["E1S01"]["storyboard_status"] == "current"
        assert client.post(f"{history}/restore/2").is_success
        assert client.post(f"{history}/restore/1").is_success
        kept = status()["E1S01"]
        assert kept["storyboard_status"] == "current"
        assert kept["kept_from_older_prompt"]
        first, second = sorted(client.get(history).json()["versions"], key=lambda row: row["version"])
        assert first["generation_prompt"] == "雨天"
        assert first["kept_from_older_prompt"]
        assert second["generation_prompt"] == "legacy"
        assert not second["kept_from_older_prompt"]
        pm.update_project("demo", lambda project: project.update(style="watercolor"))
        drift = status()["E1S01"]["storyboard_stale_diff"]
        assert "style_changed" in drift["reasons"]
        body["keep_token"] = drift["keep_token"]
        assert client.post(keep, json=body).is_success
        assert status()["E1S01"]["storyboard_status"] == "current"
        assert vm.get_version_metadata("storyboards", "E1S01", 1, "artifact_image_basis") == basis.to_evidence_dict()
        (root / MANIFEST_FILENAME).write_text("{")
        assert status()["E1S01"]["storyboard_status"] == "blocked"


def test_grid_cell_history_uses_frozen_prompt_only_for_matching_shot(tmp_path, monkeypatch, db_factory):
    pm, root = _create_project(tmp_path)
    vm = VersionManager(root)
    image = root / "storyboards/scene_E1S01.png"
    image.write_bytes(b"grid cell")
    for resource in ("E1S01", "E1S02"):
        basis = ArtifactBasis(
            "artifact-visual/grid-member",
            kind_version=1,
            inputs={"cell": {"resource_id": resource, "image_prompt": "冷雨\n夜景"}},
        )
        vm.add_version(
            "storyboards", "E1S01", "provider prompt", source_file=image, artifact_image_basis=basis.to_evidence_dict()
        )
    with _make_client(monkeypatch, pm, db_factory) as client:
        response = client.get("/api/v1/projects/demo/versions/storyboards/E1S01")
        prompts = {v["version"]: v["generation_prompt"] for v in response.json()["versions"]}
        assert prompts == {1: "冷雨\n夜景", 2: "provider prompt"}


def test_bulk_evaluations_include_high_scores_and_two_segment_derivatives(tmp_path, monkeypatch, db_factory):
    from lib.artifacts.version_manager import MediaEvaluationRecord

    pm, root = _create_project(tmp_path)
    project = pm.load_project("demo")
    project["characters"] = {"Alice": {"description": "hero", "derivatives": {"Coat": {"description": "winter"}}}}
    pm.save_project("demo", project)
    vm = VersionManager(root)
    source = root / "source.png"
    source.write_bytes(b"picture")
    for kind, key in [("characters", "Alice"), ("character_derivatives", "Alice/Coat")]:
        version = vm.add_version(kind, key, "test", source)
        vm.put_evaluation_once(kind, key, version, MediaEvaluationRecord(score=92 if kind == "characters" else 37))
    with _make_client(monkeypatch, pm, db_factory) as client:
        url = "/api/v1/projects/demo"
        flags = client.get(url + "/asset-evaluations").json()
        assert flags["Alice"][0]["score"] == 92
        assert flags["Alice/Coat"][0]["score"] == 37


async def test_asset_and_version_projections_only_report_matching_pending_version(
    tmp_path, monkeypatch, bound_db_factory
):
    from lib.db.repositories.task_repo import TaskRepository

    pm, root = _create_project(tmp_path)
    use_project_manager(monkeypatch, pm)
    pm.upsert_assets("demo", "characters", {"Alice": {"description": "hero"}})
    vm = VersionManager(root)
    source = root / "source.png"
    source.write_bytes(b"picture")
    vm.add_version("characters", "Alice", "test", source)
    async with bound_db_factory() as session:
        repo = TaskRepository(session)
        task = await repo.enqueue(project_name="demo", task_type="character", media_type="image", resource_id="Alice")
        await repo.claim_next("image")
        await repo.mark_succeeded(
            task["task_id"], {"resource_type": "characters", "resource_id": "Alice", "version": 1}
        )
    assert await versions.asset_evaluations("demo") == {
        "Alice": [{"resource_type": "characters", "version": 1, "evaluation_state": "pending"}]
    }
    vm.add_version("characters", "Alice", "test", source)
    assert await versions.asset_evaluations("demo") == {}
    history = await versions.read_resource_versions("demo", "characters", "Alice")
    assert [v["version"] for v in history["versions"] if v.get("evaluation_state") == "pending"] == [1]


def test_restore_reports_overturn_within_same_group(
    tmp_path, monkeypatch, db_factory, evaluation_events, telemetry_events
):
    from lib.artifacts.version_manager import MediaEvaluationRecord
    from lib.telemetry.client import telemetry

    pm, root = _create_project(tmp_path)
    pm.update_project(
        "demo",
        lambda project: project.update(
            is_onboarding_sample=True,
            characters={"Alice": {"description": "desc", "character_sheet": "characters/Alice.png"}},
        ),
    )
    vm = VersionManager(root)
    current = root / "characters" / "Alice.png"
    current.parent.mkdir(exist_ok=True)
    for score, group in [(70, "private-group"), (90, "private-group"), (95, "other-group")]:
        current.write_bytes(str(score).encode())
        version = vm.add_version("characters", "Alice", "private prompt", current, candidate_group_id=group)
        vm.set_evaluation(
            "characters",
            "Alice",
            version,
            MediaEvaluationRecord(
                score=score, auto_selected=score != 70, model="openai/ep-private", input_mode="image"
            ),
        )

    with _make_client(monkeypatch, pm, db_factory) as client:
        assert client.post("/api/v1/projects/demo/versions/characters/Alice/restore/1").status_code == 200

    [event] = telemetry_events("rework_performed")
    assert (event["action"], event["source"], event["is_sample"]) == ("version_rollback", "webui", True)
    assert evaluation_events() == [
        {
            "phase": "feedback",
            "feedback_source": "version_restore",
            "auto_pick_kept": False,
            "project_hash": telemetry.anon_ref("demo"),
            "target_hash": telemetry.anon_ref("Alice"),
            "candidate_group_hash": telemetry.anon_ref("private-group"),
            "resource_type": "characters",
            "input_mode": "image",
            "provider_host": "official:openai",
            "model_id": "custom_redacted",
            "model_known": False,
            "picked_score": 70,
            "auto_picked_score": 90,
            "score_delta": -20,
        }
    ]
