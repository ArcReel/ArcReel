"""Tests for GET /api/v1/projects stat-stamped cache, invalidation, ETag/304, and concurrency."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx2
import pytest

from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.manifest_storage import ProjectArtifactManifestAdapter
from lib.project.project_activity import record_project_activity
from lib.project.project_manager import ProjectManager
from server.http.dependencies import project_reads
from server.services.project.coalesce import RequestCoalescer
from server.services.project.project_activity import project_last_activity_at
from server.services.project.project_list_cache import clear_project_list_cache
from tests.integration.lib.artifacts.test_content_digest_currency import _count_content_reads
from tests.integration.lib.episode_media_support import (
    register_produced_artifacts,
    write_artifact,
    write_registered_script,
)
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
    override,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _seed_project(pm: ProjectManager, name: str, *, title: str = "Demo") -> Path:
    project_dir = create_real_project(
        pm,
        name,
        title=title,
        episodes=[{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
        characters={"阿岚": {"description": "主角"}},
    )
    write_artifact(project_dir, "storyboards/E1S01.png")
    write_registered_script(
        project_dir,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "drama",
            "scenes": [
                {
                    "scene_id": "E1S01",
                    "duration_seconds": 6,
                    "characters_in_scene": ["阿岚"],
                    "image_prompt": "p",
                    "video_prompt": "v",
                    "generated_assets": {"storyboard_image": "storyboards/E1S01.png"},
                }
            ],
        },
    )
    register_produced_artifacts(project_dir)
    return project_dir


def test_projects_list_cache_hit_and_invalidation_paths(tmp_path, monkeypatch):
    clear_project_list_cache()
    pm = ProjectManager(tmp_path)
    project_dir = _seed_project(pm, "alpha", title="Alpha v1")
    script_path = project_dir / "scripts" / "episode_1.json"
    project_file = project_dir / "project.json"

    script_reads = _count_content_reads(monkeypatch, script_path)
    project_reads_counter = _count_content_reads(monkeypatch, project_file)

    with build_projects_client(monkeypatch, pm) as client:
        # 1) Cold miss reads disk once
        r1 = client.get("/api/v1/projects")
        assert r1.status_code == 200
        etag1 = r1.headers.get("etag")
        assert etag1 is not None
        assert r1.headers.get("cache-control") == "no-cache"
        assert "Accept-Language" in (r1.headers.get("vary") or "")
        assert script_reads["content_reads"] == 1
        assert project_reads_counter["content_reads"] >= 1
        reads_after_cold = (script_reads["content_reads"], project_reads_counter["content_reads"])

        # 2) Warm hit serves cached entry with 0 additional script/project reads
        r2 = client.get("/api/v1/projects")
        assert r2.status_code == 200
        assert r2.json() == r1.json()
        assert r2.headers.get("etag") == etag1
        assert (script_reads["content_reads"], project_reads_counter["content_reads"]) == reads_after_cold

        # 3) Conditional GET with If-None-Match -> 304 Not Modified (0 bytes)
        r304 = client.get("/api/v1/projects", headers={"If-None-Match": etag1})
        assert r304.status_code == 304
        assert r304.content == b""
        assert r304.headers.get("etag") == etag1
        # Weak ETag prefix also matches per RFC 9110
        r304_weak = client.get("/api/v1/projects", headers={"If-None-Match": f"W/{etag1}"})
        assert r304_weak.status_code == 304

        # 4) Invalidate on project.json write
        pm.update_project("alpha", lambda p: p.update(title="Alpha v2"))
        r3 = client.get("/api/v1/projects", headers={"If-None-Match": etag1})
        assert r3.status_code == 200
        assert r3.json()["projects"][0]["title"] == "Alpha v2"
        etag2 = r3.headers["etag"]
        assert etag2 != etag1

        # 5) Invalidate on script edit
        script_data = json.loads(script_path.read_text(encoding="utf-8"))
        script_data["scenes"].append(
            {
                "scene_id": "E1S02",
                "duration_seconds": 5,
                "characters_in_scene": [],
                "image_prompt": "p2",
                "video_prompt": "v2",
                "generated_assets": {},
            }
        )
        script_path.write_text(json.dumps(script_data, ensure_ascii=False), encoding="utf-8")
        r4 = client.get("/api/v1/projects", headers={"If-None-Match": etag2})
        assert r4.status_code == 200
        assert r4.json()["projects"][0]["status"]["pipeline"]["shots"] == 2
        etag3 = r4.headers["etag"]
        assert etag3 != etag2

        # 6) Invalidate on .last_activity write
        future = datetime.now(UTC) + timedelta(minutes=5)
        (project_dir / ".last_activity").write_text(future.isoformat(), encoding="utf-8")
        r5 = client.get("/api/v1/projects", headers={"If-None-Match": etag3})
        assert r5.status_code == 200
        assert r5.json()["projects"][0]["last_activity_at"] == future.isoformat()
        etag4 = r5.headers["etag"]
        assert etag4 != etag3

        # 7) Invalidate on manifest write
        manifest = ProjectArtifactManifestAdapter(project_dir)
        entries = dict(manifest.snapshot_entries())
        entries.pop(ArtifactKey.episode_storyboard(1, "E1S01"), None)
        manifest.replace_entries_atomically(entries)
        r6 = client.get("/api/v1/projects", headers={"If-None-Match": etag4})
        assert r6.status_code == 200
        assert r6.json()["projects"][0]["status"]["pipeline"]["storyboards"]["ready"] == 0
        etag5 = r6.headers["etag"]
        assert etag5 != etag4

        # 8) Invalidate on in-place cover thumbnail mtime change
        cover = project_dir / "storyboards" / "E1S01.png"
        cover.write_bytes(b"updated-cover-bytes")
        new_ns = cover.stat().st_mtime_ns + 5_000_000_000
        os.utime(cover, ns=(new_ns, new_ns))
        r7 = client.get("/api/v1/projects", headers={"If-None-Match": etag5})
        assert r7.status_code == 200
        assert f"?v={new_ns}" in r7.json()["projects"][0]["thumbnail"]


def test_project_last_activity_skips_versions_directory(tmp_path):
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    base_ts = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    active = project_dir / "storyboards" / "E1S01.png"
    active.parent.mkdir(parents=True)
    active.write_bytes(b"img")
    os.utime(active, (base_ts.timestamp(), base_ts.timestamp()))

    # Historical versions/ file with newer mtime must be ignored
    versions_file = project_dir / "versions" / "storyboards" / "E1S01_v1.png"
    versions_file.parent.mkdir(parents=True)
    versions_file.write_bytes(b"old")
    newer_ts = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
    os.utime(versions_file, (newer_ts.timestamp(), newer_ts.timestamp()))

    activity = project_last_activity_at(project_dir, {}, ())
    assert activity == base_ts


def test_projects_list_huge_account_100_projects_and_304(tmp_path, monkeypatch):
    clear_project_list_cache()
    pm = ProjectManager(tmp_path)
    for idx in range(100):
        name = f"proj-{idx:03d}"
        pdir = pm.projects_dir / name
        pdir.mkdir(parents=True, exist_ok=True)
        ts = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=idx)
        (pdir / "project.json").write_text(
            json.dumps(
                {
                    "schema_version": 23,
                    "name": name,
                    "title": f"Project {idx}",
                    "style": "anime",
                    "content_mode": "drama",
                    "generation_mode": "storyboard",
                    "metadata": {"updated_at": ts.isoformat()},
                    "characters": {},
                    "scenes": {},
                    "props": {},
                    "products": {},
                    "episodes": [],
                }
            ),
            encoding="utf-8",
        )
        os.utime(pdir / "project.json", (ts.timestamp(), ts.timestamp()))

    with build_projects_client(monkeypatch, pm) as client:
        r1 = client.get("/api/v1/projects")
        assert r1.status_code == 200
        body = r1.json()["projects"]
        assert len(body) == 100
        assert body[0]["name"] == "proj-099"
        assert body[-1]["name"] == "proj-000"

        etag = r1.headers["etag"]
        r2 = client.get("/api/v1/projects", headers={"If-None-Match": etag})
        assert r2.status_code == 304
        assert r2.content == b""


async def test_projects_list_concurrent_mutation_never_caches_stale_data(tmp_path, monkeypatch):
    """If a write lands mid-read while listing projects, the cache skips storing the torn entry
    and the very next request observes the new title and new ETag."""
    clear_project_list_cache()
    pm = ProjectManager(tmp_path)
    _seed_project(pm, "race", title="Before")

    original_load = pm.load_project
    mutated = False

    def racing_load(name: str):
        nonlocal mutated
        data = original_load(name)
        if not mutated and name == "race":
            mutated = True
            pm.update_project("race", lambda p: p.update(title="After"))
            record_project_activity(pm.get_project_path("race"))
        return data

    sync_client = build_projects_client(monkeypatch, pm)
    override(sync_client, project_reads, lambda: RequestCoalescer())

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=sync_client.app), base_url="http://test"
    ) as client:
        with patch.object(pm, "load_project", side_effect=racing_load):
            r_mid = await client.get("/api/v1/projects")
            assert r_mid.status_code == 200
            etag_mid = r_mid.headers["etag"]

        # Next request after reconnect / mutation must NOT return 304 for stale "Before"
        r_after = await client.get("/api/v1/projects", headers={"If-None-Match": etag_mid})
        assert r_after.status_code == 200
        assert r_after.json()["projects"][0]["title"] == "After"
        assert r_after.headers["etag"] != etag_mid
