"""Tests for GET /api/v1/projects ETag/304, freshness on in-place overwrites, and versions/ exclusion."""

import asyncio
import json
import os
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from lib.artifacts.artifact_manifest import ArtifactKey
from lib.artifacts.manifest_storage import ProjectArtifactManifestAdapter
from lib.artifacts.rendered_artifact import timeline_renders_dir
from lib.edit_timeline.service import EditTimelineService
from lib.i18n import _
from lib.project.project_activity import record_project_activity
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_failure import clear_migration_failure, record_migration_failure
from lib.project.project_summary import ProjectSummaryService
from lib.project.revision_store import RevisionAuthor
from server.services.project.lobby_cache import (
    ProjectLobbyCache,
    clear_project_lobby_cache,
    invalidate_project_lobby_cache,
)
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


def test_projects_list_cache_hit_and_304_short_circuit_skips_project_summary(tmp_path, monkeypatch):
    clear_project_lobby_cache()
    pm = ProjectManager(tmp_path)
    _seed_project(pm, "alpha", title="Alpha")
    _seed_project(pm, "beta", title="Beta")

    called_projects: list[str] = []
    original_summary = ProjectSummaryService.get_project_summary

    def counted_summary(self, project_name: str, *args, **kwargs):
        called_projects.append(project_name)
        return original_summary(self, project_name, *args, **kwargs)

    with (
        patch.object(ProjectSummaryService, "get_project_summary", counted_summary),
        build_projects_client(monkeypatch, pm) as client,
    ):
        # Cold request computes both projects once.
        r1 = client.get("/api/v1/projects")
        assert r1.status_code == 200
        assert sorted(called_projects) == ["alpha", "beta"]
        etag1 = r1.headers["etag"]

        # Warm 304 short-circuits without calling get_project_summary at all.
        called_projects.clear()
        r_304 = client.get("/api/v1/projects", headers={"If-None-Match": etag1})
        assert r_304.status_code == 304
        assert r_304.content == b""
        assert r_304.headers["etag"] == etag1
        assert called_projects == []

        # Warm 200 reuses pre-encoded response without calling get_project_summary.
        r_warm = client.get("/api/v1/projects")
        assert r_warm.status_code == 200
        assert r_warm.headers["etag"] == etag1
        assert r_warm.content == r1.content
        assert called_projects == []

        # Mutating only alpha recomputes ONLY alpha; beta stays a cache hit.
        pm.update_project("alpha", lambda p: p.update(title="Alpha Updated"))
        r_partial = client.get("/api/v1/projects", headers={"If-None-Match": etag1})
        assert r_partial.status_code == 200
        assert r_partial.headers["etag"] != etag1
        assert called_projects == ["alpha"]
        titles = {p["name"]: p["title"] for p in r_partial.json()["projects"]}
        assert titles == {"alpha": "Alpha Updated", "beta": "Beta"}

        # Next 304 with the refreshed ETag again does zero summary work.
        called_projects.clear()
        r_304_again = client.get("/api/v1/projects", headers={"If-None-Match": r_partial.headers["etag"]})
        assert r_304_again.status_code == 304
        assert called_projects == []


def test_projects_list_invalidates_on_lifecycle_and_external_disk_changes(tmp_path, monkeypatch):
    clear_project_lobby_cache()
    pm = ProjectManager(tmp_path)
    alpha_dir = _seed_project(pm, "alpha", title="Alpha")

    with build_projects_client(monkeypatch, pm) as client:
        r0 = client.get("/api/v1/projects")
        assert r0.status_code == 200
        assert [p["name"] for p in r0.json()["projects"]] == ["alpha"]
        etag = r0.headers["etag"]

        # 1) Create a new project -> immediately visible & new ETag
        beta_dir = _seed_project(pm, "beta", title="Beta")
        r_create = client.get("/api/v1/projects", headers={"If-None-Match": etag})
        assert r_create.status_code == 200
        assert {p["name"] for p in r_create.json()["projects"]} == {"alpha", "beta"}
        etag = r_create.headers["etag"]

        # 2) External deletion of a registered artifact file -> storyboards ready drops to 0
        (alpha_dir / "storyboards" / "E1S01.png").unlink()
        r_unlink = client.get("/api/v1/projects", headers={"If-None-Match": etag})
        assert r_unlink.status_code == 200
        alpha_row = next(p for p in r_unlink.json()["projects"] if p["name"] == "alpha")
        assert alpha_row["status"]["pipeline"]["storyboards"]["ready"] == 0
        etag = r_unlink.headers["etag"]

        # 3) .last_activity ledger write -> updates last_activity_at
        record_project_activity(alpha_dir)
        future_activity = datetime.now(UTC) + timedelta(minutes=30)
        (alpha_dir / ".last_activity").write_text(future_activity.isoformat(), encoding="utf-8")
        r_act = client.get("/api/v1/projects", headers={"If-None-Match": etag})
        assert r_act.status_code == 200
        alpha_row = next(p for p in r_act.json()["projects"] if p["name"] == "alpha")
        assert abs((datetime.fromisoformat(alpha_row["last_activity_at"]) - future_activity).total_seconds()) < 1.0
        etag = r_act.headers["etag"]

        # 4) Edit timeline created -> pipeline edit clips reflects new document
        asyncio.run(
            EditTimelineService(pm).create_from_script(
                "beta",
                episode=1,
                name="Cut 1",
                author=RevisionAuthor(kind="creator", user_id="u1"),
            )
        )
        r_tl = client.get("/api/v1/projects", headers={"If-None-Match": etag})
        assert r_tl.status_code == 200
        beta_row = next(p for p in r_tl.json()["projects"] if p["name"] == "beta")
        assert beta_row["status"]["pipeline"]["edit"]["clips"] == 1
        etag = r_tl.headers["etag"]

        # 5) .migration_failure.json added -> needs_repair=True and locale-aware repair_reason
        record_migration_failure(alpha_dir, RuntimeError("broken scripts/episode_1.json"), schema_version=23)
        r_fail_zh = client.get("/api/v1/projects", headers={"If-None-Match": etag, "Accept-Language": "zh"})
        assert r_fail_zh.status_code == 200
        alpha_zh = next(p for p in r_fail_zh.json()["projects"] if p["name"] == "alpha")
        assert alpha_zh["status"]["needs_repair"] is True
        r_fail_en = client.get("/api/v1/projects", headers={"Accept-Language": "en"})
        assert r_fail_en.status_code == 200
        alpha_en = next(p for p in r_fail_en.json()["projects"] if p["name"] == "alpha")
        assert alpha_en["status"]["needs_repair"] is True
        assert alpha_en["status"]["repair_reason"] != alpha_zh["status"]["repair_reason"]
        clear_migration_failure(alpha_dir)
        r_repaired = client.get("/api/v1/projects", headers={"If-None-Match": r_fail_zh.headers["etag"]})
        assert r_repaired.status_code == 200
        alpha_repaired = next(p for p in r_repaired.json()["projects"] if p["name"] == "alpha")
        assert alpha_repaired["status"]["needs_repair"] is False
        etag = r_repaired.headers["etag"]

        # 6) Delete project directory -> removed from lobby list immediately
        shutil.rmtree(beta_dir)
        r_del = client.get("/api/v1/projects", headers={"If-None-Match": etag})
        assert r_del.status_code == 200
        assert [p["name"] for p in r_del.json()["projects"]] == ["alpha"]


def test_projects_list_cache_isolates_data_root_switches(tmp_path, monkeypatch):
    clear_project_lobby_cache()
    root_a = tmp_path / "root-a"
    root_b = tmp_path / "root-b"
    pm_a = ProjectManager(root_a)
    pm_b = ProjectManager(root_b)
    _seed_project(pm_a, "demo", title="From Root A")
    _seed_project(pm_b, "demo", title="From Root B")

    with build_projects_client(monkeypatch, pm_a) as client_a:
        r_a1 = client_a.get("/api/v1/projects")
        assert r_a1.status_code == 200
        assert r_a1.json()["projects"][0]["title"] == "From Root A"
        etag_a = r_a1.headers["etag"]

    with build_projects_client(monkeypatch, pm_b) as client_b:
        r_b = client_b.get("/api/v1/projects", headers={"If-None-Match": etag_a})
        assert r_b.status_code == 200
        assert r_b.json()["projects"][0]["title"] == "From Root B"
        assert r_b.headers["etag"] != etag_a

    with build_projects_client(monkeypatch, pm_a) as client_a_again:
        r_a2 = client_a_again.get("/api/v1/projects", headers={"If-None-Match": etag_a})
        assert r_a2.status_code == 304
        assert r_a2.content == b""


def test_projects_list_catches_same_size_same_tick_inplace_overwrite_and_promotes_when_settled(tmp_path, monkeypatch):
    pm = ProjectManager(tmp_path)
    alpha_dir = _seed_project(pm, "alpha", title="Alpha v1")
    project_file = alpha_dir / "project.json"
    orig_stat = os.lstat(project_file)
    now_ns = [max(orig_stat.st_mtime_ns, orig_stat.st_ctime_ns) + 50_000_000]  # 50 ms after write (unsettled)
    cache = ProjectLobbyCache(clock_ns=lambda: now_ns[0])
    summaries = ProjectSummaryService(pm)

    # Simulate a coarse-timestamp filesystem where an in-place same-size overwrite leaves lstat unchanged.
    real_lstat = os.lstat
    pinned_path = str(project_file)

    def coarse_lstat(path, *args, **kwargs):
        if str(path) == pinned_path:
            return orig_stat
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr("server.services.project.lobby_cache.os.lstat", coarse_lstat)

    resp1 = cache.list_response(manager=pm, summaries=summaries, locale="zh", translate=_)
    assert json.loads(resp1.body)["projects"][0]["title"] == "Alpha v1"

    # Unchanged unsettled hit still skips get_project_summary.
    with patch.object(ProjectSummaryService, "get_project_summary", side_effect=AssertionError("should hit cache")):
        resp1_hit = cache.list_response(manager=pm, summaries=summaries, locale="zh", translate=_)
    assert resp1_hit.etag == resp1.etag

    # Same-size in-place overwrite with pinned lstat (same size, mtime, ctime, inode).
    raw_v1 = project_file.read_bytes()
    raw_v2 = raw_v1.replace(b'"Alpha v1"', b'"Alpha v2"')
    assert len(raw_v2) == len(raw_v1)
    with project_file.open("r+b") as handle:
        handle.write(raw_v2)

    resp2 = cache.list_response(manager=pm, summaries=summaries, locale="zh", translate=_)
    assert resp2.etag != resp1.etag
    assert json.loads(resp2.body)["projects"][0]["title"] == "Alpha v2"

    # Advance clock past the 2s settle window -> next hit promotes entry to settled (unsettled_files == ()).
    now_ns[0] += 5_000_000_000
    with patch.object(ProjectSummaryService, "get_project_summary", side_effect=AssertionError("should hit cache")):
        resp2_settled = cache.list_response(manager=pm, summaries=summaries, locale="zh", translate=_)
    assert resp2_settled.etag == resp2.etag
    root_key = os.path.realpath(pm.projects_dir)
    assert cache._projects[(root_key, "alpha")].unsettled_files == ()


def test_projects_list_invalidates_on_nested_subdir_and_render_mutations(tmp_path, monkeypatch):
    clear_project_lobby_cache()
    pm = ProjectManager(tmp_path)
    alpha_dir = _seed_project(pm, "alpha", title="Alpha")
    timeline_readout = asyncio.run(
        EditTimelineService(pm).create_from_script(
            "alpha",
            episode=1,
            name="Cut 1",
            author=RevisionAuthor(kind="creator", user_id="u1"),
        )
    )
    timeline_id = timeline_readout.timeline.id

    with build_projects_client(monkeypatch, pm) as client:
        r1 = client.get("/api/v1/projects")
        assert r1.status_code == 200
        assert r1.json()["projects"][0]["status"]["pipeline"]["state"] == "in_progress"
        etag1 = r1.headers["etag"]

        # 1) Add file in nested subdirectory under storyboards/ -> invalidates & updates last_activity_at
        nested = alpha_dir / "storyboards" / "ep1" / "extra.png"
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_bytes(b"nested-img")
        future_ts = datetime.now(UTC) + timedelta(minutes=20)
        os.utime(nested, (future_ts.timestamp(), future_ts.timestamp()))
        r2 = client.get("/api/v1/projects", headers={"If-None-Match": etag1})
        assert r2.status_code == 200
        assert r2.headers["etag"] != etag1
        assert (
            abs((datetime.fromisoformat(r2.json()["projects"][0]["last_activity_at"]) - future_ts).total_seconds())
            < 1.0
        )
        etag2 = r2.headers["etag"]

        # 2) Delete file in nested subdirectory -> invalidates immediately
        nested.unlink()
        r3 = client.get("/api/v1/projects", headers={"If-None-Match": etag2})
        assert r3.status_code == 200
        assert r3.headers["etag"] != etag2
        etag3 = r3.headers["etag"]

        # 3) Write final_cut + .render.json under renders/episode_1/<tl_id>/ -> pipeline state becomes exported
        render_dir = alpha_dir / timeline_renders_dir(1, timeline_id)
        render_dir.mkdir(parents=True, exist_ok=True)
        (render_dir / "final_cut.no_subtitles.mp4").write_bytes(b"mp4")
        (render_dir / "final_cut.no_subtitles.render.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "rendered_at": datetime.now(UTC).isoformat(),
                    "basis_digest": "sha256-v1:" + "0" * 64,
                }
            ),
            encoding="utf-8",
        )
        r4 = client.get("/api/v1/projects", headers={"If-None-Match": etag3})
        assert r4.status_code == 200
        assert r4.headers["etag"] != etag3
        assert r4.json()["projects"][0]["status"]["pipeline"]["state"] == "exported"


def test_projects_list_corrupt_project_json_recovery_and_symlink_not_cached(tmp_path, monkeypatch):
    clear_project_lobby_cache()
    pm = ProjectManager(tmp_path)
    alpha_dir = _seed_project(pm, "alpha", title="Healthy")
    project_file = alpha_dir / "project.json"
    healthy_bytes = project_file.read_bytes()

    with build_projects_client(monkeypatch, pm) as client:
        r1 = client.get("/api/v1/projects")
        assert r1.status_code == 200
        assert r1.json()["projects"][0]["title"] == "Healthy"
        etag1 = r1.headers["etag"]

        # Corrupt project.json -> fallback row returned and never cached.
        project_file.write_text("{corrupt json", encoding="utf-8")
        r_bad = client.get("/api/v1/projects", headers={"If-None-Match": etag1})
        assert r_bad.status_code == 200
        assert r_bad.json()["projects"][0]["title"] == ""
        assert r_bad.json()["projects"][0]["status"] == {}

        # Restore valid project.json -> immediately recovers healthy payload.
        project_file.write_bytes(healthy_bytes)
        r_ok = client.get("/api/v1/projects", headers={"If-None-Match": r_bad.headers["etag"]})
        assert r_ok.status_code == 200
        assert r_ok.json()["projects"][0]["title"] == "Healthy"

    # A project containing a symlinked watched file must never be pinned in the lobby cache.
    sym_root = tmp_path / "sym-root"
    sym_pm = ProjectManager(sym_root)
    sym_dir = _seed_project(sym_pm, "linked", title="Target v1")
    outside = tmp_path / "outside_activity"
    ts_v1 = datetime.now(UTC) + timedelta(hours=1)
    ts_v2 = datetime.now(UTC) + timedelta(hours=2)
    outside.write_text(ts_v1.isoformat(), encoding="utf-8")
    (sym_dir / ".last_activity").symlink_to(outside)

    sym_cache = ProjectLobbyCache()
    sym_summaries = ProjectSummaryService(sym_pm)
    r_sym1 = sym_cache.list_response(manager=sym_pm, summaries=sym_summaries, locale="zh", translate=_)
    assert sym_cache.project_count == 0
    assert sym_cache.response_count == 0

    outside.write_text(ts_v2.isoformat(), encoding="utf-8")
    r_sym2 = sym_cache.list_response(manager=sym_pm, summaries=sym_summaries, locale="zh", translate=_)
    assert r_sym2.etag != r_sym1.etag


def test_project_lobby_cache_bounds_and_explicit_invalidation(tmp_path):
    pm = ProjectManager(tmp_path)
    for name in ("p1", "p2", "p3", "p4"):
        _seed_project(pm, name, title=name.upper())
    summaries = ProjectSummaryService(pm)

    # 1) Project entry LRU bound
    bounded_projects = ProjectLobbyCache(project_limit=2, response_limit=4)
    bounded_projects.list_response(manager=pm, summaries=summaries, locale="zh", translate=_)
    assert bounded_projects.project_count == 2

    # 2) Response count bound across many locales
    bounded_responses = ProjectLobbyCache(project_limit=10, response_limit=2)
    for loc in ("zh", "en", "ja", "ko"):
        bounded_responses.list_response(manager=pm, summaries=summaries, locale=loc, translate=_)
    assert bounded_responses.response_count == 2

    # 3) Response byte budget bound + oversized response rejection
    sample = bounded_responses.list_response(manager=pm, summaries=summaries, locale="zh", translate=_)
    body_len = len(sample.body)
    byte_bounded = ProjectLobbyCache(project_limit=10, response_limit=10, response_max_bytes=body_len + 10)
    byte_bounded.list_response(manager=pm, summaries=summaries, locale="zh", translate=_)
    byte_bounded.list_response(manager=pm, summaries=summaries, locale="en", translate=_)
    assert byte_bounded.response_count == 1
    assert byte_bounded.response_bytes == body_len

    too_small = ProjectLobbyCache(project_limit=10, response_limit=10, response_max_bytes=body_len - 1)
    too_small.list_response(manager=pm, summaries=summaries, locale="zh", translate=_)
    assert too_small.response_count == 0
    assert too_small.response_bytes == 0

    # 4) Explicit invalidation evicts only the named project + root responses
    bounded_responses.invalidate(pm.projects_dir, "p1")
    assert bounded_responses.project_count == 3
    assert bounded_responses.response_count == 0
    invalidate_project_lobby_cache(pm.projects_dir)
