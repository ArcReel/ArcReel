"""Tests for GET /api/v1/projects ETag/304, freshness on in-place overwrites, and versions/ exclusion."""

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.manifest_storage import ProjectArtifactManifestAdapter
from lib.project.project_manager import ProjectManager
from server.services.project.project_activity import project_last_activity_at
from tests.integration.lib.episode_media_support import (
    register_produced_artifacts,
    write_artifact,
    write_registered_script,
)
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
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


def test_projects_list_etag_304_and_freshness_on_mutations_and_inplace_overwrites(tmp_path, monkeypatch):
    pm = ProjectManager(tmp_path)
    project_dir = _seed_project(pm, "alpha", title="Alpha v1")
    script_path = project_dir / "scripts" / "episode_1.json"

    # Seed a non-cover scene image so we can test in-place overwrite freshness
    scene_img = project_dir / "scenes" / "Room.png"
    scene_img.parent.mkdir(parents=True, exist_ok=True)
    scene_img.write_bytes(b"room-v1")

    with build_projects_client(monkeypatch, pm) as client:
        # 1) Initial response includes ETag & Cache-Control: no-cache
        r1 = client.get("/api/v1/projects")
        assert r1.status_code == 200
        etag1 = r1.headers.get("etag")
        assert etag1 is not None
        assert r1.headers.get("cache-control") == "no-cache"
        assert "Accept-Language" in (r1.headers.get("vary") or "")

        # 2) Conditional GET with If-None-Match -> 304 Not Modified (0 bytes)
        r304 = client.get("/api/v1/projects", headers={"If-None-Match": etag1})
        assert r304.status_code == 304
        assert r304.content == b""
        assert r304.headers.get("etag") == etag1
        assert client.get("/api/v1/projects", headers={"If-None-Match": f"W/{etag1}"}).status_code == 304

        # 3) In-place overwrite of non-cover content file updates last_activity_at & ETag
        future_room = datetime.now(UTC) + timedelta(minutes=10)
        scene_img.write_bytes(b"room-v2-inplace")
        os.utime(scene_img, (future_room.timestamp(), future_room.timestamp()))
        r_room = client.get("/api/v1/projects", headers={"If-None-Match": etag1})
        assert r_room.status_code == 200
        assert r_room.headers["etag"] != etag1
        returned_ts = datetime.fromisoformat(r_room.json()["projects"][0]["last_activity_at"])
        assert abs((returned_ts - future_room).total_seconds()) < 1.0
        etag2 = r_room.headers["etag"]

        # 4) In-place overwrite of cover file updates ?v=<mtime_ns> & ETag
        cover = project_dir / "storyboards" / "E1S01.png"
        cover.write_bytes(b"updated-cover-bytes")
        new_ns = cover.stat().st_mtime_ns + 5_000_000_000
        os.utime(cover, ns=(new_ns, new_ns))
        r_cover = client.get("/api/v1/projects", headers={"If-None-Match": etag2})
        assert r_cover.status_code == 200
        assert f"?v={new_ns}" in r_cover.json()["projects"][0]["thumbnail"]
        etag3 = r_cover.headers["etag"]
        assert etag3 != etag2

        # 5) project.json, script, and manifest mutations all refresh ETag immediately
        pm.update_project("alpha", lambda p: p.update(title="Alpha v2"))
        r_title = client.get("/api/v1/projects", headers={"If-None-Match": etag3})
        assert r_title.status_code == 200
        assert r_title.json()["projects"][0]["title"] == "Alpha v2"
        etag4 = r_title.headers["etag"]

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
        r_script = client.get("/api/v1/projects", headers={"If-None-Match": etag4})
        assert r_script.status_code == 200
        assert r_script.json()["projects"][0]["status"]["pipeline"]["shots"] == 2
        etag5 = r_script.headers["etag"]

        manifest = ProjectArtifactManifestAdapter(project_dir)
        entries = dict(manifest.snapshot_entries())
        entries.pop(ArtifactKey.episode_storyboard(1, "E1S01"), None)
        manifest.replace_entries_atomically(entries)
        r_manifest = client.get("/api/v1/projects", headers={"If-None-Match": etag5})
        assert r_manifest.status_code == 200
        assert r_manifest.json()["projects"][0]["status"]["pipeline"]["storyboards"]["ready"] == 0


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


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="requires tzset")
def test_naive_metadata_is_utc_even_on_non_utc_host(tmp_path, monkeypatch):
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", "UTC-8")
            time.tzset()
            project = {"metadata": {"updated_at": "2026-01-02T12:00:00"}}
            assert project_last_activity_at(tmp_path, project, ()) == datetime(2026, 1, 2, 12, tzinfo=UTC)
    finally:
        time.tzset()
