"""Tests for SQLiteHistory bulk queries, read_session safety, work-file fast paths, and planner batching."""

import hashlib
import json
import os
import shutil
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lib.artifacts.artifact_activation import (
    ensure_imported_artifact_target_state,
    snapshot_preserved_artifact_manifest,
)
from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
    ArtifactBasis,
    ArtifactKey,
    ArtifactManifestEntry,
    ArtifactRegistrationError,
    ProjectArtifactManifestAdapter,
)
from lib.artifacts.artifact_planner import TargetStatePlanner
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.artifacts.version_manager import MANUAL_UPLOAD_VERSION_SOURCE, VersionManager
from lib.edit_timeline.model import (
    ClipTrim,
    EditClip,
    EditTimelineContent,
    EditTimelineDocument,
    RevisionAuthor,
    ShotClipSource,
    TimelineRevision,
)
from lib.edit_timeline.preview import preview_media
from lib.edit_timeline.sources import episode_sources, load_episode_script_units
from lib.material.storage import ObjectLocator
from lib.material.work_files import absent_work_file_digest, remote_work_file_digests
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.project.resource_paths import resource_relative_path, version_snapshot_relative_path


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_sqlite_bulk_queries_match_single_key_semantics_and_order(tmp_path: Path) -> None:
    store = SQLiteHistory(tmp_path)
    store.create(
        {
            "videos": {
                "E1S01": {
                    "current_version": 2,
                    "versions": [
                        {"version": 1, "file": "versions/videos/E1S01_v1.mp4", "prompt": "v1"},
                        {"version": 2, "file": "versions/videos/E1S01_v2.mp4", "prompt": "v2"},
                    ],
                },
                "E1S02": {
                    "current_version": 0,
                    "versions": [{"version": 1, "file": "versions/videos/E1S02_v1.mp4", "prompt": "old"}],
                },
            },
            "characters": {
                "Caf\u00e9": {
                    "current_version": 1,
                    "versions": [{"version": 1, "file": "versions/characters/cafe_v1.png", "prompt": "nfc"}],
                },
                "Cafe\u0301": {
                    "current_version": 1,
                    "versions": [{"version": 1, "file": "versions/characters/cafe_v2.png", "prompt": "nfd"}],
                },
            },
            "audio": {},
        }
    )

    assert store.current_records([]) == {}
    current = store.current_records([("videos", "E1S01"), ("videos", "E1S02"), ("videos", "missing")])
    assert set(current) == {("videos", "E1S01")}
    assert current[("videos", "E1S01")]["version"] == 2

    # selected_resources without proof_version returns only current_version record
    sel_none = store.selected_resources([("videos", "E1S01"), ("videos", "E1S02"), ("videos", "missing")])
    assert [r["version"] for r in sel_none["videos"]["E1S01"]["versions"]] == [2]
    assert sel_none["videos"]["E1S02"]["versions"] == []
    assert "missing" not in sel_none["videos"]

    # selected_resources with proof_version returns both proof_version and current_version in position order
    sel_proof = store.selected_resources([("videos", "E1S01"), ("videos", "E1S02")], proof_version=1)
    assert [r["version"] for r in sel_proof["videos"]["E1S01"]["versions"]] == [1, 2]
    assert [r["version"] for r in sel_proof["videos"]["E1S02"]["versions"]] == [1]

    # resources preserves requested key order and all versions
    batch = store.resources([("videos", "E1S02"), ("videos", "E1S01")])
    assert list(batch["videos"]) == ["E1S02", "E1S01"]
    assert [r["version"] for r in batch["videos"]["E1S01"]["versions"]] == [1, 2]

    # resources_by_equivalent matches Unicode-normalized asset-name variants
    eq = store.resources_by_equivalent([("characters", "Cafe\u0301")])
    assert set(eq["characters"]) == {"Caf\u00e9", "Cafe\u0301"}

    # snapshot preserves empty buckets and exact order
    snap = store.snapshot()
    assert list(snap) == ["videos", "characters", "audio"]
    assert snap["audio"] == {}


def test_list_media_locators_prefix_range_bounds_and_unicode(tmp_path: Path) -> None:
    store = SQLiteHistory(tmp_path)
    store.create({})
    d = _digest(b"img")
    loc_remote = ObjectLocator(connection_id=1, bucket="b", key="k1")
    store.put_media_locator("products/refs/a.png", digest=d, extension=".png", stored=loc_remote)
    store.put_media_locator("products/refs/中文.png", digest=d, extension=".png")
    store.put_media_locator("products/refs0/outside.png", digest=d, extension=".png", stored=loc_remote)
    store.put_media_locator("characters/refs/c.png", digest=d, extension=".png")

    prefixed = store.list_media_locators(prefix="products/refs/")
    assert [loc.path for loc in prefixed] == ["products/refs/a.png", "products/refs/中文.png"]

    remote_prefixed = store.list_media_locators(remote_only=True, prefix="products/refs/")
    assert [loc.path for loc in remote_prefixed] == ["products/refs/a.png"]

    unicode_prefixed = store.list_media_locators(prefix="products/refs/中")
    assert [loc.path for loc in unicode_prefixed] == ["products/refs/中文.png"]

    all_empty_prefix = store.list_media_locators(prefix="")
    assert len(all_empty_prefix) == 4


def test_version_manager_get_current_records_bulk_legacy_and_sqlite(tmp_path: Path) -> None:
    for use_sqlite in (False, True):
        proj = tmp_path / ("sqlite_proj" if use_sqlite else "legacy_proj")
        proj.mkdir()
        vm = VersionManager(proj)
        if use_sqlite:
            vm.enable_sqlite_history()
        src1 = proj / "s1.png"
        src1.write_bytes(b"png1")
        src2 = proj / "s2.mp4"
        src2.write_bytes(b"mp42")
        vm.add_version("storyboards", "E1S01", "p1", src1)
        vm.add_version("videos", "E1S01", "p2", src2)

        bulk = vm.get_current_records_bulk(
            [("storyboards", "E1S01"), ("videos", "E1S01"), ("audio", "E1S01"), ("storyboards", "E1S01")]
        )
        assert set(bulk) == {("storyboards", "E1S01"), ("videos", "E1S01")}
        assert bulk[("storyboards", "E1S01")]["prompt"] == "p1"
        assert bulk[("videos", "E1S01")]["prompt"] == "p2"


def test_read_session_handles_reentrancy_writes_replacement_and_delete(tmp_path: Path, monkeypatch) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    store = SQLiteHistory(proj)
    store.create(
        {
            "videos": {
                "E1S01": {"current_version": 1, "versions": [{"version": 1, "prompt": "v1"}]},
                "E1S02": {"current_version": 1, "versions": [{"version": 1, "prompt": "v1-2"}]},
            }
        }
    )

    connects = 0
    orig_connect = sqlite3.connect

    def counting_connect(*args, **kwargs):
        nonlocal connects
        connects += 1
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", counting_connect)

    with store.read_session():
        assert store.current_record(("videos", "E1S01"))["prompt"] == "v1"
        assert store.current_record(("videos", "E1S02"))["prompt"] == "v1-2"
        assert connects == 1

        # Re-entrant read while iterating a generator inside read_session must not fail
        seen_prompts = []
        for kind, name in store.resource_keys("videos"):
            rec = store.current_record((kind, name))
            assert rec is not None
            seen_prompts.append(rec["prompt"])
        assert seen_prompts == ["v1", "v1-2"]

        # Same-thread write inside read_session succeeds and is immediately visible
        store.append_selected(("videos", "E1S01"), {"version": 2, "prompt": "v2"})
        assert store.current_record(("videos", "E1S01"))["prompt"] == "v2"

        # Windows denies replacing an open SQLite file.
        if os.name == "posix":
            # Atomic DB file replacement mid-session is detected via (dev, ino) and reopens cleanly
            replacement_proj = tmp_path / "replacement"
            replacement_proj.mkdir()
            SQLiteHistory(replacement_proj).create(
                {"videos": {"E1S01": {"current_version": 3, "versions": [{"version": 3, "prompt": "replaced"}]}}}
            )
            os.replace(SQLiteHistory(replacement_proj).path, store.path)
            for suffix in ("-wal", "-shm"):
                Path(f"{store.path}{suffix}").unlink(missing_ok=True)
            assert store.current_record(("videos", "E1S01"))["prompt"] == "replaced"

    # After read_session exits, directory can be deleted and recreated cleanly (no held FDs)
    shutil.rmtree(proj)
    assert not proj.exists()
    proj.mkdir()
    SQLiteHistory(proj).create(
        {"videos": {"E1S01": {"current_version": 1, "versions": [{"version": 1, "prompt": "reborn"}]}}}
    )
    assert SQLiteHistory(proj).current_record(("videos", "E1S01"))["prompt"] == "reborn"


def test_read_session_concurrent_reads_and_writes(tmp_path: Path) -> None:
    store = SQLiteHistory(tmp_path)
    store.create({"videos": {"E1S01": {"current_version": 1, "versions": [{"version": 1, "prompt": "v1"}]}}})
    errors: list[BaseException] = []

    def reader(idx: int) -> None:
        try:
            with store.read_session():
                for _ in range(30):
                    recs = store.current_records([("videos", "E1S01")])
                    assert ("videos", "E1S01") in recs
                    _ = store.list_media_locators(prefix="products/refs/")
        except BaseException as exc:
            errors.append(exc)

    def writer() -> None:
        try:
            for v in range(2, 22):
                store.append_selected(("videos", "E1S01"), {"version": v, "prompt": f"v{v}"})
                store.put_media_locator(f"products/refs/p{v}.png", digest=_digest(f"p{v}".encode()), extension=".png")
        except BaseException as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=5) as pool:
        futs = [pool.submit(reader, i) for i in range(4)]
        futs.append(pool.submit(writer))
        for f in futs:
            f.result(timeout=15)
    assert errors == []
    assert store.current_record(("videos", "E1S01"))["version"] == 21


def test_manifest_rechecks_remote_shot_deleted_before_lock(tmp_path: Path, monkeypatch) -> None:
    store = SQLiteHistory(tmp_path)
    store.create({})
    shot = ("storyboards", "E1S01")
    store.append_selected(
        shot,
        {
            "version": 1,
            "file": "versions/storyboards/E1S01_v1.png",
            "content_version_id": "cv1",
            "content_digest": _digest(b"shot"),
            "storage": ObjectLocator(connection_id=1, bucket="b", key="shot").to_record(),
        },
    )
    adapter = ProjectArtifactManifestAdapter(tmp_path)
    path = resource_relative_path(*shot)
    entry = ArtifactManifestEntry(
        artifact_path=path, basis_digest=ArtifactBasis.build("shot", kind_version=1, inputs={}).digest
    )
    locked = adapter._locked

    def delete_before_lock():
        batch = store.resources([shot])
        del batch[shot[0]][shot[1]]
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(store.save, batch).result(timeout=10)
        return locked()

    monkeypatch.setattr(adapter, "_locked", delete_before_lock)
    with adapter.batch_inspect():
        assert adapter.inspect_artifact(path).present
        with pytest.raises(ArtifactRegistrationError, match="artifact is not present"):
            adapter.replace_entries_atomically({ArtifactKey.episode_storyboard(1, shot[1]): entry})
    assert not (tmp_path / MANIFEST_FILENAME).exists()


def test_absent_work_file_respects_racy_and_settled_cache(tmp_path: Path, monkeypatch) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "project.json").write_text(json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION}), encoding="utf-8")
    store = SQLiteHistory(proj)
    store.create({})

    connects = 0
    orig_connect = sqlite3.connect

    def counting_connect(*args, **kwargs):
        nonlocal connects
        connects += 1
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", counting_connect)

    # The stored extension can differ from the working file's suffix.
    d1 = _digest(b"portrait1")
    loc = ObjectLocator(connection_id=1, bucket="b", key="k_portrait")
    for path in ("characters/refs/portrait", "characters/refs/portrait.txt"):
        store.put_media_locator(path, digest=d1, extension=".png", stored=loc)
        assert absent_work_file_digest(proj, path) == d1

    # Racy-window freshly written update is immediately visible (never stale)
    d2 = _digest(b"portrait2")
    store.put_media_locator("characters/refs/portrait", digest=d2, extension=".png", stored=loc)
    assert absent_work_file_digest(proj, "characters/refs/portrait") == d2

    # Inside batch_inspect, 20 missing .png files only trigger 1 remote digest load
    adapter = ProjectArtifactManifestAdapter(proj)
    connects = 0
    with adapter.batch_inspect():
        for i in range(20):
            obs = adapter.inspect_artifact(f"storyboards/missing_{i}.png")
            assert not obs.present
    assert connects == 1

    # Only POSIX can reuse settled file stats without reading the SQLite revision.
    import lib.material.work_files as wf_mod

    real_time_ns = wf_mod.time.time_ns
    monkeypatch.setattr(wf_mod.time, "time_ns", lambda: real_time_ns() + 10_000_000_000)
    # Prime settled cache entry
    _ = remote_work_file_digests(proj)
    connects = 0
    for _ in range(10):
        assert remote_work_file_digests(proj)["characters/refs/portrait"] == d2
    assert connects == (0 if os.name == "posix" else 10)

    # Mutating the settled DB immediately invalidates the settled cache
    monkeypatch.setattr(wf_mod.time, "time_ns", real_time_ns)
    d3 = _digest(b"portrait3")
    store.put_media_locator("characters/refs/portrait", digest=d3, extension=".png", stored=loc)
    assert remote_work_file_digests(proj)["characters/refs/portrait"] == d3


def test_ensure_imported_fast_path_preserves_gap_backfill_and_toctou(tmp_path: Path) -> None:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    proj = pm.get_project_path("demo")
    png = b"\x89PNG\r\n\x1a\n" + b"X" * 64
    sb_rel = resource_relative_path("storyboards", "E1S01")
    sb_snap = version_snapshot_relative_path("storyboards", "E1S01", version=1, timestamp="20260101T000000")
    (proj / sb_rel).parent.mkdir(parents=True, exist_ok=True)
    (proj / sb_rel).write_bytes(png)
    (proj / sb_snap).parent.mkdir(parents=True, exist_ok=True)
    (proj / sb_snap).write_bytes(png)
    (proj / "scripts").mkdir(parents=True, exist_ok=True)
    # References a character whose sheet is missing -> gap-tolerant under v18+, refused under v17
    (proj / "scripts/episode_1.json").write_text(
        json.dumps(
            {
                "episode": 1,
                "scenes": [
                    {
                        "scene_id": "E1S01",
                        "duration_seconds": 3,
                        "image_prompt": "Alice stands here",
                        "characters_in_scene": ["Alice"],
                        "generated_assets": {"storyboard_image": sb_rel},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (proj / "project.json").write_text(
        json.dumps(
            {
                "name": "demo",
                "title": "Demo",
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "content_mode": "drama",
                "generation_mode": "storyboard",
                "style": "anime",
                "style_description": "",
                "characters": {
                    "Alice": {"name": "Alice", "description": "hero", "character_sheet": "characters/Alice.png"}
                },
                "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json", "title": "E1"}],
            }
        ),
        encoding="utf-8",
    )
    SQLiteHistory(proj).create(
        {
            "storyboards": {
                "E1S01": {
                    "current_version": 1,
                    "versions": [
                        {
                            "version": 1,
                            "file": sb_snap,
                            "prompt": "p",
                            "created_at": "2026-01-01T00:00:00Z",
                            "content_version_id": "cv1",
                            "content_digest": _digest(png),
                        }
                    ],
                }
            }
        }
    )

    plan = TargetStatePlanner(proj).plan()
    sb_key = ArtifactKey.episode_storyboard(1, "E1S01")
    ep_key = ArtifactKey.episode_script(1)
    assert sb_key in plan.entries
    assert ep_key in plan.entries

    # Case 1: preserved_manifest omits gap-tolerant storyboard -> gap backfill STILL runs and backfills it
    partial_preserved = snapshot_preserved_artifact_manifest(
        proj, {ep_key: plan.entries[ep_key]}, ships_unselected_versions=True
    )
    ensure_imported_artifact_target_state(proj, preserved_manifest=partial_preserved)
    restored = ProjectArtifactManifestAdapter(proj).snapshot_entries()
    assert sb_key in restored
    assert ep_key in restored

    # Case 2: full preserved_manifest where formal bytes were tampered -> rejected
    full_preserved = snapshot_preserved_artifact_manifest(proj, plan.entries, ships_unselected_versions=True)
    (proj / sb_rel).write_bytes(png + b"tampered")
    with pytest.raises(ValueError, match="does not match its claims"):
        ensure_imported_artifact_target_state(proj, preserved_manifest=full_preserved)


def test_preview_media_and_episode_sources_use_single_sqlite_connect(tmp_path: Path, monkeypatch) -> None:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    proj = pm.get_project_path("demo")
    mp4 = b"\x00\x00\x00\x18ftypmp42" + b"V" * 256
    wav = b"RIFF" + b"W" * 128
    history_records: dict[str, dict] = {"videos": {}, "audio": {}, "storyboards": {}}
    scenes = []
    for i in range(1, 21):
        sid = f"E1S{i:02d}"
        v_rel = resource_relative_path("videos", sid)
        a_rel = resource_relative_path("audio", sid)
        v_snap = version_snapshot_relative_path("videos", sid, version=1, timestamp="20260101T000000")
        a_snap = version_snapshot_relative_path("audio", sid, version=1, timestamp="20260101T000000")
        for p, data in ((v_rel, mp4), (v_snap, mp4), (a_rel, wav), (a_snap, wav)):
            (proj / p).parent.mkdir(parents=True, exist_ok=True)
            (proj / p).write_bytes(data)
        scenes.append(
            {
                "scene_id": sid,
                "duration_seconds": 3,
                "narration": f"Line {i}.",
                "generated_assets": {"video_clip": v_rel, "narration_audio": a_rel},
            }
        )
        history_records["videos"][sid] = {
            "current_version": 1,
            "versions": [
                {
                    "version": 1,
                    "file": v_snap,
                    "prompt": "",
                    "source": MANUAL_UPLOAD_VERSION_SOURCE,
                    "created_at": "2026-01-01T00:00:00Z",
                    "content_version_id": f"cv_v_{i}",
                    "content_digest": _digest(mp4),
                    "media": {"video_us": 3_000_000, "has_audio": True, "audio_us": 3_000_000},
                }
            ],
        }
        history_records["audio"][sid] = {
            "current_version": 1,
            "versions": [
                {
                    "version": 1,
                    "file": a_snap,
                    "prompt": "a",
                    "created_at": "2026-01-01T00:00:00Z",
                    "content_version_id": f"cv_a_{i}",
                    "content_digest": _digest(wav),
                    "media": {"audio_us": 2_000_000},
                }
            ],
        }
    (proj / "scripts").mkdir(parents=True, exist_ok=True)
    (proj / "scripts/episode_1.json").write_text(json.dumps({"episode": 1, "scenes": scenes}), encoding="utf-8")
    project = {
        "name": "demo",
        "title": "Demo",
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "content_mode": "drama",
        "generation_mode": "storyboard",
        "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json", "title": "E1"}],
    }
    (proj / "project.json").write_text(json.dumps(project), encoding="utf-8")
    SQLiteHistory(proj).create(history_records)

    connects = 0
    orig_connect = sqlite3.connect

    def counting_connect(*args, **kwargs):
        nonlocal connects
        connects += 1
        return orig_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", counting_connect)

    script_units = load_episode_script_units(pm, "demo", 1)
    sources = episode_sources(pm, "demo", script_units, {u.unit_id for u in script_units.units})
    assert len(sources.media) == 20
    assert connects == 1

    clips = tuple(
        EditClip(
            id=f"c{i}",
            source=ShotClipSource(unit_id=f"E1S{i:02d}"),
            trim=ClipTrim(in_us=0, out_us=3_000_000),
            source_volume=1.0,
        )
        for i in range(1, 21)
    )
    rev = TimelineRevision(
        number=1,
        created_at="2026-01-01T00:00:00Z",
        author=RevisionAuthor(kind="creator"),
        summary="s",
        content=EditTimelineContent(clips=clips),
    )
    doc = EditTimelineDocument(
        id="tl-abcdef01",
        episode=1,
        name="T",
        created_at="2026-01-01T00:00:00Z",
        next_clip_number=21,
        latest=rev,
    )
    connects = 0
    preview = preview_media(
        proj, project, doc, rev, script_units.kind, {s["scene_id"]: s for s in scenes}, images_only=False
    )
    assert len(preview.schedule.clips) == 20
    assert connects == 1


def test_legacy_db_without_media_locator_table_and_corrupted_media_file(tmp_path: Path) -> None:
    # Build a legacy SQLiteHistory database without media_locator/undo_media_locator tables
    legacy_dir = tmp_path / "legacy_db"
    legacy_dir.mkdir()
    store = SQLiteHistory(legacy_dir)
    store.create({"videos": {"E1S01": {"current_version": 1, "versions": [{"version": 1, "prompt": "ok"}]}}})
    with sqlite3.connect(store.path) as db:
        db.execute("DROP TABLE media_locator")
        db.execute("DROP TABLE undo_media_locator")
        db.commit()

    # Reads cleanly return empty/None even when media_locator tables are absent
    assert store.get_media_locator("products/refs/a.png") is None
    assert store.list_media_locators(prefix="products/") == []
    assert store.media_locators_by_content_id("cid_1") == []

    # A rolled-back write on a legacy DB must not poison the schema-ready cache
    with pytest.raises(RuntimeError, match="abort-before-commit"), store.connection():
        raise RuntimeError("abort-before-commit")
    assert store.get_media_locator("products/refs/a.png") is None

    # Explicit rollback also discards the DDL, despite normal context exit.
    with store.connection() as db:
        db.rollback()

    # Subsequent write lazily creates the tables and succeeds
    d = _digest(b"hello")
    written = store.put_media_locator("products/refs/a.png", digest=d, extension=".png")
    assert store.get_media_locator("products/refs/a.png") == written


def test_write_connection_keeps_full_durability_and_read_session_releases_wal_read_mark(tmp_path: Path) -> None:
    from lib.artifacts.sqlite_history import _read_sessions

    store = SQLiteHistory(tmp_path)
    store.create({"videos": {"E1S01": {"current_version": 1, "versions": [{"version": 1, "prompt": "v1"}]}}})

    # Write connections retain SQLite's FULL synchronous durability (2)
    with store.connection() as db:
        assert db.execute("PRAGMA synchronous").fetchone() == (2,)
        assert db.execute("PRAGMA cache_size").fetchone() == (-16000,)
        assert db.execute("PRAGMA temp_store").fetchone() == (2,)

    # Idle read_session leaves no open read transaction, sees cross-thread writes immediately, and never blocks WAL checkpoint
    with store.read_session():
        assert store.current_record(("videos", "E1S01"))["prompt"] == "v1"
        session = _read_sessions()[store._root_key()]
        assert session.conn is not None
        assert session.conn.in_transaction is False

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(
                store.append_selected,
                ("videos", "E1S01"),
                {"version": 2, "prompt": "cross-thread-v2"},
            ).result(timeout=10)

        # Next read inside the same read_session immediately sees the concurrent write
        assert store.current_record(("videos", "E1S01"))["prompt"] == "cross-thread-v2"
        assert session.conn.in_transaction is False

        # WAL checkpoint(TRUNCATE) from an independent connection is not blocked while read_session is idle
        with sqlite3.connect(store.path) as ckpt_db:
            busy, log_frames, checkpointed = ckpt_db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            assert busy == 0
            assert checkpointed == log_frames


def test_batch_work_file_cache_invalidates_on_write_and_project_json_change(tmp_path: Path, monkeypatch) -> None:
    import lib.material.work_files as wf_mod

    proj = tmp_path / "proj"
    proj.mkdir()
    project_json = proj / "project.json"
    project_json.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "characters": {"Alice": {"character_sheet": "characters/Alice.png"}},
            }
        ),
        encoding="utf-8",
    )
    store = SQLiteHistory(proj)
    d1 = _digest(b"v1")
    loc = ObjectLocator(connection_id=1, bucket="b", key="k1")
    store.create(
        {
            "characters": {
                "Alice": {
                    "current_version": 1,
                    "versions": [
                        {
                            "version": 1,
                            "file": "versions/characters/Alice_v1.png",
                            "content_version_id": "cv1",
                            "content_digest": d1,
                            "storage": loc.to_record(),
                        }
                    ],
                }
            }
        }
    )

    # Same-thread SQLite write inside batch_inspect immediately invalidates the batch digest snapshot
    adapter = ProjectArtifactManifestAdapter(proj)
    with adapter.batch_inspect():
        assert absent_work_file_digest(proj, "characters/Alice.png") == d1
        d2 = _digest(b"extra")
        store.put_media_locator("products/refs/extra.png", digest=d2, extension=".png", stored=loc)
        assert absent_work_file_digest(proj, "products/refs/extra.png") == d2

    # Settled cache invalidates immediately when project.json changes formal sheet path in place
    real_time_ns = wf_mod.time.time_ns
    monkeypatch.setattr(wf_mod.time, "time_ns", lambda: real_time_ns() + 10_000_000_000)
    assert remote_work_file_digests(proj)["characters/Alice.png"] == d1

    monkeypatch.setattr(wf_mod.time, "time_ns", real_time_ns)
    project_json.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "characters": {"Alice": {"character_sheet": "characters/Alice.jpg"}},
            }
        ),
        encoding="utf-8",
    )
    updated = remote_work_file_digests(proj)
    assert "characters/Alice.png" not in updated
    assert updated["characters/Alice.jpg"] == d1


def test_ensure_imported_selective_gap_backfill_and_mid_import_toctou_rejection(tmp_path: Path, monkeypatch) -> None:
    import lib.artifacts.artifact_activation as activation_mod

    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    proj = pm.get_project_path("demo")
    png = b"\x89PNG\r\n\x1a\n" + b"Y" * 64
    sb_rel = resource_relative_path("storyboards", "E1S01")
    sb_snap = version_snapshot_relative_path("storyboards", "E1S01", version=1, timestamp="20260101T000000")
    bob_rel = "characters/Bob.png"
    for rel in (sb_rel, sb_snap, bob_rel):
        (proj / rel).parent.mkdir(parents=True, exist_ok=True)
        (proj / rel).write_bytes(png)
    (proj / "scripts").mkdir(parents=True, exist_ok=True)
    # E1S01 references Alice whose sheet is missing -> gap-tolerant under v18+, refused under v17.
    # Bob has a complete non-gap asset sheet -> present in BOTH v17 and v18+.
    (proj / "scripts/episode_1.json").write_text(
        json.dumps(
            {
                "episode": 1,
                "scenes": [
                    {
                        "scene_id": "E1S01",
                        "duration_seconds": 3,
                        "image_prompt": "Alice stands here",
                        "characters_in_scene": ["Alice"],
                        "generated_assets": {"storyboard_image": sb_rel},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (proj / "project.json").write_text(
        json.dumps(
            {
                "name": "demo",
                "title": "Demo",
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "content_mode": "drama",
                "generation_mode": "storyboard",
                "style": "anime",
                "style_description": "",
                "characters": {
                    "Alice": {"name": "Alice", "description": "hero", "character_sheet": "characters/Alice.png"},
                    "Bob": {"name": "Bob", "description": "ally", "character_sheet": bob_rel},
                },
                "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json", "title": "E1"}],
            }
        ),
        encoding="utf-8",
    )
    SQLiteHistory(proj).create(
        {
            "storyboards": {
                "E1S01": {
                    "current_version": 1,
                    "versions": [
                        {
                            "version": 1,
                            "file": sb_snap,
                            "prompt": "p",
                            "created_at": "2026-01-01T00:00:00Z",
                            "content_version_id": "cv1",
                            "content_digest": _digest(png),
                        }
                    ],
                }
            }
        }
    )

    plan = TargetStatePlanner(proj).plan()
    ep_key = ArtifactKey.episode_script(1)
    sb_key = ArtifactKey.episode_storyboard(1, "E1S01")
    bob_key = ArtifactKey.asset_sheet("character", "Bob")
    assert sb_key in plan.entries
    assert bob_key in plan.entries

    # Omitting both sb_key (gap-tolerant) and bob_key (non-gap): ONLY sb_key is backfilled; bob_key stays unregistered
    partial = snapshot_preserved_artifact_manifest(proj, {ep_key: plan.entries[ep_key]}, ships_unselected_versions=True)
    ensure_imported_artifact_target_state(proj, preserved_manifest=partial)
    restored = ProjectArtifactManifestAdapter(proj).snapshot_entries()
    assert ep_key in restored
    assert sb_key in restored
    assert bob_key not in restored

    # Mid-import TOCTOU: if absent characters/Alice.png appears after planning, fast-path import MUST reject
    full = snapshot_preserved_artifact_manifest(proj, plan.entries, ships_unselected_versions=True)
    (proj / MANIFEST_FILENAME).unlink(missing_ok=True)
    orig_evidence = activation_mod._archived_content_evidence
    injected = False

    def inject_absent_file(*args, **kwargs):
        nonlocal injected
        if not injected:
            injected = True
            (proj / "characters/Alice.png").write_bytes(png)
        return orig_evidence(*args, **kwargs)

    monkeypatch.setattr(activation_mod, "_archived_content_evidence", inject_absent_file)
    with pytest.raises(RuntimeError, match="appeared after preflight"):
        ensure_imported_artifact_target_state(proj, preserved_manifest=full)
    assert not (proj / MANIFEST_FILENAME).exists()
