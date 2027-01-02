"""Regression tests for 10WH streaming trash downloads, bounded image uploads, SSE Last-Event-ID replay, and ETag/304."""

import asyncio
import contextlib
import dataclasses
import hashlib
import io
from typing import Any

import pytest
from fastapi import HTTPException, UploadFile

from lib.artifacts.artifact_activation import register_current_artifact
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.material.storage import ObjectLocator
from lib.material.work_files import MaterialFetchFailedError, RemoteWorkFile, open_archived_file_stream
from lib.project.project_change_hints import emit_project_change_batch
from lib.project.project_manager import ProjectManager
from server.routers.projects import files, project_events
from server.services.currency.upload_finalize import UPLOAD_IMAGE_MAX_BYTES
from server.services.project.project_events import PROJECT_RESUMED_EVENT, ProjectEventService
from tests.fakes import use_object_storage_sdk, use_project_manager
from tests.integration.server.routers.projects_router_support import build_projects_client, create_real_project

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def test_all_image_upload_specs_have_explicit_max_bytes() -> None:
    for upload_type in ("character", "character_ref", "scene", "prop", "product", "product_ref"):
        assert files.UPLOAD_SPECS[upload_type].max_bytes == UPLOAD_IMAGE_MAX_BYTES


async def test_oversized_upload_rejects_early_without_buffering_full_stream(tmp_path, monkeypatch) -> None:
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.add_character("demo", "Alice", "desc")
    use_project_manager(monkeypatch, pm)

    limit = 256 * 1024
    monkeypatch.setitem(
        files.UPLOAD_SPECS,
        "character",
        dataclasses.replace(files.UPLOAD_SPECS["character"], max_bytes=limit),
    )
    monkeypatch.setattr(files, "UPLOAD_IMAGE_MAX_BYTES", limit)

    # 1) Known file.size > max_bytes rejects with ZERO bytes read from underlying file.
    class _ForbiddenReadFile:
        def read(self, _n: int = -1) -> bytes:
            raise AssertionError("upload body should not be read when file.size already exceeds max_bytes")

    uf_known = UploadFile(file=_ForbiddenReadFile(), filename="huge.png", size=limit + 1024)  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as exc_known:
        await files.upload_file("demo", "character", lambda k, **kw: f"{k}:{kw}", file=uf_known, name="Alice")
    assert exc_known.value.status_code == 400
    assert "upload_too_large" in str(exc_known.value.detail)

    # 2) Unknown file.size (None) stops reading immediately once chunk reads cross max_bytes.
    bytes_read = 0

    class _CountingStream:
        def read(self, n: int = -1) -> bytes:
            nonlocal bytes_read
            chunk_len = 64 * 1024 if n < 0 else n
            bytes_read += chunk_len
            return b"\x00" * chunk_len

    uf_unknown = UploadFile(file=_CountingStream(), filename="huge_style.png", size=None)  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as exc_style:
        await files.upload_style_image("demo", lambda k, **kw: f"{k}:{kw}", file=uf_unknown, auto_describe=False)
    assert exc_style.value.status_code == 400
    assert "upload_too_large" in str(exc_style.value.detail)
    # Stopped right at limit + 1 byte, never buffering a multi-megabyte stream.
    assert bytes_read == limit + 1


async def test_open_archived_file_stream_verifies_digest_and_closes_on_disconnect(
    bound_db_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"archived-video-chunk-" * 4096
    digest = hashlib.sha256(payload).hexdigest()

    async with bound_db_factory() as session:
        conn = await ObjectStorageConnectionRepository(session).save(
            kind="s3",
            region="us-east-1",
            endpoint="https://s3.example.test",
            bucket="archive-bucket",
            access_key_id="ak",
            secret_access_key="sk",
            addressing_style="auto",
        )
        await session.commit()
        conn_id = conn.id

    bodies: list[io.BytesIO] = []

    class _FakeS3:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
            buf = io.BytesIO(self._data)
            bodies.append(buf)
            return {"Body": buf, "ContentLength": len(self._data)}

    use_object_storage_sdk(monkeypatch, lambda _cfg: _FakeS3(payload))
    remote = RemoteWorkFile(
        path="videos/clip.mp4",
        resource_type="videos",
        resource_id="E1S01",
        content_version_id="v1",
        digest=digest,
        stored=ObjectLocator(connection_id=conn_id, bucket="archive-bucket", key="objects/clip.mp4"),
        formal=False,
    )

    # Full stream succeeds and closes underlying body.
    size, stream = await open_archived_file_stream(remote, session_factory=bound_db_factory, chunk_size=16 * 1024)
    assert size == len(payload)
    received = b"".join([chunk async for chunk in stream])
    assert received == payload
    assert bodies[-1].closed is True

    # Mid-stream client disconnect closes underlying body immediately.
    _size, stream2 = await open_archived_file_stream(remote, session_factory=bound_db_factory, chunk_size=16 * 1024)
    async with contextlib.aclosing(stream2):
        async for _chunk in stream2:
            break
    assert bodies[-1].closed is True

    # Tampered object triggers content_mismatch at EOF and still closes body.
    use_object_storage_sdk(monkeypatch, lambda _cfg: _FakeS3(b"tampered-bytes"))
    _size, stream3 = await open_archived_file_stream(remote, session_factory=bound_db_factory, chunk_size=16 * 1024)
    with pytest.raises(MaterialFetchFailedError) as err:
        async for _chunk in stream3:
            pass
    assert err.value.params["reason"] == "content_mismatch"
    assert bodies[-1].closed is True


async def test_workspace_and_script_etag_304_and_invalidation_on_write(tmp_path, monkeypatch) -> None:
    pm = ProjectManager(tmp_path)
    project_dir = create_real_project(
        pm,
        "etag-demo",
        title="ETag Demo v1",
        episodes=[{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
    )
    pm.save_script(
        "etag-demo",
        {
            "episode": 1,
            "title": "第一集",
            "segments": [
                {
                    "segment_id": "E1S01",
                    "novel_text": "开场白",
                    "duration_seconds": 5,
                    "image_prompt": "p1",
                    "video_prompt": "v1",
                    "characters_in_segment": [],
                    "scenes": [],
                    "props": [],
                    "generated_assets": {"storyboard_image": None, "video_clip": None, "status": "pending"},
                }
            ],
        },
        "episode_1.json",
    )
    register_current_artifact(project_dir, ArtifactKey.episode_script(1))

    with build_projects_client(monkeypatch, pm) as client:
        # 1) /workspace ETag + 304 + invalidation on project write
        ws1 = client.get("/api/v1/projects/etag-demo/workspace")
        assert ws1.status_code == 200
        ws_etag1 = ws1.headers["etag"]
        assert ws1.headers["cache-control"] == "no-cache"

        ws304 = client.get("/api/v1/projects/etag-demo/workspace", headers={"If-None-Match": ws_etag1})
        assert ws304.status_code == 304
        assert ws304.content == b""

        pm.update_project("etag-demo", lambda p: p.update(title="ETag Demo v2"))
        ws2 = client.get("/api/v1/projects/etag-demo/workspace", headers={"If-None-Match": ws_etag1})
        assert ws2.status_code == 200
        assert ws2.headers["etag"] != ws_etag1
        assert ws2.json()["project"]["title"] == "ETag Demo v2"

        # 2) /scripts/{file} plain ETag + 304 + invalidation on script write
        sc_url = "/api/v1/projects/etag-demo/scripts/episode_1.json"
        sc1 = client.get(sc_url)
        assert sc1.status_code == 200
        sc_etag1 = sc1.headers["etag"]
        assert sc1.headers["cache-control"] == "no-cache"

        sc304 = client.get(sc_url, headers={"If-None-Match": sc_etag1})
        assert sc304.status_code == 304
        assert sc304.content == b""

        # 3) /scripts/{file} with X-ArcReel-Script-Version: include also supports ETag/304 & preserves version header
        inc_headers = {"X-ArcReel-Optional-Read": "1", "X-ArcReel-Script-Version": "include"}
        inc1 = client.get(sc_url, headers=inc_headers)
        assert inc1.status_code == 200
        assert inc1.headers["cache-control"] == "no-cache"
        inc_etag = inc1.headers["etag"]
        inc_ver = inc1.headers["x-arcreel-script-version"]
        assert inc_ver

        inc304 = client.get(sc_url, headers={**inc_headers, "If-None-Match": inc_etag})
        assert inc304.status_code == 304
        assert inc304.content == b""
        assert inc304.headers["x-arcreel-script-version"] == inc_ver

        # Script mutation immediately busts ETag.
        script_data = pm.load_script("etag-demo", "episode_1.json")
        script_data["segments"][0]["novel_text"] = "更新后的开场白"
        pm.save_script("etag-demo", script_data, "episode_1.json")

        sc2 = client.get(sc_url, headers={"If-None-Match": sc_etag1})
        assert sc2.status_code == 200
        assert sc2.headers["etag"] != sc_etag1
        assert sc2.json()["script"]["segments"][0]["novel_text"] == "更新后的开场白"


async def test_project_events_last_event_id_hit_replay_eviction_and_offline_miss(tmp_path) -> None:
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")

    service = ProjectEventService(tmp_path, poll_interval=30.0)
    await service.start()
    try:
        # 1) Initial connect yields snapshot with an event_id.
        async with service.stream_sse_events("demo", idle_timeout=0.5) as stream1:
            ev_name, _snap, init_id = await anext(stream1)  # type: ignore[misc]
            assert ev_name == "snapshot"
            assert init_id is not None

        # 2) Single-tab reconnect with unchanged state -> Last-Event-ID hit -> resumed(replayed=0), NO snapshot!
        async with service.stream_sse_events("demo", idle_timeout=0.5, last_event_id=init_id) as stream2:
            ev_name, resumed, resumed_id = await anext(stream2)  # type: ignore[misc]
            assert ev_name == PROJECT_RESUMED_EVENT
            assert resumed["replayed"] == 0
            assert resumed_id == init_id

            # 3) While stream2 stays open (active channel), emit 2 batches.
            for idx in range(2):
                emit_project_change_batch(
                    "demo",
                    [
                        {
                            "entity_type": "task",
                            "action": "task_succeeded",
                            "entity_id": f"task-{idx}",
                            "label": f"task-{idx}",
                            "important": False,
                            "task_type": "video",
                        }
                    ],
                    source="worker",
                )
            seen_live = []
            while len(seen_live) < 2:
                item = await asyncio.wait_for(anext(stream2), timeout=2.0)
                if isinstance(item, dict):
                    continue
                seen_live.append(item)
            assert [it[1]["changes"][0]["entity_id"] for it in seen_live] == ["task-0", "task-1"]

            # 4) Reconnecting client with `init_id` replays ONLY the 2 missed events + `resumed(replayed=2)`.
            async with service.stream_sse_events("demo", idle_timeout=0.5, last_event_id=init_id) as stream3:
                replayed_items = [await asyncio.wait_for(anext(stream3), timeout=2.0) for _ in range(3)]
                assert [it[0] for it in replayed_items] == ["changes", "changes", PROJECT_RESUMED_EVENT]  # type: ignore[index]
                assert replayed_items[0][1]["changes"][0]["entity_id"] == "task-0"  # type: ignore[index]
                assert replayed_items[1][1]["changes"][0]["entity_id"] == "task-1"  # type: ignore[index]
                assert replayed_items[2][1]["replayed"] == 2  # type: ignore[index]

                # Subsequent live event arrives once (no duplicate of replayed events).
                emit_project_change_batch(
                    "demo",
                    [
                        {
                            "entity_type": "task",
                            "action": "task_succeeded",
                            "entity_id": "task-live",
                            "label": "task-live",
                            "important": False,
                            "task_type": "video",
                        }
                    ],
                    source="worker",
                )
                live_ev = await asyncio.wait_for(anext(stream3), timeout=2.0)
                while isinstance(live_ev, dict):
                    live_ev = await asyncio.wait_for(anext(stream3), timeout=2.0)
                assert live_ev[0] == "changes"
                assert live_ev[1]["changes"][0]["entity_id"] == "task-live"

            # 5) Eviction beyond ring buffer (256) forces full snapshot fallback.
            history = service._histories["demo"]
            for i in range(260):
                history.record("changes", {"changes": [{"entity_id": f"ev-{i}"}]})

            async with service.stream_sse_events("demo", idle_timeout=0.5, last_event_id=init_id) as stream_evicted:
                ev_name, _payload, _new_id = await anext(stream_evicted)  # type: ignore[misc]
                assert ev_name == "snapshot"

            # 6) Server restart / mismatched epoch or malformed ID forces full snapshot fallback.
            async with service.stream_sse_events("demo", idle_timeout=0.5, last_event_id="other-epoch:1") as stream_bad:
                ev_name, _payload, _new_id = await anext(stream_bad)  # type: ignore[misc]
                assert ev_name == "snapshot"

        # 7) Offline mutation while 0 subscribers marks history stale and forces snapshot on reconnect.
        async with service.stream_sse_events("demo", idle_timeout=0.5) as s_pre:
            _, _, pre_id = await anext(s_pre)  # type: ignore[misc]
        pm.update_project("demo", lambda p: p.update(title="Changed Offline"))
        async with service.stream_sse_events("demo", idle_timeout=0.5, last_event_id=pre_id) as s_post:
            ev_name, _payload, post_id = await anext(s_post)  # type: ignore[misc]
            assert ev_name == "snapshot"
            assert post_id != pre_id
    finally:
        await service.shutdown()


async def test_sse_route_forwards_last_event_id_header_and_query(tmp_path) -> None:
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")
    service = ProjectEventService(tmp_path, poll_interval=30.0)
    await service.start()
    try:
        # Obtain baseline event id first.
        async with service.stream_sse_events("demo", idle_timeout=0.5) as s0:
            ev0, _p0, baseline_id = await anext(s0)  # type: ignore[misc]
            assert ev0 == "snapshot"
            assert baseline_id is not None

        # Call the FastAPI route generator directly with Last-Event-ID header and query param.
        class _FakeRequest:
            async def is_disconnected(self) -> bool:
                return False

        gen_hdr = project_events.stream_project_events(
            "demo",
            _FakeRequest(),  # type: ignore[arg-type]
            service=service,
            episode=None,
            last_event_id_header=baseline_id,
            last_event_id_query=None,
        )
        sse_hdr = await anext(gen_hdr)
        await gen_hdr.aclose()
        assert sse_hdr.event == PROJECT_RESUMED_EVENT
        assert sse_hdr.id == baseline_id

        gen_qry = project_events.stream_project_events(
            "demo",
            _FakeRequest(),  # type: ignore[arg-type]
            service=service,
            episode=None,
            last_event_id_header=None,
            last_event_id_query=baseline_id,
        )
        sse_qry = await anext(gen_qry)
        await gen_qry.aclose()
        assert sse_qry.event == PROJECT_RESUMED_EVENT
        assert sse_qry.id == baseline_id
    finally:
        await service.shutdown()
