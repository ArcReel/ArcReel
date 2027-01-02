"""Regression tests for 10WH streaming trash downloads, bounded image uploads, SSE Last-Event-ID replay, and ETag/304."""

import asyncio
import contextlib
import dataclasses
import hashlib
import io
import json
import threading
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException, UploadFile
from httpx2 import ASGITransport, AsyncClient

from lib.artifacts.artifact_activation import register_current_artifact
from lib.artifacts.artifact_manifest import ArtifactKey
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.infra.api_errors import NotFoundError
from lib.material.storage import ObjectLocator
from lib.material.work_files import MaterialFetchFailedError, RemoteWorkFile, open_archived_file_stream
from lib.project import project_trash as project_trash_lib
from lib.project.project_change_hints import emit_project_change_batch, emit_project_change_hint
from lib.project.project_manager import ProjectManager
from server.http.error_handlers import register_error_handlers
from server.routers.projects import files, project_events, project_trash
from server.services.currency.upload_finalize import UPLOAD_IMAGE_MAX_BYTES
from server.services.project import project_events as project_events_service_mod
from server.services.project.project_events import PROJECT_RESUMED_EVENT, ProjectEventService
from tests.auth_deps import override_auth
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

    # Small tampered object (<= chunk_size) is rejected BEFORE returning a stream (before HTTP 200 headers).
    use_object_storage_sdk(monkeypatch, lambda _cfg: _FakeS3(b"tampered-bytes"))
    with pytest.raises(MaterialFetchFailedError) as err_small:
        await open_archived_file_stream(remote, session_factory=bound_db_factory, chunk_size=16 * 1024)
    assert err_small.value.params["reason"] == "content_mismatch"
    assert bodies[-1].closed is True

    # Multi-chunk tampered object holds back final chunk so bytes yielded < Content-Length on mismatch.
    tampered_multi = b"tampered-video-chunk-" * 4096
    use_object_storage_sdk(monkeypatch, lambda _cfg: _FakeS3(tampered_multi))
    tampered_size, stream3 = await open_archived_file_stream(
        remote, session_factory=bound_db_factory, chunk_size=16 * 1024
    )
    assert tampered_size == len(tampered_multi)
    yielded_bytes = 0

    async def _drain_tampered() -> None:
        nonlocal yielded_bytes
        async for chunk in stream3:
            yielded_bytes += len(chunk)

    with pytest.raises(MaterialFetchFailedError) as err_multi:
        await _drain_tampered()
    assert err_multi.value.params["reason"] == "content_mismatch"
    assert yielded_bytes < len(tampered_multi)
    assert bodies[-1].closed is True


async def test_archived_trash_download_http_integrity_on_corrupted_zero_small_and_multichunk_streams(
    tmp_path, bound_db_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTTP 级校验：损坏的 0 字节与小对象在发头前返 502；损坏的多块对象不会在摘要失败前发完 Content-Length。"""
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")
    use_project_manager(monkeypatch, pm)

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
    current_s3_bytes = b""

    class _FakeS3:
        def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
            buf = io.BytesIO(current_s3_bytes)
            bodies.append(buf)
            return {"Body": buf, "ContentLength": len(current_s3_bytes)}

    use_object_storage_sdk(monkeypatch, lambda _cfg: _FakeS3())

    active_remote: list[RemoteWorkFile] = []

    def _missing_local(_directory, _record_id, _rel):
        raise NotFoundError("file_not_found")

    monkeypatch.setattr(project_trash_lib, "open_record_file", _missing_local)
    monkeypatch.setattr(project_trash_lib, "archived_remote_file", lambda _d, _r, _p: active_remote[0])

    app = FastAPI()
    register_error_handlers(app)
    override_auth(app)
    app.include_router(project_trash.router, prefix="/api/v1")

    def _make_remote(expected_bytes: bytes) -> RemoteWorkFile:
        return RemoteWorkFile(
            path="videos/clip.mp4",
            resource_type="videos",
            resource_id="E1S01",
            content_version_id="v1",
            digest=hashlib.sha256(expected_bytes).hexdigest(),
            stored=ObjectLocator(connection_id=conn_id, bucket="archive-bucket", key="objects/clip.mp4"),
            formal=False,
        )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1) Corrupted 0-byte object (expected non-empty digest) -> HTTP 502 before 200 headers.
        current_s3_bytes = b""
        active_remote[:] = [_make_remote(b"goodgood")]
        resp_zero_bad = await client.get("/api/v1/projects/demo/trash/rec1/files", params={"path": "videos/clip.mp4"})
        assert resp_zero_bad.status_code == 502
        assert bodies[-1].closed is True

        # 2) Valid 0-byte object -> HTTP 200 with Content-Length: 0.
        current_s3_bytes = b""
        active_remote[:] = [_make_remote(b"")]
        resp_zero_ok = await client.get("/api/v1/projects/demo/trash/rec1/files", params={"path": "videos/clip.mp4"})
        assert resp_zero_ok.status_code == 200
        assert resp_zero_ok.headers["content-length"] == "0"
        assert resp_zero_ok.content == b""

        # 3) Corrupted small object (`bad!bad!` vs `goodgood`) -> HTTP 502 before 200 headers.
        current_s3_bytes = b"bad!bad!"
        active_remote[:] = [_make_remote(b"goodgood")]
        resp_small_bad = await client.get("/api/v1/projects/demo/trash/rec1/files", params={"path": "videos/clip.mp4"})
        assert resp_small_bad.status_code == 502
        assert bodies[-1].closed is True

        # 4) Valid multi-chunk (> 64 KiB) object -> HTTP 200 with full Content-Length and exact bytes.
        good_large = b"G" * (200 * 1024)
        current_s3_bytes = good_large
        active_remote[:] = [_make_remote(good_large)]
        resp_large_ok = await client.get("/api/v1/projects/demo/trash/rec1/files", params={"path": "videos/clip.mp4"})
        assert resp_large_ok.status_code == 200
        assert int(resp_large_ok.headers["content-length"]) == len(good_large)
        assert resp_large_ok.content == good_large
        assert bodies[-1].closed is True

    # 5) Corrupted multi-chunk (> 64 KiB) object -> aborts BEFORE completing Content-Length or more_body=False.
    bad_large = b"B" * (200 * 1024)
    current_s3_bytes = bad_large
    active_remote[:] = [_make_remote(good_large)]
    response = await project_trash.download_trash_record_file("demo", "rec1", path="videos/clip.mp4")
    sent_headers: dict[bytes, bytes] = {}
    sent_body_len = 0
    saw_final_frame = False

    async def _capture_send(message: dict[str, Any]) -> None:
        nonlocal sent_body_len, saw_final_frame
        if message["type"] == "http.response.start":
            sent_headers.update(dict(message["headers"]))
        elif message["type"] == "http.response.body":
            sent_body_len += len(message.get("body", b""))
            if not message.get("more_body", False):
                saw_final_frame = True

    with pytest.raises(MaterialFetchFailedError) as err_http:
        await response.stream_response(_capture_send)
    assert err_http.value.params["reason"] == "content_mismatch"
    declared_length = int(sent_headers[b"content-length"])
    assert declared_length == len(bad_large)
    assert sent_body_len < declared_length
    assert saw_final_frame is False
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


async def test_subscribe_stream_pins_snapshot_and_delivers_concurrent_binding_change(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """订阅期间等待脚本版本时若并发切换剧本绑定，快照保持一致的旧指纹/旧绑定且实时队列不跳过该变更。"""
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")
    scripts_dir = pm.get_project_path("demo") / "scripts"
    scripts_dir.mkdir(exist_ok=True)
    (scripts_dir / "old.json").write_text(json.dumps({"episode": 1, "title": "Old", "segments": []}), encoding="utf-8")
    (scripts_dir / "new.json").write_text(json.dumps({"episode": 1, "title": "New", "segments": []}), encoding="utf-8")
    pm.update_project(
        "demo",
        lambda p: p.update(episodes=[{"episode": 1, "title": "EP1", "script_file": "scripts/old.json"}]),
    )

    service = ProjectEventService(tmp_path, poll_interval=30.0)
    await service.start()
    try:
        # Subscriber A keeps the channel active and lets us observe the concurrent rebuild deterministically.
        async with service.stream_sse_events("demo", idle_timeout=0.5) as stream_a:
            ev_a, snap_a, _id_a = await asyncio.wait_for(anext(stream_a), timeout=2.0)  # type: ignore[misc]
            assert ev_a == "snapshot"
            old_fingerprint = snap_a["fingerprint"]

            # Pause Subscriber B inside `current_file_version` (the `to_thread` await in `_subscribe_stream`).
            stat_entered = threading.Event()
            release_stat = threading.Event()
            real_file_stat = project_events_service_mod._file_stat

            def _blocking_file_stat(path):
                if path.name == "old.json" and not stat_entered.is_set():
                    stat_entered.set()
                    assert release_stat.wait(timeout=5.0), "test timed out waiting to release file stat"
                return real_file_stat(path)

            monkeypatch.setattr(project_events_service_mod, "_file_stat", _blocking_file_stat)

            sub_b_ready = asyncio.Event()
            received_b: list[tuple[str, dict[str, Any], str | None]] = []

            async def _run_sub_b() -> None:
                async with service.stream_sse_events("demo", idle_timeout=0.5, episode=1) as stream_b:
                    sub_b_ready.set()
                    while len(received_b) < 2:
                        item = await asyncio.wait_for(anext(stream_b), timeout=3.0)
                        if isinstance(item, dict):
                            continue
                        received_b.append(item)

            task_b = asyncio.create_task(_run_sub_b())
            try:
                # Wait until Subscriber B is paused inside `await asyncio.to_thread(current_file_version)`.
                await asyncio.to_thread(stat_entered.wait, 5.0)
                assert stat_entered.is_set()

                # While B is awaiting disk stat, switch episode 1 binding from old.json -> new.json.
                pm.update_project(
                    "demo",
                    lambda p: p.update(episodes=[{"episode": 1, "title": "EP1", "script_file": "scripts/new.json"}]),
                )
                emit_project_change_hint("demo", source="webui", changed_paths=["project.json"])

                # Confirm the concurrent rebuild has completed and broadcast `changes` to Subscriber A.
                ev_change_a = await asyncio.wait_for(anext(stream_a), timeout=3.0)
                while isinstance(ev_change_a, dict):
                    ev_change_a = await asyncio.wait_for(anext(stream_a), timeout=3.0)
                assert ev_change_a[0] == "changes"
                new_fingerprint = ev_change_a[1]["fingerprint"]
                assert new_fingerprint != old_fingerprint
            finally:
                release_stat.set()

            await asyncio.wait_for(task_b, timeout=3.0)
            assert len(received_b) == 2
            snap_ev, snap_payload, _snap_id = received_b[0]
            change_ev, change_payload, _change_id = received_b[1]

            # Initial snapshot must stay mutually consistent (old_fingerprint + old.json, never torn!).
            assert snap_ev == "snapshot"
            assert snap_payload["fingerprint"] == old_fingerprint
            assert snap_payload["episode_script"]["filename"] == "old.json"

            # Compensating live `changes` event carrying the new binding must NOT be skipped!
            assert change_ev == "changes"
            assert change_payload["fingerprint"] == new_fingerprint
    finally:
        await service.shutdown()


async def test_assistant_activity_while_offline_does_not_clear_stale_flag(tmp_path) -> None:
    """离线期间已有变更标脏后，助手会话活动不得清空 stale 标记，确保重连仍发完整 snapshot。"""
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo")

    service = ProjectEventService(tmp_path, poll_interval=30.0)
    await service.start()
    try:
        async with service.stream_sse_events("demo", idle_timeout=0.5) as s0:
            ev0, _p0, init_id = await anext(s0)  # type: ignore[misc]
            assert ev0 == "snapshot"
            assert init_id is not None

        # Channel is now closed (0 subscribers). Emit a task batch offline -> marks history stale.
        emit_project_change_batch(
            "demo",
            [
                {
                    "entity_type": "task",
                    "action": "task_succeeded",
                    "entity_id": "offline-task",
                    "label": "offline-task",
                    "important": False,
                    "task_type": "video",
                }
            ],
            source="worker",
        )
        await asyncio.sleep(0)
        assert service._histories["demo"].stale is True

        # Assistant session activity arrives while still offline -> must NOT clear stale!
        service.publish_assistant_session_activity(
            "demo",
            {"session_id": "s1", "status": "idle", "attention": None, "resumed": False},
        )
        assert service._histories["demo"].stale is True

        # Reconnecting with old Last-Event-ID must get full `snapshot`, NOT `resumed`.
        async with service.stream_sse_events("demo", idle_timeout=0.5, last_event_id=init_id) as s1:
            ev1, _p1, _id1 = await anext(s1)  # type: ignore[misc]
            assert ev1 == "snapshot"
    finally:
        await service.shutdown()
