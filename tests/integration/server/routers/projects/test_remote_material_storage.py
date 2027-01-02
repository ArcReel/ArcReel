"""远端主存储：资产图成品经正式提交保存到对象存储，清理本地工作文件后预览与缩略图从远端取回；版本切换、
回收站与项目删除按引用保留正式对象。

真实编排：资产图经文件路由上传，分镜图、角色衍生图与宫格图经各自的上传路由（正式提交入口按全局设置选择保存位置），预览与缩略图经公开文件路由读取，
工作文件经对象存储路由的清理入口清理，删除与恢复经文件视图、资产、项目回收站与项目路由，全局资产库经资产库路由保存与应用。
只替换对象存储的网络边界：TOS SDK 在 ``create_sdk_client`` 换成内存桶。
"""

import asyncio
import hashlib
import json
import shutil
import threading
from collections.abc import Generator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.types import Message, Receive, Scope, Send

from lib.artifacts.version_manager import VersionManager
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.db.base import utc_now
from lib.db.models.asset_library import ProviderAssetLink
from lib.db.models.object_storage import FormalObject, FormalObjectRef, RelayObject
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.infra.content_digest import sha256_file
from lib.material.formal_objects import (
    MATERIAL_STORAGE_TARGET_SETTING,
    ObjectContentStorage,
    add_reference,
    formal_object_key,
    holding_object_count,
    reconcile_and_collect,
    recover_formal_commits,
    retain_formal_objects,
    sweep_formal_objects,
    task_holder,
)
from lib.material.storage import ObjectLocator
from lib.material.work_files import ensure_content_version_file, hold_work_file
from lib.project.project_manager import ProjectManager
from lib.script.reference_video.execution_checkpoint import ProviderMediaInput, stage_provider_media_for_task
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.assets import assets, characters, derivative_uploads
from server.routers.generation import end_frames, grids, shot_uploads
from server.routers.projects import file_view, files, project_trash, versions
from server.routers.system import object_storage
from server.services.project import project_retirement
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import export_exchange_history as use_legacy_history
from tests.factories import read_version_history, solid_image_bytes
from tests.fakes import (
    s3_client_error,
    use_object_storage_sdk,
    use_upload_claim_registration,
)
from tests.integration.server.derivative_sheet_support import (
    solid_png_bytes,
)
from tests.integration.server.routers.projects_router_support import build_projects_client
from tests.integration.server.routers.remote_storage_support import MemoryBucket
from tests.integration.server.routers.remote_storage_support import cleanup as _cleanup
from tests.integration.server.routers.remote_storage_support import objects as _objects
from tests.integration.server.routers.remote_storage_support import refs as _refs
from tests.integration.server.routers.remote_storage_support import upload as _upload
from tests.integration.server.routers.storage_support import storage_projects

TOS_SK = "TEST-S3-SECRET-0066"
BUCKET = "formal-bucket"
CONNECTION = {
    "region": "cn-beijing",
    "endpoint": "https://tos-s3-cn-beijing.volces.com",
    "bucket": BUCKET,
    "access_key_id": "TEST-S3-AK-0066",
    "secret_access_key": TOS_SK,
}


@pytest.fixture
def bucket(monkeypatch) -> MemoryBucket:
    memory = MemoryBucket()
    use_object_storage_sdk(monkeypatch, lambda config: memory)
    return memory


project = pytest.fixture(storage_projects)


@pytest.fixture
def api(bound_db_factory, project) -> Generator[TestClient]:
    app = FastAPI()

    async def _session():
        async with bound_db_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _session
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    from server.routers import materials

    for router in (
        materials.router,
        files.router,
        versions.router,
        object_storage.router,
        file_view.router,
        project_trash.router,
        characters.router,
        assets.router,
        shot_uploads.router,
        derivative_uploads.router,
        grids.router,
        end_frames.router,
    ):
        app.include_router(router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(files.public_router, prefix="/api/v1")
    register_error_handlers(app)
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


async def _target(sessions, target: str) -> None:
    async with sessions() as session:
        await SystemSettingRepository(session).set(MATERIAL_STORAGE_TARGET_SETTING, target)
        await session.commit()


async def _remote(sessions) -> None:
    async with sessions() as session:
        await ObjectStorageConnectionRepository(session).save(kind="s3", **CONNECTION)
        await session.commit()
    await _target(sessions, "object_storage")


def _history(project: ProjectManager, project_name: str = "demo") -> dict[str, Any]:
    manager = VersionManager(project.get_project_path(project_name))
    if manager.sqlite.path.is_file():
        return manager.resource_records([("characters", "Alice")])["characters"]["Alice"]
    path = manager.versions_file
    return json.loads(path.read_text(encoding="utf-8"))["characters"]["Alice"]


def _durable_state(project: ProjectManager) -> tuple:
    project_dir = project.get_project_path("demo")
    return (
        (project_dir / "characters" / "Alice.png").read_bytes(),
        (project_dir / "project.json").read_bytes(),
        (project_dir / ".arcreel_artifacts.json").read_bytes(),
        read_version_history(project_dir),
    )


async def test_remote_upload_survives_cache_cleanup_and_coexists_with_local_versions(
    api, bound_db_factory, project, bucket
):
    """本地版本 A → 启用远端后上传 B → 清理工作文件 → 预览、缩略图、历史快照与版本切换从远端取回，A 仍是本地版本。"""
    image_a = solid_png_bytes((200, 10, 10), size=(400, 400))
    image_b = solid_png_bytes((10, 200, 10), size=(400, 400))
    assert _upload(api, image_a).status_code == 200
    await _remote(bound_db_factory)
    assert _upload(api, image_b).status_code == 200

    local_record, remote_record = _history(project)["versions"]
    assert "storage" not in local_record
    digest_b = hashlib.sha256(image_b).hexdigest()
    key_b = f"arcreel-materials/sha256/{digest_b[:2]}/{digest_b}.png"
    async with bound_db_factory() as session:
        connection = await ObjectStorageConnectionRepository(session).get()
    assert connection is not None
    assert remote_record["storage"] == {
        "kind": "object_storage",
        "connection_id": connection.id,
        "bucket": BUCKET,
        "key": key_b,
    }
    assert remote_record["content_digest"] == digest_b
    assert bucket.stored_keys() == [key_b]
    assert bucket.objects[(BUCKET, key_b)] == image_b
    [stored] = await _objects(bound_db_factory)
    assert stored.state == "stored"
    [ref] = await _refs(bound_db_factory)
    assert (ref.state, ref.holder_id, ref.content_version_id) == (
        "active",
        "demo",
        remote_record["content_version_id"],
    )

    project_dir = project.get_project_path("demo")
    formal = project_dir / "characters" / "Alice.png"
    snapshot = project_dir / remote_record["file"]
    with hold_work_file(formal):
        held = _cleanup(api)
    assert (held["removed"], held["kept_in_use"]) == (1, 1)
    assert formal.is_file()
    assert not snapshot.exists()

    assert _cleanup(api)["removed"] == 1
    assert not formal.exists()
    assert (project_dir / local_record["file"]).is_file()
    assert bucket.stored_keys() == [key_b]

    preview = api.get("/api/v1/files/demo/characters/Alice.png")
    assert preview.status_code == 200
    assert preview.content == image_b
    thumbnail = api.get("/api/v1/files/demo/characters/Alice.png", params={"w": "160"})
    assert thumbnail.status_code == 200
    assert thumbnail.headers["content-type"] == "image/webp"
    history = api.get(f"/api/v1/files/demo/{remote_record['file']}")
    assert history.status_code == 200
    assert history.content == image_b
    assert bucket.calls.count(("get", BUCKET, key_b)) == 2

    restored = api.post("/api/v1/projects/demo/versions/characters/Alice/restore/1")
    assert restored.status_code == 200, restored.text
    assert formal.read_bytes() == image_a

    assert _cleanup(api)["removed"] == 1
    restored = api.post("/api/v1/projects/demo/versions/characters/Alice/restore/2")
    assert restored.status_code == 200, restored.text
    assert formal.read_bytes() == image_b


async def test_version_restore_holds_remote_snapshot_until_commit(api, bound_db_factory, project, bucket, monkeypatch):
    await _remote(bound_db_factory)
    content = solid_png_bytes((30, 200, 30))
    assert _upload(api, content).status_code == 200
    await _target(bound_db_factory, "local")
    assert _upload(api, solid_png_bytes((200, 30, 30))).status_code == 200
    restoring = threading.Event()
    allow_restore = threading.Event()
    original_copy2 = shutil.copy2

    def paused_copy2(src: Any, dst: Any, *args: Any, **kwargs: Any) -> Any:
        dst_path = Path(dst)
        if dst_path.parent.name == "characters" and dst_path.name.startswith(".Alice."):
            restoring.set()
            assert allow_restore.wait(10), "清理没有结束"
        return original_copy2(src, dst, *args, **kwargs)

    monkeypatch.setattr(shutil, "copy2", paused_copy2)
    restore_task = asyncio.create_task(
        asyncio.to_thread(api.post, "/api/v1/projects/demo/versions/characters/Alice/restore/1")
    )
    try:
        assert await asyncio.to_thread(restoring.wait, 10), "还原没有到达版本管理器"
        cleaned = await asyncio.to_thread(_cleanup, api)
    finally:
        allow_restore.set()
    restored = await restore_task
    assert restored.status_code == 200, restored.text
    assert (project.get_project_path("demo") / "characters/Alice.png").read_bytes() == content
    assert _history(project)["current_version"] == 1
    assert cleaned["kept_in_use"] == 1
    assert _cleanup(api)["removed"] == 2


@pytest.mark.parametrize("source", ["project", "library"])
@pytest.mark.parametrize("cleanup_hash_started", [False, True])
async def test_media_response_holds_remote_cache_until_the_body_is_sent(
    api, bound_db_factory, bucket, project, monkeypatch, source, cleanup_hash_started
):
    """响应头发出、FileResponse 尚未打开文件时清缓存，项目和全局库图片仍可读，响应后可清理。"""
    await _remote(bound_db_factory)
    content = solid_png_bytes((20, 40, 60))
    if source == "project":
        assert _upload(api, content).status_code == 200
        url = "/api/v1/files/demo/characters/Alice.png"
        target = project.get_project_path("demo") / "characters/Alice.png"
        digest_module = "lib.material.work_files"
    else:
        created = api.post(
            "/api/v1/assets",
            data={"type": "character", "name": "Alice"},
            files={"image": ("alice.png", content, "image/png")},
        )
        assert created.status_code == 200, created.text
        image_path = created.json()["asset"]["image_path"]
        url = f"/api/v1/global-assets/character/{Path(image_path).name}"
        target = project.data_root / image_path
        digest_module = "lib.material.global_library"
    hash_started = threading.Event()
    allow_hash = threading.Event()

    def paused_hash(path: Path) -> str:
        digest = sha256_file(path)
        if path == target:
            hash_started.set()
            assert allow_hash.wait(10), "媒体请求没有到达响应头"
        return digest

    cleanup_task = None
    if cleanup_hash_started:
        monkeypatch.setattr(f"{digest_module}.sha256_file", paused_hash)
        cleanup_task = asyncio.create_task(asyncio.to_thread(_cleanup, api))
        assert await asyncio.to_thread(hash_started.wait, 10), "清理没有到达摘要校验"
    else:
        assert _cleanup(api)["removed"] > 0
    during: list[dict[str, int]] = []

    async def clean_before_body(scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_cleanup(message: Message) -> None:
            if message["type"] == "http.response.start":
                if cleanup_task is not None:
                    allow_hash.set()
                    during.append(await cleanup_task)
                else:
                    during.append(await asyncio.to_thread(_cleanup, api))
            await send(message)

        await api.app(scope, receive, send_with_cleanup)

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=clean_before_body), base_url="http://test"
    ) as client:
        try:
            response = await client.get(url)
        finally:
            allow_hash.set()
    assert response.status_code == 200
    assert response.content == content
    assert len(during) == 1
    assert during[0]["kept_in_use"] > 0
    assert _cleanup(api)["removed"] > 0


async def test_fetch_failure_and_tampered_object_give_explicit_errors(api, bound_db_factory, project, bucket):
    await _remote(bound_db_factory)
    image = solid_png_bytes((90, 90, 90), size=(64, 64))
    assert _upload(api, image).status_code == 200
    _cleanup(api)
    formal = project.get_project_path("demo") / "characters" / "Alice.png"

    bucket.fail.add("get")
    failed = api.get("/api/v1/files/demo/characters/Alice.png")
    assert failed.status_code == 502
    assert not formal.exists()

    bucket.fail.clear()
    [(bucket_name, key)] = list(bucket.objects)
    bucket.objects[(bucket_name, key)] = solid_png_bytes((1, 2, 3), size=(64, 64))
    tampered = api.get("/api/v1/files/demo/characters/Alice.png")
    assert tampered.status_code == 502
    assert not formal.exists()
    assert not list(formal.parent.glob(".*fetch"))


def _fail_manifest(*_args, **_kwargs):
    raise RuntimeError("injected manifest failure")


async def test_local_failed_commit_keeps_previous_version(api, project, monkeypatch):
    """正式提交失败不会覆盖本地的旧版本。"""
    image_a = solid_png_bytes((200, 100, 0), size=(64, 64))
    assert _upload(api, image_a).status_code == 200
    before = _durable_state(project)

    use_upload_claim_registration(monkeypatch, _fail_manifest)
    assert _upload(api, solid_png_bytes((0, 100, 200), size=(64, 64))).status_code == 500
    assert _durable_state(project) == before

    _cleanup(api)
    project_dir = project.get_project_path("demo")

    [record] = _history(project)["versions"]
    content_version = VersionManager(project_dir).find_content_version("characters", record["content_version_id"])
    assert content_version is not None
    assert (await ensure_content_version_file(project_dir, content_version)).read_bytes() == image_a
    assert content_version.stored is None


async def _upload_while_other_project_fails(api, image: bytes, bucket, monkeypatch):
    """先阻塞 demo 上传，等 other 上传相同内容返回 502 后再放行。"""
    uploading, release = threading.Event(), threading.Event()
    put = bucket.put_object
    puts = 0

    def put_object(*, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
        nonlocal puts
        puts += 1
        if puts == 1:
            uploading.set()
            release.wait(10)
        elif puts == 2:
            raise s3_client_error(503, "ServiceUnavailable")
        return put(Bucket=Bucket, Key=Key, Body=Body, ContentType=ContentType)

    monkeypatch.setattr(bucket, "put_object", put_object)
    first = asyncio.create_task(asyncio.to_thread(_upload, api, image))
    try:
        assert await asyncio.to_thread(uploading.wait, 10)
        assert (await asyncio.to_thread(_upload, api, image, "other")).status_code == 502
    finally:
        release.set()
    return await first


async def test_upload_confirmed_while_another_project_retakes_the_same_object_stays_stored(
    api, bound_db_factory, project, bucket, monkeypatch
):
    """两个项目同时保存同一字节的新图片：后到的提交接手了上传与补偿，它上传失败时，先到那次已确认的对象仍记为已保存，
    可以登记新的引用，项目照常持有它。"""
    await _remote(bound_db_factory)
    image = solid_png_bytes((30, 140, 60), size=(64, 64))
    first = await _upload_while_other_project_fails(api, image, bucket, monkeypatch)
    assert first.status_code == 200

    [row] = await _objects(bound_db_factory)
    assert row.state == "stored"
    assert {(ref.holder_id, ref.state) for ref in await _refs(bound_db_factory)} == {("demo", "active")}
    locator = ObjectLocator(row.connection_id, row.bucket, row.object_key)
    assert await add_reference(locator, task_holder("ingest:1"), "content-version", session_factory=bound_db_factory)


async def _assert_shared_object_reclaimed(sessions) -> None:
    [row] = await _objects(sessions)
    assert row.state == "deleted"
    assert await _refs(sessions) == []
    async with sessions() as session:
        assert await holding_object_count(session, row.connection_id) == 0


async def test_same_object_failed_by_both_concurrent_uploads_is_reclaimed_by_the_last_settlement(
    api, bound_db_factory, project, bucket, monkeypatch
):
    """两个项目同时保存同一字节的新图片且都上传失败：后到的提交先结算时先到那次的占用还在，最后结算的一次补偿删除，
    对象不停在上传中、不占用连接。"""
    await _remote(bound_db_factory)
    image = solid_png_bytes((70, 20, 210), size=(64, 64))
    uploading, release = threading.Event(), threading.Event()
    puts = 0

    def put_object(*, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
        nonlocal puts
        puts += 1
        if puts == 1:
            uploading.set()
            release.wait(10)
        raise s3_client_error(503, "ServiceUnavailable")

    monkeypatch.setattr(bucket, "put_object", put_object)
    first = asyncio.create_task(asyncio.to_thread(_upload, api, image))
    try:
        assert await asyncio.to_thread(uploading.wait, 10)
        assert (await asyncio.to_thread(_upload, api, image, "other")).status_code == 502
        [pending] = await _objects(bound_db_factory)
        assert pending.state == "uploading"
    finally:
        release.set()
    assert (await first).status_code == 502

    await _assert_shared_object_reclaimed(bound_db_factory)


async def test_shared_object_confirmed_by_a_commit_that_then_fails_is_reclaimed_when_its_last_hold_goes(
    api, bound_db_factory, project, bucket, monkeypatch
):
    """两个项目同时保存同一字节的新图片：后到的提交接手后上传失败先结算，先到那次确认了上传却没能发布版本。
    最后一个占用撤下时对象没有任何引用，照常回收，不留下无人引用却占用连接的已保存对象。"""
    await _remote(bound_db_factory)
    image = solid_png_bytes((90, 200, 30), size=(64, 64))
    use_upload_claim_registration(monkeypatch, _fail_manifest)
    first = await _upload_while_other_project_fails(api, image, bucket, monkeypatch)
    assert first.status_code == 500

    await _assert_shared_object_reclaimed(bound_db_factory)


async def test_startup_settlement_skips_a_commit_still_running_in_this_process(
    api, bound_db_factory, project, bucket, monkeypatch
):
    """启动补做在后台进行时，刚开始的远端上传还在传：补做不把它当作中断的提交，上传照常发布并持有对象。"""
    await _remote(bound_db_factory)
    image = solid_png_bytes((200, 120, 40), size=(64, 64))
    uploading, release = threading.Event(), threading.Event()
    put = bucket.put_object

    def put_object(*, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
        uploading.set()
        release.wait(10)
        return put(Bucket=Bucket, Key=Key, Body=Body, ContentType=ContentType)

    monkeypatch.setattr(bucket, "put_object", put_object)
    upload = asyncio.create_task(asyncio.to_thread(_upload, api, image))
    try:
        assert await asyncio.to_thread(uploading.wait, 10)
        assert await recover_formal_commits(bound_db_factory, project_path_of=project.get_project_path) == 0
        assert _held(await _refs(bound_db_factory)) == {("demo", "pending")}
    finally:
        release.set()
    assert (await upload).status_code == 200

    [row] = await _objects(bound_db_factory)
    assert row.state == "stored"
    assert _held(await _refs(bound_db_factory)) == {("demo", "active")}
    assert row.object_key in bucket.stored_keys()


async def test_commit_failure_deletes_only_new_unreferenced_objects_and_retries(
    api, bound_db_factory, project, bucket, monkeypatch
):
    """正式提交失败：本次新建的对象删除失败时保留原因并重试；复用的共享对象不删。"""
    await _remote(bound_db_factory)
    shared = solid_png_bytes((40, 80, 120), size=(64, 64))
    assert _upload(api, shared, project_name="other").status_code == 200
    original = solid_png_bytes((1, 1, 1), size=(64, 64))
    assert _upload(api, original).status_code == 200
    before = _durable_state(project)

    use_upload_claim_registration(monkeypatch, _fail_manifest)
    assert _upload(api, shared).status_code == 500
    shared_key = next(
        row.object_key
        for row in await _objects(bound_db_factory)
        if row.content_digest == hashlib.sha256(shared).hexdigest()
    )
    assert shared_key in bucket.stored_keys()

    bucket.fail.add("delete")
    fresh = solid_png_bytes((210, 30, 90), size=(64, 64))
    assert _upload(api, fresh).status_code == 500
    assert _durable_state(project) == before
    fresh_row = next(
        row for row in await _objects(bound_db_factory) if row.content_digest == hashlib.sha256(fresh).hexdigest()
    )
    assert fresh_row.state == "orphaned"
    assert fresh_row.last_error == "provider:ServiceUnavailable"
    assert fresh_row.object_key in bucket.stored_keys()

    bucket.fail.clear()
    assert await sweep_formal_objects(bound_db_factory, now=utc_now() + timedelta(days=1)) == 1
    assert fresh_row.object_key not in bucket.stored_keys()
    assert shared_key in bucket.stored_keys()
    states = {row.object_key: row.state for row in await _objects(bound_db_factory)}
    assert states[fresh_row.object_key] == "deleted"
    assert states[shared_key] == "stored"
    assert sorted((ref.holder_id, ref.state) for ref in await _refs(bound_db_factory)) == [
        ("demo", "active"),
        ("other", "active"),
    ]

    _cleanup(api)
    project_dir = project.get_project_path("demo")
    [record] = _history(project)["versions"]
    content_version = VersionManager(project_dir).find_content_version("characters", record["content_version_id"])
    assert content_version is not None
    assert content_version.stored is not None
    assert (await ensure_content_version_file(project_dir, content_version)).read_bytes() == original


async def test_interrupted_commit_is_settled_on_startup(bound_db_factory, project, bucket):
    """进程在上传后、写版本记录前退出：下次启动按版本历史结算，删除没有引用的新对象。"""
    await _remote(bound_db_factory)
    key = "arcreel-materials/sha256/ab/abcdef.png"
    async with bound_db_factory() as session:
        connection = await ObjectStorageConnectionRepository(session).get()
        assert connection is not None
        row = FormalObject(
            connection_id=connection.id,
            endpoint=connection.endpoint,
            bucket=BUCKET,
            object_key=key,
            content_digest="ab" * 32,
            size=3,
            state="stored",
            created_attempt="crashed-attempt",
            delete_attempts=0,
        )
        session.add(row)
        await session.flush()
        session.add(
            FormalObjectRef(
                object_id=row.id, holder_kind="project", holder_id="demo", attempt_id="crashed-attempt", state="pending"
            )
        )
        await session.commit()
    bucket.objects[(BUCKET, key)] = b"abc"

    assert await recover_formal_commits(bound_db_factory, project_path_of=project.get_project_path) == 1
    assert bucket.stored_keys() == []
    [settled] = await _objects(bound_db_factory)
    assert settled.state == "deleted"
    assert await _refs(bound_db_factory) == []


@pytest.mark.parametrize("action", ["delete", "bucket", "endpoint"])
@pytest.mark.parametrize("cleanup", [True, False])
async def test_connection_departure_disposes_all_unprotected_records(api, bound_db_factory, bucket, action, cleanup):
    assert api.put("/api/v1/object-storage/connection", json=CONNECTION).is_success
    async with bound_db_factory() as session:
        conn = await ObjectStorageConnectionRepository(session).get()
        assert conn is not None
        for i, state in enumerate(["stored", "orphaned", "stored", "deleted"]):
            row = FormalObject(
                connection_id=conn.id,
                endpoint=conn.endpoint,
                bucket=conn.bucket,
                object_key=f"arcreel-materials/{i}.png",
                content_digest=str(i) * 64,
                state=state,
            )
            session.add(row)
            await session.flush()
            if i == 2:
                session.add(
                    FormalObjectRef(
                        object_id=row.id,
                        holder_kind="task",
                        holder_id="ingest:42",
                        content_version_id="cv",
                        state="active",
                    )
                )
            if state != "deleted":
                bucket.objects[(BUCKET, row.object_key)] = b"image"
        session.add(
            RelayObject(
                connection_id=conn.id, endpoint=conn.endpoint, bucket=conn.bucket, object_key="arcreel-relay/new.png"
            )
        )
        bucket.objects[(BUCKET, "arcreel-relay/new.png")] = b"relay"
        bucket.objects[(BUCKET, "user-owned.png")] = b"untouched"
        await session.commit()
    if action == "delete":
        response = api.delete(f"/api/v1/object-storage/connection?delete_remote_objects={str(cleanup).lower()}")
    else:
        change = {"bucket": "next-bucket"} if action == "bucket" else {"endpoint": "tos-next.example.invalid"}
        response = api.put(
            "/api/v1/object-storage/connection", json={**CONNECTION, **change, "delete_remote_objects": cleanup}
        )
    assert response.status_code == 200, response.text
    assert response.json()["cleanup_failures"] == {}
    assert await _objects(bound_db_factory) == []
    assert await _refs(bound_db_factory) == []
    async with bound_db_factory() as session:
        assert list((await session.execute(select(RelayObject))).scalars()) == []
    assert bucket.objects == (
        {(BUCKET, "user-owned.png"): b"untouched"}
        if cleanup
        else {
            (BUCKET, "user-owned.png"): b"untouched",
            (BUCKET, "arcreel-materials/0.png"): b"image",
            (BUCKET, "arcreel-materials/1.png"): b"image",
            (BUCKET, "arcreel-materials/2.png"): b"image",
            (BUCKET, "arcreel-relay/new.png"): b"relay",
        }
    )


@pytest.mark.parametrize("action", ["delete", "bucket"])
async def test_connection_disposal_finishes_after_cancellation_during_remote_delete(
    api, bound_db_factory, bucket, monkeypatch, action
):
    assert api.put("/api/v1/object-storage/connection", json=CONNECTION).is_success
    async with bound_db_factory() as session:
        conn = await ObjectStorageConnectionRepository(session).get()
        assert conn is not None
        session.add(
            RelayObject(connection_id=conn.id, endpoint=conn.endpoint, bucket=conn.bucket, object_key="arcreel-relay/x")
        )
        await session.commit()
    bucket.objects[(BUCKET, "arcreel-relay/x")] = b"relay"
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()

    class PausedDelete:
        def delete_object(self, **kwargs):
            bucket.delete_object(**kwargs)
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(timeout=10), "test did not release the delete"

    use_object_storage_sdk(monkeypatch, lambda config: PausedDelete())
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=api.app), base_url="http://test") as client:
        request = (
            client.delete("/api/v1/object-storage/connection")
            if action == "delete"
            else client.put("/api/v1/object-storage/connection", json={**CONNECTION, "bucket": "next-bucket"})
        )
        deleting = asyncio.create_task(request)
        try:
            await asyncio.wait_for(entered.wait(), 10)
            deleting.cancel()
        finally:
            release.set()
        response = await asyncio.wait_for(deleting, 10)
    assert response.status_code == 200, response.text
    assert response.json()["cleanup_failures"] == {}
    assert bucket.objects == {}
    async with bound_db_factory() as session:
        assert list((await session.execute(select(RelayObject))).scalars()) == []
    connection = api.get("/api/v1/object-storage/connection").json()["connection"]
    assert connection is None if action == "delete" else connection["bucket"] == "next-bucket"


@pytest.mark.parametrize("kind", ["formal", "relay"])
async def test_disposal_does_not_reinterpret_legacy_locations_against_the_current_bucket(
    api, bound_db_factory, bucket, kind
):
    assert api.put("/api/v1/object-storage/connection", json=CONNECTION).is_success
    key = "arcreel-materials/old" if kind == "formal" else "arcreel-relay/old"
    async with bound_db_factory() as session:
        conn = await ObjectStorageConnectionRepository(session).get()
        assert conn is not None
        values = {"connection_id": conn.id, "endpoint": conn.endpoint, "bucket": "previous-bucket", "object_key": key}
        session.add(
            FormalObject(**values, content_digest="f" * 64, state="orphaned")
            if kind == "formal"
            else RelayObject(**values)
        )
        await session.commit()
    bucket.objects[(BUCKET, key)] = b"belongs-to-current-bucket"
    response = api.delete("/api/v1/object-storage/connection")
    assert response.status_code == 200, response.text
    assert response.json() == {"cleanup_failures": {"unavailable": 1}}
    assert bucket.objects == {(BUCKET, key): b"belongs-to-current-bucket"}
    assert bucket.calls == []
    assert await _objects(bound_db_factory) == []
    async with bound_db_factory() as session:
        assert list((await session.execute(select(RelayObject))).scalars()) == []


@pytest.mark.parametrize("held_by", ["uploading", "referenced_orphan"])
async def test_objects_that_may_still_be_read_keep_blocking_connection_changes(
    api, bound_db_factory, project, bucket, held_by
):
    """进行中的提交（上传未确认）与仍有引用的待删除对象可能被读取，照旧挡住更换 Endpoint 与删除连接。"""
    assert api.put("/api/v1/object-storage/connection", json=CONNECTION).status_code == 200
    async with bound_db_factory() as session:
        connection = await ObjectStorageConnectionRepository(session).get()
        assert connection is not None
        row = FormalObject(
            connection_id=connection.id,
            endpoint=connection.endpoint,
            bucket=BUCKET,
            object_key="arcreel-materials/sha256/cd/cdef.png",
            content_digest="cd" * 32,
            size=3,
            state="uploading" if held_by == "uploading" else "orphaned",
            created_attempt="attempt-in-flight",
            delete_attempts=0,
        )
        session.add(row)
        await session.flush()
        session.add(
            FormalObjectRef(
                object_id=row.id,
                holder_kind="project",
                holder_id="demo",
                attempt_id="attempt-in-flight",
                state="pending",
            )
        )
        await session.commit()

    moved = api.put(
        "/api/v1/object-storage/connection", json={**CONNECTION, "endpoint": "https://tos-s3-cn-shanghai.volces.com"}
    )
    assert moved.status_code == 409
    assert api.delete("/api/v1/object-storage/connection").status_code == 409
    [kept] = await _objects(bound_db_factory)
    assert kept.last_error is None


async def test_old_locator_is_not_reinterpreted_against_another_bucket(api, bound_db_factory, project, bucket):
    """连接被绕过保护换成另一个桶时，旧定位明确不可读，不会去新桶里按同名 key 取图。"""
    await _remote(bound_db_factory)
    assert _upload(api, solid_png_bytes((9, 9, 9), size=(64, 64))).status_code == 200
    _cleanup(api)
    async with bound_db_factory() as session:
        connection = await ObjectStorageConnectionRepository(session).get()
        assert connection is not None
        connection.bucket = "another-bucket"
        await session.commit()

    resp = api.get("/api/v1/files/demo/characters/Alice.png")
    assert resp.status_code == 409
    assert not any(op == "get" for op, _, _key in bucket.calls)


def _link(project_name: str, record: dict[str, Any], provider_asset_id: str) -> ProviderAssetLink:
    return ProviderAssetLink(
        project_name=project_name,
        content_version_id=record["content_version_id"],
        content_digest=record["content_digest"],
        resource_type="characters",
        resource_id="Alice",
        version=record["version"],
        locator_path=record["file"],
        origin="upload",
        account_id=1,
        account_identity="TEST-identity",
        site="volcengine",
        region="cn-beijing",
        provider_project_name="film",
        state="active",
        provider_asset_id=provider_asset_id,
        submit_name=f"Alice-{provider_asset_id}",
        selected=True,
        check_attempts=0,
    )


async def _object_of(sessions, record: dict[str, Any]) -> FormalObject:
    return next(row for row in await _objects(sessions) if row.object_key == record["storage"]["key"])


@pytest.mark.parametrize("sqlite", [False, True])
async def test_trashed_remote_version_keeps_its_object_until_the_record_is_purged(
    api, bound_db_factory, project, bucket, sqlite
):
    """删除远端历史版本：回收站持有引用，恢复回同一内容版本与对象；彻底删除后回收对象，删除失败可重试。"""
    if not sqlite:
        use_legacy_history(project.get_project_path("demo"))
    await _remote(bound_db_factory)
    image_b = solid_png_bytes((10, 120, 10), size=(64, 64))
    assert _upload(api, image_b).status_code == 200
    assert _upload(api, solid_png_bytes((120, 10, 10), size=(64, 64))).status_code == 200
    record_b, record_c = _history(project)["versions"]
    project_dir = project.get_project_path("demo")

    deleted = api.delete("/api/v1/projects/demo/file-view", params={"path": record_b["file"]})
    assert deleted.status_code == 200, deleted.text
    assert await reconcile_and_collect("demo", project_dir, bound_db_factory) == 0
    assert {(ref.content_version_id, ref.state) for ref in await _refs(bound_db_factory)} == {
        (record_b["content_version_id"], "trashed"),
        (record_c["content_version_id"], "active"),
    }
    assert record_b["storage"]["key"] in bucket.stored_keys()

    puts = bucket.calls.count(("put", BUCKET, record_b["storage"]["key"]))
    restored = api.post(f"/api/v1/projects/demo/trash/{deleted.json()['record']['id']}/restore")
    assert restored.status_code == 200, restored.text
    back = _history(project)["versions"][-1]
    assert (back["content_version_id"], back["storage"]) == (record_b["content_version_id"], record_b["storage"])
    assert bucket.calls.count(("put", BUCKET, record_b["storage"]["key"])) == puts

    _cleanup(api)
    history = api.get(f"/api/v1/files/demo/{back['file']}")
    assert history.status_code == 200
    assert history.content == image_b

    again = api.delete("/api/v1/projects/demo/file-view", params={"path": back["file"]})
    assert again.status_code == 200, again.text
    bucket.fail.add("delete")
    assert api.delete(f"/api/v1/projects/demo/trash/{again.json()['record']['id']}").status_code == 200
    freed = await _object_of(bound_db_factory, record_b)
    assert (freed.state, freed.last_error) == ("orphaned", "provider:ServiceUnavailable")
    assert freed.object_key in bucket.stored_keys()

    bucket.fail.clear()
    assert await sweep_formal_objects(bound_db_factory, now=utc_now() + timedelta(days=1)) == 1
    assert bucket.stored_keys() == [record_c["storage"]["key"]]
    assert (await _object_of(bound_db_factory, record_c)).state == "stored"


async def test_deleted_project_keeps_objects_until_purged_and_shared_objects_survive(
    api, bound_db_factory, project, bucket, monkeypatch
):
    """项目删除后对象仍保留、可整体恢复；彻底删除只回收没有其他引用的对象，供应商素材关联不受影响。"""
    await _remote(bound_db_factory)
    shared = solid_png_bytes((90, 30, 160), size=(64, 64))
    assert _upload(api, shared, project_name="other").status_code == 200
    assert _upload(api, shared).status_code == 200
    assert _upload(api, solid_png_bytes((160, 90, 30), size=(64, 64))).status_code == 200
    record_shared, record_own = _history(project)["versions"]
    shared_row = await _object_of(bound_db_factory, record_shared)
    async with bound_db_factory() as session:
        session.add(_link("demo", record_own, "asset-own"))
        session.add(
            FormalObjectRef(
                object_id=shared_row.id,
                holder_kind="project",
                holder_id="demo",
                attempt_id="importing",
                state="pending",
            )
        )
        await session.commit()

    with build_projects_client(monkeypatch, project, session_factory=bound_db_factory) as projects_api:
        assert projects_api.delete("/api/v1/projects/demo").status_code == 200
        [entry] = projects_api.get("/api/v1/deleted-projects").json()["projects"]
        layout = project.layout
        assert await retain_formal_objects(layout.projects_dir, layout.deleted_projects_dir, bound_db_factory) == 0
        assert {(ref.holder_id, ref.state) for ref in await _refs(bound_db_factory)} == {
            ("other", "active"),
            (entry["id"], "active"),
            ("demo", "pending"),
        }
        assert record_own["storage"]["key"] in bucket.stored_keys()

        assert projects_api.delete(f"/api/v1/deleted-projects/{quote(entry['id'], safe='')}").status_code == 200
    assert bucket.stored_keys() == [record_shared["storage"]["key"]]
    assert {ref.holder_id for ref in await _refs(bound_db_factory)} == {"other", "demo"}
    async with bound_db_factory() as session:
        [link] = (await session.execute(select(ProviderAssetLink))).scalars()
    assert (link.provider_asset_id, link.project_name) == ("asset-own", entry["id"])
    assert not any(op == "delete" and key == record_shared["storage"]["key"] for op, _, key in bucket.calls)


class _PausedSettlement:
    """让正式提交的第一次结算停在发布版本之后、结算之前；``crash`` 时这次结算不再发生（进程在此处退出）。"""

    def __init__(self, monkeypatch, *, crash: bool = False) -> None:
        self.ready = threading.Event()
        self.release = threading.Event()
        original = ObjectContentStorage.finish
        paused = self

        async def finish(storage: ObjectContentStorage) -> None:
            if not paused.ready.is_set():
                paused.ready.set()
                await asyncio.to_thread(paused.release.wait, 10)
                if crash:
                    return
            await original(storage)

        monkeypatch.setattr(ObjectContentStorage, "finish", finish)

    async def wait(self) -> None:
        assert await asyncio.to_thread(self.ready.wait, 10)


def _held(refs: list[FormalObjectRef]) -> set[tuple[str, str]]:
    return {(ref.holder_id, ref.state) for ref in refs}


@pytest.mark.parametrize("settled_by", ["commit", "startup"])
async def test_asset_trashed_before_its_upload_settles_keeps_the_object(
    api, bound_db_factory, project, bucket, monkeypatch, settled_by
):
    """正式上传发布版本后、结算前，工作文件被清理、资产被删进回收站：结算（或启动补做）连同回收站一起记引用，
    对象不被补偿删除，恢复后预览从对象存储取回。"""
    await _remote(bound_db_factory)
    paused = _PausedSettlement(monkeypatch, crash=settled_by == "startup")
    image = solid_png_bytes((60, 160, 200), size=(64, 64))
    upload = asyncio.create_task(asyncio.to_thread(_upload, api, image))
    try:
        await paused.wait()
        assert _held(await _refs(bound_db_factory)) == {("demo", "pending")}
        assert (await asyncio.to_thread(_cleanup, api))["removed"] == 2
        deleted = await asyncio.to_thread(api.delete, "/api/v1/projects/demo/characters/Alice")
        assert deleted.status_code == 200, deleted.text
    finally:
        paused.release.set()
    assert (await upload).status_code == 200
    if settled_by == "startup":
        assert await recover_formal_commits(bound_db_factory, project_path_of=project.get_project_path, running=()) == 1

    key = formal_object_key(hashlib.sha256(image).hexdigest(), ".png")
    assert bucket.stored_keys() == [key]
    assert _held(await _refs(bound_db_factory)) == {("demo", "trashed")}
    [record] = api.get("/api/v1/projects/demo/trash").json()["records"]
    restored = api.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")
    assert restored.status_code == 200, restored.text
    preview = api.get("/api/v1/files/demo/characters/Alice.png")
    assert preview.status_code == 200, preview.text
    assert preview.content == image


def _export_archive(client: TestClient) -> bytes:
    token = client.post("/api/v1/projects/demo/export/token", params={"scope": "full"})
    assert token.status_code == 200, token.text
    exported = client.get(
        "/api/v1/projects/demo/export", params={"scope": "full", "download_token": token.json()["download_token"]}
    )
    assert exported.status_code == 200, exported.text
    return exported.content


async def test_overwrite_import_retires_the_old_projects_unsettled_version_with_the_tombstone(
    api, bound_db_factory, project, bucket, monkeypatch
):
    """旧项目刚发布、尚未结算的远端版本随墓碑保留；覆盖导入的新图片引用记在项目名下，彻底删除墓碑不影响它。"""
    await _remote(bound_db_factory)
    kept = solid_png_bytes((20, 120, 60), size=(64, 64))
    assert _upload(api, kept).status_code == 200
    with build_projects_client(monkeypatch, project, session_factory=bound_db_factory) as projects_api:
        archive = _export_archive(projects_api)
        paused = _PausedSettlement(monkeypatch)
        unsettled = solid_png_bytes((200, 120, 20), size=(64, 64))
        upload = asyncio.create_task(asyncio.to_thread(_upload, api, unsettled))
        try:
            await paused.wait()
            imported = await asyncio.to_thread(
                projects_api.post,
                "/api/v1/projects/import",
                files={"file": ("demo.zip", archive, "application/zip")},
                data={"confirm_report": "true", "conflict_policy": "overwrite"},
            )
            assert imported.status_code == 200, imported.text
        finally:
            paused.release.set()
        assert (await upload).status_code == 200
        [entry] = projects_api.get("/api/v1/deleted-projects").json()["projects"]
        tombstone = entry["id"]

        kept_key = formal_object_key(hashlib.sha256(kept).hexdigest(), ".png")
        unsettled_key = formal_object_key(hashlib.sha256(unsettled).hexdigest(), ".png")
        assert bucket.stored_keys() == sorted([kept_key, unsettled_key])
        by_key = {row.id: row.object_key for row in await _objects(bound_db_factory)}
        assert {(by_key[ref.object_id], ref.holder_id, ref.state) for ref in await _refs(bound_db_factory)} == {
            (kept_key, tombstone, "active"),
            (unsettled_key, tombstone, "active"),
            (kept_key, "demo", "active"),
        }
        layout = project.layout
        assert await retain_formal_objects(layout.projects_dir, layout.deleted_projects_dir, bound_db_factory) == 0

        assert projects_api.delete(f"/api/v1/deleted-projects/{quote(tombstone, safe='')}").status_code == 200
    assert bucket.stored_keys() == [kept_key]
    assert _held(await _refs(bound_db_factory)) == {("demo", "active")}
    _cleanup(api)
    preview = api.get("/api/v1/files/demo/characters/Alice.png")
    assert preview.status_code == 200
    assert preview.content == kept


async def test_remote_upload_published_while_the_project_is_being_deleted_is_refused(
    api, bound_db_factory, project, bucket, monkeypatch
):
    """项目删除补齐引用之后、目录移走之前，同项目的远端上传在上传前失败：墓碑里不会出现没被引用持有的远端版本。"""
    assert _upload(api, solid_png_bytes((200, 10, 10), size=(64, 64))).status_code == 200
    await _remote(bound_db_factory)
    filled, allow_retire = asyncio.Event(), asyncio.Event()
    settling, allow_finish = asyncio.Event(), asyncio.Event()
    retire, finish = project_retirement.retire_project_records, ObjectContentStorage.finish

    async def _retire_after_fill(session, project_name):
        filled.set()
        await allow_retire.wait()
        return await retire(session, project_name)

    async def _paused_finish(storage):
        settling.set()
        await allow_finish.wait()
        return await finish(storage)

    monkeypatch.setattr(project_retirement, "retire_project_records", _retire_after_fill)
    monkeypatch.setattr(ObjectContentStorage, "finish", _paused_finish)
    projects_app = build_projects_client(monkeypatch, project, session_factory=bound_db_factory).app
    upload_url = "/api/v1/projects/demo/upload/character?name=Alice"
    image = solid_png_bytes((10, 200, 10), size=(64, 64))
    async with (
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=api.app), base_url="http://test") as client,
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=projects_app), base_url="http://test") as projects_client,
    ):
        deleting = asyncio.create_task(projects_client.delete("/api/v1/projects/demo"))
        await asyncio.wait_for(filled.wait(), 10)
        uploading = asyncio.create_task(client.post(upload_url, files={"file": ("alice.png", image, "image/png")}))
        await asyncio.wait_for(settling.wait(), 10)
        cleanup = await client.post("/api/v1/object-storage/work-cache/cleanup", json={})
        assert cleanup.status_code == 200, cleanup.text
        allow_retire.set()
        deleted = await asyncio.wait_for(deleting, 10)
        allow_finish.set()
        uploaded = await asyncio.wait_for(uploading, 10)

    assert deleted.status_code == 200, deleted.text
    assert uploaded.status_code == 409, uploaded.text
    [tombstone] = list(project.layout.deleted_projects_dir.iterdir())
    history = read_version_history(tombstone)
    assert [record.get("storage") for record in history["characters"]["Alice"]["versions"]] == [None]
    assert bucket.objects == {}
    assert await _objects(bound_db_factory) == []
    assert await _refs(bound_db_factory) == []


async def test_choosing_remote_storage_and_deleting_the_connection_do_not_both_succeed(
    api, bound_db_factory, bucket, monkeypatch
):
    """把新增图片改为保存到对象存储与删除连接同时发生：两者串行，不会留下目标为对象存储而没有连接的状态。"""
    await _remote(bound_db_factory)
    await _target(bound_db_factory, "local")
    checked, proceed = asyncio.Event(), asyncio.Event()
    save_target = object_storage.set_new_content_target

    async def _paused(session, target):
        checked.set()
        await proceed.wait()
        await save_target(session, target)

    monkeypatch.setattr(object_storage, "set_new_content_target", _paused)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=api.app), base_url="http://test") as client:
        selecting = asyncio.create_task(
            client.put("/api/v1/object-storage/new-image-target", json={"target": "object_storage"})
        )
        await asyncio.wait_for(checked.wait(), 10)
        trying_lock, acquired_lock = asyncio.Event(), asyncio.Event()
        shared_lock = object_storage.connection_change_lock()

        @asynccontextmanager
        async def observed_lock():
            trying_lock.set()
            async with shared_lock:
                acquired_lock.set()
                yield

        monkeypatch.setattr(object_storage, "connection_change_lock", observed_lock)
        deleting = asyncio.create_task(client.delete("/api/v1/object-storage/connection"))
        await asyncio.wait_for(trying_lock.wait(), 10)
        assert not acquired_lock.is_set()
        proceed.set()
        selected = await asyncio.wait_for(selecting, 10)
        deleted = await asyncio.wait_for(deleting, 10)
        final = (await client.get("/api/v1/object-storage/connection")).json()

    assert selected.status_code == 200, selected.text
    assert deleted.status_code == 409, deleted.text
    assert final["connection"] is not None
    assert final["new_image_target"] == "object_storage"


async def test_connection_moved_before_the_first_object_is_registered_fails_the_commit(
    api, bound_db_factory, project, bucket, monkeypatch
):
    """提交取得连接后、登记首个对象前，另一位管理员把桶换掉：这次提交在上传前失败、不发布版本，之后的提交写新桶。"""
    await _remote(bound_db_factory)
    entered, release = threading.Event(), threading.Event()
    original = ObjectContentStorage.persist

    def persist(storage: ObjectContentStorage, *args: Any) -> Any:
        if not entered.is_set():
            entered.set()
            release.wait(10)
        return original(storage, *args)

    monkeypatch.setattr(ObjectContentStorage, "persist", persist)
    before = (project.get_project_path("demo") / "project.json").read_bytes()
    upload = asyncio.create_task(asyncio.to_thread(_upload, api, solid_png_bytes((5, 50, 150), size=(64, 64))))
    try:
        assert await asyncio.to_thread(entered.wait, 10)
        moved = await asyncio.to_thread(
            api.put, "/api/v1/object-storage/connection", json={**CONNECTION, "bucket": "replacement-bucket"}
        )
        assert moved.status_code == 200, moved.text
    finally:
        release.set()
    failed = await upload
    assert failed.status_code == 502, failed.text
    assert bucket.calls == []
    assert await _objects(bound_db_factory) == []
    assert (project.get_project_path("demo") / "project.json").read_bytes() == before
    assert "Alice" not in read_version_history(project.get_project_path("demo")).get("characters", {})

    assert _upload(api, solid_png_bytes((5, 50, 150), size=(64, 64))).status_code == 200
    assert {location[0] for location in bucket.objects} == {"replacement-bucket"}
    assert [row.bucket for row in await _objects(bound_db_factory)] == ["replacement-bucket"]


ALICE_RGB = (200, 10, 10)


async def _remote_alice_with_evicted_cache(api: TestClient, sessions, project: ProjectManager) -> dict[str, Any]:
    await _remote(sessions)
    assert _upload(api, solid_png_bytes(ALICE_RGB, size=(400, 400))).status_code == 200
    [record] = _history(project)["versions"]
    assert "storage" in record
    assert _cleanup(api)["removed"] == 2
    project_dir = project.get_project_path("demo")
    assert not (project_dir / "characters" / "Alice.png").exists()
    assert not (project_dir / record["file"]).exists()
    return record


async def test_video_reference_staging_freezes_evicted_remote_sheet_without_fetch_and_materializes_on_demand(
    api, bound_db_factory, project, bucket, tmp_path
):
    """视频任务冻结已淘汰远端参考图时不回源落盘（GET=0），只登记保护引用与不可变定位；仅在按需物化时回源。"""
    from lib.material.frozen_images import materialize_frozen_image
    from lib.script.reference_video.execution_checkpoint import cleanup_staged_provider_media_async

    record = await _remote_alice_with_evicted_cache(api, bound_db_factory, project)
    project_dir = project.get_project_path("demo")
    reference = ProviderMediaInput(
        path=project_dir / "characters" / "Alice.png",
        role="reference_image",
        logical_type="character",
        logical_name="Alice",
        kind="sheet",
    )
    gets_before = sum(1 for op, _, _ in bucket.calls if op == "get")

    [staged] = await stage_provider_media_for_task(project_dir, "task-1", (reference,))

    assert sum(1 for op, _, _ in bucket.calls if op == "get") == gets_before
    assert staged.sha256 == record["content_digest"]
    assert staged.staged_locator is None
    assert staged.storage is not None
    assert staged.content_version_id == record["content_version_id"]

    materialized = await materialize_frozen_image(staged.to_frozen_image_descriptor(project_dir), tmp_path / "mat")
    assert sum(1 for op, _, _ in bucket.calls if op == "get") == gets_before + 1
    assert hashlib.sha256(materialized.read_bytes()).hexdigest() == record["content_digest"]

    await cleanup_staged_provider_media_async(project_dir, "task-1")


async def test_owned_material_zero_fetch_trash_and_global_gc(api, project, bound_db_factory, bucket):
    from lib.db.models.material import GlobalMaterial
    from lib.material.global_library import cleanup_global_work_files
    from lib.material.global_materials import (
        adopt_global_to_project,
        create_global_material_from_bytes,
        delete_global_material,
        promote_project_to_global,
    )
    from lib.material.materials import delete_project_material, get_project_material, restore_project_material

    await _remote(bound_db_factory)
    root = project.get_project_path("demo")
    data = solid_png_bytes((10, 20, 30), size=(800, 400))
    source = await create_global_material_from_bytes(project.data_root, data, "test.png")
    assert (await cleanup_global_work_files(project.data_root, min_idle=timedelta(0))).removed == 1
    bucket.calls.clear()
    adopted = await adopt_global_to_project(project.data_root, root, source.id)
    promoted = await promote_project_to_global(project.data_root, root, adopted.id)
    assert len({item.content_version_id for item in (source, adopted, promoted)}) == 3
    assert not bucket.calls
    await delete_global_material(project.data_root, source.id)
    record = await delete_project_material(root, adopted.id)
    assert {(ref.holder_kind, ref.state) for ref in await _refs(bound_db_factory)} == {
        ("project", "trashed"),
        ("global_material", "active"),
    }
    await restore_project_material(root, record.id)
    assert get_project_material(root, adopted.id) == adopted
    assert not (root / adopted.relative_path).exists()
    from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool

    inspected = await run_declared_tool(
        "inspect_media",
        ToolHarness("demo", project.data_root, project),
        {
            "targets": [
                {"kind": "material", "material_id": adopted.id},
                {"kind": "material", "scope": "global", "material_id": promoted.id},
            ]
        },
    )
    assert len(inspected.value.images) == 1
    assert inspected.value.items[0]["relative_path"] == adopted.relative_path
    assert "relative_path" not in inspected.value.items[1]
    assert (root / adopted.relative_path).read_bytes() == data
    assert api.get("/api/v1/files/demo/" + adopted.relative_path).content == data
    url = "/api/v1/global-materials/images/" + Path(promoted.relative_path).name
    assert api.get(url + "?w=160").headers["content-type"] == "image/webp"
    assert api.get(url, headers={"Range": "bytes=0-5"}).content == data[:6]
    orphan = await create_global_material_from_bytes(project.data_root, solid_png_bytes((90, 5, 40)), "unshared.png")
    async with bound_db_factory() as session:
        await session.delete(await session.get_one(GlobalMaterial, orphan.id))
        await session.delete(await session.get_one(GlobalMaterial, promoted.id))
        await session.commit()
    await retain_formal_objects(project.projects_dir, session_factory=bound_db_factory)
    assert [(ref.holder_kind, ref.state) for ref in await _refs(bound_db_factory)] == [("project", "active")]
    assert source.storage
    assert bucket.stored_keys() == [source.storage["key"]]


def test_material_upload_rejects_truncated_jpeg(api):
    truncated = solid_image_bytes("JPEG", (0, 0, 255), size=(64, 64))[:-12]
    response = api.post("/api/v1/projects/demo/materials/upload", files={"file": ("image.jpg", truncated)})
    assert response.status_code == 422


SAVE_GLOBAL = "/api/v1/projects/demo/materials/save-to-global"
GLOBAL_LIST = "/api/v1/materials/global"
ALICE_SAVE = {"resource_type": "characters", "resource_id": "Alice", "operation_id": "first"}


def _save_global(api, **changes):
    response = api.post(SAVE_GLOBAL, json=ALICE_SAVE | changes)
    assert response.is_success, response.text
    return response.json()


def _preview_global(api, item):
    return api.get("/api/v1/global-materials/" + item["relative_path"].split("/", 1)[1]).content


@pytest.mark.parametrize("remote", [False, True])
async def test_direct_global_copy_survives_project_purge_and_can_be_adopted(
    api, project, bound_db_factory, bucket, monkeypatch, remote
):
    image = solid_png_bytes(ALICE_RGB, size=(400, 400))
    if remote:
        original = await _remote_alice_with_evicted_cache(api, bound_db_factory, project)
    else:
        assert _upload(api, image).is_success
        original = _history(project)["versions"][0]
    item = _save_global(api)
    assert (item["scope"], item["name"], item["media_type"], item["width"], item["height"]) == (
        "global",
        "Alice",
        "image",
        400,
        400,
    )
    assert item["content_digest"] == hashlib.sha256(image).hexdigest()
    assert item["content_version_id"] != original["content_version_id"]
    assert item["storage"] == original.get("storage")
    assert item["source_detail"] == {
        "project_name": "demo",
        "resource_type": "characters",
        "resource_id": "Alice",
        "version": 1,
    }
    duplicate = _save_global(api, operation_id="second")
    assert duplicate["id"] != item["id"]
    assert duplicate["content_version_id"] != item["content_version_id"]
    assert api.delete(GLOBAL_LIST + "/" + duplicate["id"]).is_success
    assert api.get("/api/v1/files/demo/characters/Alice.png").content == image
    assert api.get("/api/v1/projects/demo/materials").json()["total"] == 0

    with build_projects_client(monkeypatch, project, session_factory=bound_db_factory) as projects_api:
        assert projects_api.delete("/api/v1/projects/demo").is_success
        [entry] = projects_api.get("/api/v1/deleted-projects").json()["projects"]
        assert projects_api.delete(f"/api/v1/deleted-projects/{quote(entry['id'], safe='')}").is_success
    assert api.get(GLOBAL_LIST).json()["items"] == [item]
    assert _preview_global(api, item) == image
    adopted = api.post("/api/v1/projects/other/materials/adopt-global", json={"material_id": item["id"]}).json()
    assert api.delete(GLOBAL_LIST + "/" + item["id"]).is_success
    assert api.get("/api/v1/files/other/" + adopted["relative_path"]).content == image


async def test_direct_save_replays_one_operation_and_preserves_selected_snapshot(api, project):
    first, second = (solid_png_bytes(rgb, size=(400, 400)) for rgb in [ALICE_RGB, (1, 2, 3)])
    assert _upload(api, first).is_success
    one, replay = await asyncio.gather(*(asyncio.to_thread(_save_global, api) for _ in range(2)))
    assert one == replay
    assert api.get(GLOBAL_LIST).json()["total"] == 1
    assert _upload(api, second).is_success
    assert _save_global(api) == one
    assert _preview_global(api, one) == first
    history = _history(project)
    past = _save_global(api, operation_id="past", version=1, name="Original")
    assert past["name"] == "Original"
    assert past["source_detail"]["version"] == 1
    assert _preview_global(api, past) == first
    assert _history(project) == history
    assert api.get("/api/v1/files/demo/characters/Alice.png").content == second
    assert api.get("/api/v1/projects/demo/materials").json()["total"] == 0


async def test_direct_save_unversioned_tail_frame_and_local_video(api, project, bound_db_factory):
    from tests.factories import make_test_clip

    root = project.get_project_path("demo")
    tail = root / "end_frames/scene_S1.png"
    tail.parent.mkdir(exist_ok=True)
    tail.write_bytes(solid_png_bytes(ALICE_RGB))
    item = _save_global(api, resource_type="end_frames", resource_id="S1")
    assert item["source_detail"]["version"] is None
    assert _preview_global(api, item) == tail.read_bytes()

    await _remote(bound_db_factory)
    clip = root / "videos/scene_S1.mp4"
    make_test_clip(clip, size="96x64", fps=20, seconds=0.5, tone=True)
    VersionManager(root).add_version("videos", "S1", "Pan left", clip)
    video = _save_global(api, resource_type="videos", resource_id="S1")
    assert (video["media_type"], video["prompt"], video["storage"]) == ("video", "Pan left", None)
    assert video["duration_seconds"] == pytest.approx(0.5, abs=0.1)
    assert _preview_global(api, video) == clip.read_bytes()


def test_direct_save_rejects_missing_unsafe_and_corrupt_sources(api, project, monkeypatch):
    assert _upload(api, solid_png_bytes(ALICE_RGB, size=(400, 400))).is_success
    for invalid in (
        {"resource_type": "audio"},
        {"resource_id": "../other"},
        {"url": "https://example.org"},
        {"resource_type": "scene_derivatives", "resource_id": "../Alice"},
        {"version": 0},
        {"operation_id": ""},
    ):
        assert api.post(SAVE_GLOBAL, json=ALICE_SAVE | invalid).status_code == 422
    for missing in ({"version": 2}, {"resource_id": "nobody"}):
        assert api.post(SAVE_GLOBAL, json=ALICE_SAVE | missing).status_code == 404
    snapshot = project.get_project_path("demo") / _history(project)["versions"][0]["file"]
    snapshot.write_bytes(b"corrupt")
    assert api.post(SAVE_GLOBAL, json=ALICE_SAVE).status_code == 409
    snapshot.unlink()
    assert api.post(SAVE_GLOBAL, json=ALICE_SAVE).status_code == 404
    assert api.get(GLOBAL_LIST).json()["total"] == 0
    monkeypatch.setenv("AUTH_ENABLED", "true")
    api.app.dependency_overrides.pop(get_current_user)
    assert api.post(SAVE_GLOBAL, json=ALICE_SAVE).status_code == 401


async def test_direct_save_failed_upload_cleans_files_and_refs_before_retry(api, project, bound_db_factory, bucket):
    from lib.infra.data_root_layout import GLOBAL_MATERIALS_DIRNAME

    image = solid_png_bytes(ALICE_RGB, size=(400, 400))
    assert _upload(api, image).is_success
    await _remote(bound_db_factory)
    bucket.fail.add("put")
    assert api.post(SAVE_GLOBAL, json=ALICE_SAVE).status_code == 502
    assert api.get(GLOBAL_LIST).json()["total"] == 0
    assert not await _refs(bound_db_factory)
    assert not bucket.stored_keys()
    assert not any(path.is_file() for path in (project.data_root / GLOBAL_MATERIALS_DIRNAME).rglob("*"))
    bucket.fail.clear()
    assert _preview_global(api, _save_global(api)) == image


def test_save_from_target_refuses_replaced_snapshot(api, project):
    assert _upload(api, solid_png_bytes((1, 2, 3), size=(400, 400))).is_success
    record = _history(project)["versions"][0]
    (project.get_project_path("demo") / record["file"]).write_bytes(solid_png_bytes((4, 5, 6)))
    base = "/api/v1/projects/demo/materials"
    response = api.post(
        base + "/save-from-target",
        json={"resource_type": "characters", "resource_id": "Alice", "version": record["version"]},
    )
    assert response.status_code == 409
    assert api.get(base).json()["total"] == 0


def test_owned_material_api_independent_copies_and_sources(api, project):
    base = "/api/v1/projects/demo/materials"
    glob = "/api/v1/materials/global"
    data = solid_png_bytes((200, 50, 30), size=(640, 320))
    response = api.post(base + "/upload", files={"file": ("image.png", data)})
    assert response.status_code == 200, response.text
    item = response.json()
    assert (item["width"], item["height"]) == (640, 320)
    url = base + "/" + item["id"]
    assert api.patch(url, json={"favorite": True, "name": "Autumn"}).status_code == 200
    assert api.get(base + "?favorite=true&q=aut&media_type=image").json()["total"] == 1
    assert not api.get(base + "?favorite=false").json()["items"]
    copy = api.post(url + "/promote-global").json()
    assert api.patch(glob + "/" + copy["id"], json={"favorite": True, "name": "copy"}).is_success
    assert api.get(glob + "?favorite=true&q=copy").json()["total"] == 1
    result = api.post(
        url + "/apply", json={"target_kind": "asset_sheet", "asset_type": "character", "asset_name": "Alice"}
    )
    assert result.is_success, result.text
    source = api.get(base + "/sources?source_category=asset_sheet").json()["items"][0]
    assert source["read_only"]
    assert source["resource_id"] == "Alice"
    saved = api.post(
        base + "/save-from-target",
        json={"resource_type": "characters", "resource_id": "Alice", "version": source["version"]},
    )
    assert saved.is_success, saved.text
    assert saved.json()["id"] != item["id"]
    assert api.get(url + "/impact").json()["active_usages"] == []
    trash = api.delete(url).json()["trash_id"]
    assert api.get("/api/v1/files/demo/" + item["relative_path"]).status_code == 404
    assert api.get("/api/v1/files/demo/characters/Alice.png").content == data
    assert api.post(f"/api/v1/projects/demo/trash/{trash}/restore").is_success
    assert api.get("/api/v1/files/demo/" + item["relative_path"]).content == data
    adopted = api.post(base + "/adopt-global", json={"material_id": copy["id"]}).json()
    assert api.post(glob + "/batch-delete", json={"material_ids": [copy["id"]]}).json()["deleted"] == [copy["id"]]
    assert api.get("/api/v1/files/demo/" + adopted["relative_path"]).content == data
    asset = project.get_global_assets_root() / "character" / "test.png"
    asset.write_bytes(data)
    thumb = api.get("/api/v1/global-assets/character/test.png?w=160")
    assert thumb.headers["content-type"] == "image/webp"
    assert (
        api.get(
            "/api/v1/global-assets/character/test.png?w=160", headers={"If-None-Match": thumb.headers["etag"]}
        ).status_code
        == 304
    )


async def test_owned_material_local_av_and_legacy_bgm(api, project, bound_db_factory, tmp_path):
    from tests.factories import make_test_clip, wav_bytes

    await _remote(bound_db_factory)
    base = "/api/v1/projects/demo/materials"
    clip = tmp_path / "video.mp4"
    make_test_clip(clip, size="96x64", fps=20, seconds=0.5, tone=True)
    response = api.post(base + "/upload", files={"file": ("video.mp4", clip.read_bytes())})
    assert response.is_success, response.text
    video = response.json()
    assert (video["width"], video["height"], video["has_audio"], video["storage"]) == (96, 64, True, None)
    assert video["duration_seconds"] == pytest.approx(0.5, abs=0.1)
    short = api.post("/api/v1/materials/global/upload", files={"file": ("effect.wav", wav_bytes(0.1, tone_hz=440))})
    assert short.is_success, short.text
    assert short.json()["duration_seconds"] == pytest.approx(0.1, abs=0.01)
    assert short.json()["storage"] is None
    track = wav_bytes(1.0, tone_hz=330)
    assert api.post("/api/v1/projects/demo/upload/bgm", files={"file": ("rain.wav", track)}).is_success
    query = base + "?source_kind=legacy_bgm"
    (item,) = api.get(query).json()["items"]
    assert api.get(query).json()["total"] == 1
    trash = api.delete("/api/v1/projects/demo/bgm/" + item["source_detail"]["bgm_id"]).json()["trash_id"]
    assert api.get(query).json()["total"] == 0
    assert api.post(f"/api/v1/projects/demo/trash/{trash}/restore").is_success
    assert api.get(query).json()["items"] == [item]
    assert api.get("/api/v1/files/demo/" + item["relative_path"]).content == track


async def test_owned_material_impact_separates_current_and_history(api, project, bound_db_factory):
    from lib.db.models.task import Task
    from lib.project.reference_index import FileRole, ReferenceIndex

    base = "/api/v1/projects/demo/materials"
    item = api.post(base + "/upload", files={"file": ("scene.png", solid_png_bytes((1, 2, 3)))}).json()
    material_id = item["id"]
    root = project.get_project_path("demo")
    ref = {"material_id": material_id}
    (root / "scripts" / "ep.json").write_text(json.dumps({"shots": [{"refs": [ref]}]}))
    timelines = root / "edit_timelines" / "episode_1"
    timelines.mkdir(parents=True, exist_ok=True)
    history = root / "revisions" / "timeline" / "tl-12345678"
    history.mkdir(parents=True)
    (timelines / "tl-12345678.json").write_text(
        json.dumps(
            {"id": "tl-12345678", "name": "Cut A", "episode": 1, "latest": {"number": 2, "content": {"clips": [ref]}}}
        )
    )
    for number in (1, 2):
        (history / f"{number}.json").write_text(json.dumps({"clips": [ref]}))
    async with bound_db_factory() as session:
        for index, status in enumerate(("queued", "running", "succeeded", "failed", "cancelled"), start=1):
            session.add(
                Task(
                    task_id=status,
                    project_name="demo",
                    task_type="video",
                    media_type="video",
                    resource_id=f"E1S{index:02}",
                    payload_json={"refs": [ref]},
                    status=status,
                    queued_at=utc_now(),
                    updated_at=utc_now(),
                )
            )
        await session.commit()
    result = api.get(f"{base}/{material_id}/impact").json()
    assert result["active_usages"] == [{"file": "scripts/ep.json", "path": "/shots/0/refs/0/material_id"}]
    assert [tl["name"] for tl in result["current_timelines"]] == ["Cut A"]
    assert [rev["revision"] for rev in result["historical_revisions"]] == [1]
    assert sorted(task["task_id"] for task in result["active_tasks"]) == ["queued", "running"]
    assert ReferenceIndex.build(root).role_of(item["relative_path"]) == FileRole.REFERENCED


def test_owned_material_apply_survives_removing_the_source(api, project):
    project.save_script(
        "demo",
        {
            "episode": 1,
            "title": "E1",
            "content_mode": "narration",
            "segments": [
                {
                    "segment_id": "E1S01",
                    "novel_text": "test",
                    "duration_seconds": 5,
                    "characters_in_segment": [],
                    "scenes": [],
                    "props": [],
                    "image_prompt": "room",
                    "video_prompt": "pan",
                    "generated_assets": {"storyboard_image": None, "status": "pending"},
                }
            ],
        },
        "episode_1.json",
        validate=False,
    )
    base = "/api/v1/projects/demo/materials"
    content = solid_png_bytes((90, 40, 110))
    item = api.post(base + "/upload", files={"file": ("frame.png", content)}).json()
    url = base + "/" + item["id"]
    for target in ("storyboard", "end_frame", "style_reference"):
        response = api.post(
            url + "/apply", json={"target_kind": target, "script_file": "episode_1.json", "unit_id": "E1S01"}
        )
        assert response.is_success, response.text
    assert api.delete(url).is_success
    segment = project.load_script("demo", "episode_1.json")["segments"][0]
    for rel in (
        segment["generated_assets"]["storyboard_image"],
        segment["end_frame_image"],
        project.load_project("demo")["style_image"],
    ):
        assert api.get("/api/v1/files/demo/" + rel).content == content


def test_embedded_agent_cannot_delete_global_materials(api):
    from server.http.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, get_current_user

    glob = "/api/v1/materials/global"
    proj = "/api/v1/projects/demo/materials"
    created = api.post(glob + "/upload", files={"file": ("shared.png", solid_png_bytes((20, 40, 60)))})
    assert created.status_code == 200, created.text
    material_id = created.json()["id"]
    proj_created = api.post(proj + "/upload", files={"file": ("local.png", solid_png_bytes((60, 40, 20)))})
    assert proj_created.status_code == 200, proj_created.text
    proj_material_id = proj_created.json()["id"]

    previous = api.app.dependency_overrides.get(get_current_user)
    api.app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(
        id="default", sub=EMBEDDED_AGENT_SUB, role="admin"
    )
    try:
        assert api.patch(f"{glob}/{material_id}", json={"name": "hijacked", "favorite": True}).status_code == 403
        assert api.post(glob + "/upload", files={"file": ("other.png", solid_png_bytes((1, 2, 3)))}).status_code == 403
        assert api.delete(f"{glob}/{material_id}").status_code == 403
        assert api.post(f"{glob}/batch-delete", json={"material_ids": [material_id]}).status_code == 403
        assert api.post(glob + "/generate", json={"media_type": "image", "prompt": "p"}).status_code == 403
        assert api.post(proj + "/save-to-global", json=ALICE_SAVE).status_code == 403
        assert api.post(proj + "/generate", json={"media_type": "image", "prompt": "p"}).status_code == 403
        assert api.delete(f"{proj}/{proj_material_id}").status_code == 403
        assert api.post(f"{proj}/batch-delete", json={"material_ids": [proj_material_id]}).status_code == 403
    finally:
        if previous is None:
            api.app.dependency_overrides.pop(get_current_user, None)
        else:
            api.app.dependency_overrides[get_current_user] = previous

    assert [item["id"] for item in api.get(glob).json()["items"]] == [material_id]
    assert api.get(glob).json()["items"][0]["name"] == "shared"
    assert api.delete(f"{glob}/{material_id}").status_code == 200
    assert api.delete(f"{proj}/{proj_material_id}").status_code == 200


async def test_evaluation_recovers_evicted_snapshot_after_current_version_changes(
    api, bound_db_factory, project, bucket, tmp_path
):
    from arcreel_catalog_core import DecisionFacts
    from lib.db.models.task import Task
    from server.services.media_evaluation.post_generation import SavedMedia

    await _remote(bound_db_factory)
    image = solid_png_bytes((30, 200, 30))
    assert _upload(api, image).status_code == 200
    assert _upload(api, solid_png_bytes((200, 30, 30))).status_code == 200
    root = project.get_project_path("demo")
    snapshot = root / _history(project)["versions"][0]["file"]
    _cleanup(api)
    assert not snapshot.exists()
    target = tmp_path / "evaluation.png"
    media = SavedMedia(root, Task(media_type="image"), "characters", "Alice", 1, None)
    await media.snapshot(target, DecisionFacts(image_input=True))
    assert target.read_bytes() == image
