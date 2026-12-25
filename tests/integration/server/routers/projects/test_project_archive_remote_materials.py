"""归档与导入包含远端图片的项目：归档带真实内容，另一实例导入后按自己的全局设置保存，不依赖源实例的桶。

两个实例各有自己的项目目录、数据库与对象存储连接（同一个内存 TOS 替身里的两个桶）。真实编排：资产图经文件路由
上传（正式提交入口按全局设置选择保存位置），工作文件经对象存储路由的清理入口清理，归档经项目路由导出与导入，
预览与版本切换经公开文件路由与版本路由。只替换对象存储的网络边界：TOS SDK 在 ``create_sdk_client`` 换成内存桶。

归档同时带上图片的可用供应商素材关联，导入实例按推理凭证实际绑定的素材库账号选用（真实的绑定与选用规则，
调用通道只用一个报出推理凭证的替身）；源实例的关联记录直接写进它的数据库，不经供应商控制面。
"""

import asyncio
import hashlib
import io
import json
import zipfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Any

import aiosqlite
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lib.artifacts.version_manager import VersionManager
from lib.asset_library.bindings import account_scope, confirm_binding, get_bindable_credential
from lib.asset_library.generation_inputs import choose_reference_image_assets, reference_image_sources
from lib.backends.provider_assets import REFERENCE_IMAGE_ROLE, InferenceCredentialRef
from lib.config.repository import SystemSettingRepository
from lib.db import get_async_session
from lib.db.models.asset_library import AssetLibraryAccount, ProviderAssetLink
from lib.db.models.object_storage import FormalObject, FormalObjectRef
from lib.db.repositories.asset_library_repo import AssetLibraryRepository
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.material.formal_objects import MATERIAL_STORAGE_TARGET_SETTING
from lib.material.project_media import get_unversioned_media_locator, list_unversioned_media_locators
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.assets import products
from server.routers.generation import end_frames
from server.routers.projects import files, project_trash, projects, versions
from server.routers.system import object_storage
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import read_version_history
from tests.fakes import (
    bind_session_factory,
    use_object_storage_sdk,
    use_project_manager,
)
from tests.integration.server.derivative_sheet_support import solid_png_bytes
from tests.integration.server.routers.projects.test_remote_material_storage import MemoryBucket

SOURCE_BUCKET = "source-bucket"
TARGET_BUCKET = "target-bucket"
SOURCE_SK = "TEST-TOS-SECRET-SOURCE-3569"
TARGET_SK = "TEST-TOS-SECRET-TARGET-3569"
ASSET_AK = "TEST-ASSET-LIBRARY-AK-3649"
ASSET_SK = "TEST-ASSET-LIBRARY-SK-3649"
ARK_KEY = "TEST-ark-inference-key-3649"
ARK_DEFAULT = "https://ark.cn-beijing.volces.com/api/v3"


def _connection(bucket: str, secret: str) -> dict[str, str]:
    return {
        "region": "cn-beijing",
        "endpoint": "https://tos-s3-cn-beijing.volces.com",
        "bucket": bucket,
        "access_key_id": f"TEST-S3-AK-{bucket}",
        "secret_access_key": secret,
    }


@dataclass
class Instance:
    projects: ProjectManager
    sessions: async_sessionmaker[AsyncSession]
    api: TestClient


@contextmanager
def _serving(monkeypatch, root: Path, sessions: async_sessionmaker[AsyncSession]) -> Generator[Instance]:
    """启动一个实例：项目目录、数据库与路由都只属于它，退出时撤下全局替换。"""
    pm = ProjectManager(root / "projects")
    with monkeypatch.context() as patch:
        use_project_manager(patch, pm)
        bind_session_factory(patch, sessions)
        app = FastAPI()

        async def _session():
            async with sessions() as session:
                yield session

        app.dependency_overrides[get_async_session] = _session
        app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
        for router in (
            files.router,
            versions.router,
            object_storage.router,
            projects.router,
            end_frames.router,
            products.router,
            project_trash.router,
        ):
            app.include_router(router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        app.include_router(files.public_router, prefix="/api/v1")
        app.include_router(projects.self_auth_router, prefix="/api/v1")
        register_error_handlers(app)
        with TestClient(app) as api:
            yield Instance(pm, sessions, api)


def _memory_tos(monkeypatch) -> MemoryBucket:
    """两个实例共用的内存 TOS：对象按 (桶, key) 存放，各实例只经自己的连接访问自己的桶。"""
    memory = MemoryBucket()
    use_object_storage_sdk(monkeypatch, lambda config: memory)
    return memory


@pytest.fixture
def source_sessions(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db_engine, expire_on_commit=False)


async def _use_storage(sessions, target: str, connection: dict[str, str] | None = None) -> None:
    async with sessions() as session:
        if connection is not None:
            await ObjectStorageConnectionRepository(session).save(kind="s3", **connection)
        await SystemSettingRepository(session).set(MATERIAL_STORAGE_TARGET_SETTING, target)
        await session.commit()


def _upload(api: TestClient, content: bytes):
    response = api.post(
        "/api/v1/projects/demo/upload/character?name=Alice",
        files={"file": ("alice.png", content, "image/png")},
    )
    assert response.status_code == 200, response.text


def _cleanup(api: TestClient) -> int:
    response = api.post("/api/v1/object-storage/work-cache/cleanup", json={})
    assert response.status_code == 200, response.text
    return response.json()["removed"]


def _export(api: TestClient, scope: str):
    token = api.post("/api/v1/projects/demo/export/token", params={"scope": scope})
    if token.status_code != 200:
        return token
    return api.get(
        "/api/v1/projects/demo/export", params={"scope": scope, "download_token": token.json()["download_token"]}
    )


def _import(api: TestClient, archive: bytes):
    return api.post(
        "/api/v1/projects/import",
        files={"file": ("demo.zip", archive, "application/zip")},
        data={"confirm_report": "true"},
    )


def _history(pm: ProjectManager) -> list[dict[str, Any]]:
    return read_version_history(pm.get_project_path("demo"))["characters"]["Alice"]["versions"]


def _key(content: bytes) -> str:
    digest = hashlib.sha256(content).hexdigest()
    return f"arcreel-materials/sha256/{digest[:2]}/{digest}.png"


async def _create_account(sessions, access_key_id: str) -> AssetLibraryAccount:
    async with sessions() as session:
        account = await AssetLibraryRepository(session).create_account(
            site="volcengine",
            name=access_key_id,
            region="cn-beijing",
            project_name="default",
            access_key_id=access_key_id,
            secret_access_key=ASSET_SK,
        )
        await session.commit()
        return account


async def _link(sessions, account: AssetLibraryAccount, record: dict[str, Any], *, state: str, asset_id: str | None):
    """源实例里图片版本 ``record`` 在账号范围内选定的关联或入库任务。"""
    scope = account_scope(account)
    async with sessions() as session:
        session.add(
            ProviderAssetLink(
                project_name="demo",
                content_version_id=record["content_version_id"],
                content_digest=record["content_digest"],
                resource_type="characters",
                resource_id="Alice",
                version=record["version"],
                locator_path=record["file"],
                origin="upload",
                account_id=account.id,
                account_identity=scope.account_identity,
                site=scope.site,
                region=scope.region,
                provider_project_name=scope.project_name,
                state=state,
                provider_asset_id=asset_id,
                submit_name=f"Alice-{state}",
                selected=True,
                check_attempts=0,
            )
        )
        await session.commit()


@dataclass
class _Backend:
    """调用通道替身：只报出实际使用的推理凭证与可接受素材引用的槽位。"""

    inference_credential: InferenceCredentialRef
    provider_asset_roles: frozenset[str] = frozenset({REFERENCE_IMAGE_ROLE})


async def _bind_inference_credential(sessions, access_key_id: str, credential_id: int | None = None) -> _Backend:
    """目标实例的推理凭证确认绑定到 ``access_key_id`` 对应的素材库账号，返回使用这条凭证的调用通道。"""
    account = await _create_account(sessions, access_key_id)
    async with sessions() as session:
        if credential_id is None:
            credential_id = (
                await CredentialRepository(session).create(provider="ark", name="主 Key", api_key=ARK_KEY)
            ).id
        bindable = await get_bindable_credential(session, "builtin", credential_id)
        assert bindable is not None
        await confirm_binding(session, account, bindable)
        await session.commit()
    return _Backend(InferenceCredentialRef("builtin", credential_id, ARK_KEY, None, ARK_DEFAULT))


async def _reference_choice(instance: Instance, sessions, backend: _Backend):
    project_path = instance.projects.get_project_path("demo")
    sources = reference_image_sources(project_path, [(project_path / "characters" / "Alice.png", "Alice")])
    [choice] = await choose_reference_image_assets(
        sessions, backend=backend, project_name="demo", project_path=project_path, sources=sources
    )
    return choice


def _with_manifest(archive: bytes, edit) -> bytes:
    """改写归档信封后重新打包，其余成员原样保留。"""
    source = zipfile.ZipFile(io.BytesIO(archive))
    output = io.BytesIO()
    with source, zipfile.ZipFile(output, "w") as package:
        for info in source.infolist():
            data = source.read(info)
            if info.filename == "demo/arcreel-export.json":
                manifest = json.loads(data)
                edit(manifest)
                data = json.dumps(manifest).encode()
            package.writestr(info, data)
    return output.getvalue()


@contextmanager
def _source_instance(monkeypatch, tmp_path, sessions) -> Generator[Instance]:
    """源实例：项目 demo 里有角色 Alice，还没有资产图。"""
    with _serving(monkeypatch, tmp_path / "source", sessions) as source:
        source.projects.create_project("demo")
        source.projects.create_project_metadata("demo", "demo", "Anime", "narration")
        source.projects.add_character("demo", "Alice", "银发少女")
        yield source


IMAGE_A = solid_png_bytes((200, 10, 10), size=(96, 96))
IMAGE_B = solid_png_bytes((10, 200, 10), size=(96, 96))


@pytest.mark.parametrize("target", ["local", "object_storage"])
async def test_archive_carries_remote_content_and_imports_into_target_storage(
    monkeypatch, tmp_path, source_sessions, file_db_factory, target
):
    bucket = _memory_tos(monkeypatch)
    with _source_instance(monkeypatch, tmp_path, source_sessions) as source:
        _upload(source.api, IMAGE_A)
        await _use_storage(source_sessions, "object_storage", _connection(SOURCE_BUCKET, SOURCE_SK))
        _upload(source.api, IMAGE_B)
        source_history = _history(source.projects)
        assert [record.get("storage", {}).get("bucket") for record in source_history] == [None, SOURCE_BUCKET]
        account = await _create_account(source_sessions, ASSET_AK)
        other_account = await _create_account(source_sessions, "TEST-ASSET-LIBRARY-AK-OTHER")
        await _link(source_sessions, account, source_history[0], state="active", asset_id="asset-a")
        await _link(source_sessions, account, source_history[1], state="active", asset_id="asset-b")
        await _link(source_sessions, other_account, source_history[1], state="pending", asset_id=None)
        assert _cleanup(source.api) == 2
        source_dir = source.projects.get_project_path("demo")
        assert not (source_dir / "characters" / "Alice.png").exists()

        archives = {}
        for scope in ("current", "full"):
            response = _export(source.api, scope)
            assert response.status_code == 200, response.text
            archives[scope] = response.content

    for scope, archive in archives.items():
        with zipfile.ZipFile(io.BytesIO(archive)) as package:
            members = {name: package.read(name) for name in package.namelist() if not name.endswith("/")}
        assert members["demo/characters/Alice.png"] == IMAGE_B
        assert members[f"demo/{source_history[1]['file']}"] == IMAGE_B
        assert (f"demo/{source_history[0]['file']}" in members) is (scope == "full")
        assert not any(
            secret.encode() in data
            for data in members.values()
            for secret in (SOURCE_BUCKET, SOURCE_SK, ASSET_AK, ASSET_SK)
        )
        packed = json.loads(members["demo/versions/versions.json"])["characters"]["Alice"]["versions"]
        assert all("storage" not in record for record in packed)
        carried = json.loads(members["demo/arcreel-export.json"])["provider_asset_links"]
        assert [link["provider_asset_id"] for link in carried] == (
            ["asset-a", "asset-b"] if scope == "full" else ["asset-b"]
        )
        assert {
            (link["account_identity"], link["site"], link["region"], link["provider_project_name"]) for link in carried
        } == {(account_scope(account).account_identity, "volcengine", "cn-beijing", "default")}
        assert all("account_id" not in link for link in carried)
    assert [op for op, _key in bucket.calls].count("get") == 2

    bucket.objects = {location: data for location, data in bucket.objects.items() if location[0] != SOURCE_BUCKET}
    bucket.calls.clear()

    def _tamper_first_link(manifest):
        manifest["provider_asset_links"][0]["content_digest"] = "0" * 64

    tampered = _with_manifest(archives["full"], _tamper_first_link)

    with _serving(monkeypatch, tmp_path / "target", file_db_factory) as other:
        if target == "object_storage":
            await _use_storage(file_db_factory, "object_storage", _connection(TARGET_BUCKET, TARGET_SK))
        response = _import(other.api, tampered)
        assert response.status_code == 200, response.text
        assert response.json()["project_name"] == "demo"

        imported = _history(other.projects)
        assert [record["content_version_id"] for record in imported] == [
            record["content_version_id"] for record in source_history
        ]
        assert all(call[0] != "get" for call in bucket.calls)

        async with file_db_factory() as session:
            [restored_link] = list((await session.execute(select(ProviderAssetLink))).scalars())
        frozen = account_scope(account)
        assert (restored_link.project_name, restored_link.content_version_id, restored_link.content_digest) == (
            "demo",
            imported[1]["content_version_id"],
            imported[1]["content_digest"],
        )
        assert (restored_link.state, restored_link.selected, restored_link.provider_asset_id) == (
            "active",
            True,
            "asset-b",
        )
        assert (restored_link.account_identity, restored_link.site, restored_link.region) == (
            frozen.account_identity,
            frozen.site,
            frozen.region,
        )
        assert (restored_link.provider_project_name, restored_link.origin, restored_link.account_id) == (
            "default",
            "upload",
            0,
        )

        backend = await _bind_inference_credential(file_db_factory, ASSET_AK)
        choice = await _reference_choice(other, file_db_factory, backend)
        assert choice is not None
        assert choice.asset_uri == "asset://asset-b"
        await _bind_inference_credential(
            file_db_factory, "TEST-ASSET-LIBRARY-AK-ELSE", backend.inference_credential.credential_id
        )
        assert await _reference_choice(other, file_db_factory, backend) is None
        if target == "local":
            assert all("storage" not in record for record in imported)
            assert bucket.objects == {}
        else:
            async with file_db_factory() as session:
                connection = await ObjectStorageConnectionRepository(session).get()
                objects = list((await session.execute(select(FormalObject))).scalars())
                refs = list((await session.execute(select(FormalObjectRef))).scalars())
            assert connection is not None
            assert [record["storage"] for record in imported] == [
                {"kind": "object_storage", "connection_id": connection.id, "bucket": TARGET_BUCKET, "key": _key(image)}
                for image in (IMAGE_A, IMAGE_B)
            ]
            assert bucket.objects == {(TARGET_BUCKET, _key(IMAGE_A)): IMAGE_A, (TARGET_BUCKET, _key(IMAGE_B)): IMAGE_B}
            assert {row.state for row in objects} == {"stored"}
            assert sorted((ref.state, ref.holder_id, ref.content_version_id) for ref in refs) == sorted(
                ("active", "demo", record["content_version_id"]) for record in imported
            )
            assert _cleanup(other.api) == 3

        preview = other.api.get("/api/v1/files/demo/characters/Alice.png")
        assert preview.status_code == 200
        assert preview.content == IMAGE_B
        restored = other.api.post("/api/v1/projects/demo/versions/characters/Alice/restore/1")
        assert restored.status_code == 200, restored.text
        formal = other.projects.get_project_path("demo") / "characters" / "Alice.png"
        assert formal.read_bytes() == IMAGE_A


@contextmanager
def _get_during_connection_read(monkeypatch, bucket, sessions):
    """Hold SDK reads until another download is executing its connection query, and require its cancellation."""
    engine = sessions.kw["bind"].sync_engine
    query_started, release_query = Event(), Event()
    barrier_results: list[bool] = []
    invalidations = []
    reads = 0

    def pause_query():
        query_started.set()
        barrier_results.append(release_query.wait(10))
        return 1

    execute = aiosqlite.Cursor.execute

    async def execute_with_barrier(cursor, sql, parameters=None):
        try:
            return await execute(cursor, sql, parameters)
        except asyncio.CancelledError:
            if "archive_query_barrier()" in sql:
                # SQLAlchemy closes the cursor on the blocked SQLite worker before invalidating the connection.
                release_query.set()
            raise

    def register_barrier(dbapi_connection, _record, _proxy):
        dbapi_connection.create_function("archive_query_barrier", 0, pause_query)

    def delay_second_read(_conn, _cursor, statement, parameters, _context, _executemany):
        nonlocal reads
        if "FROM object_storage_connection" in statement:
            reads += 1
            if reads == 2:
                statement += " AND archive_query_barrier() = 1"
        return statement, parameters

    def record_invalidation(_connection, _record, error):
        invalidations.append(error)

    get_object = bucket.get_object

    def get_after_query_started(**kwargs):
        assert query_started.wait(10), "second connection query did not start"
        return get_object(**kwargs)

    event.listen(engine, "checkout", register_barrier)
    event.listen(engine, "before_cursor_execute", delay_second_read, retval=True)
    event.listen(engine, "invalidate", record_invalidation)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(aiosqlite.Cursor, "execute", execute_with_barrier)
            patch.setattr(bucket, "get_object", get_after_query_started)
            yield
        assert barrier_results == [True], "connection query was not cancelled before the barrier timed out"
        assert len(invalidations) == 1
        assert isinstance(invalidations[0], asyncio.CancelledError)
    finally:
        release_query.set()
        event.remove(engine, "checkout", register_barrier)
        event.remove(engine, "before_cursor_execute", delay_second_read)
        event.remove(engine, "invalidate", record_invalidation)


async def test_export_fails_without_partial_archive_when_remote_content_is_unreadable(
    monkeypatch, tmp_path, file_db_factory
):
    bucket = _memory_tos(monkeypatch)
    with _source_instance(monkeypatch, tmp_path, file_db_factory) as source:
        await _use_storage(file_db_factory, "object_storage", _connection(SOURCE_BUCKET, SOURCE_SK))
        _upload(source.api, IMAGE_B)
        assert _cleanup(source.api) == 2

        bucket.fail.add("get")
        with _get_during_connection_read(monkeypatch, bucket, file_db_factory):
            assert _export(source.api, "full").status_code == 502

        bucket.fail.clear()
        [location] = list(bucket.objects)
        bucket.objects[location] = IMAGE_A
        assert _export(source.api, "current").status_code == 502
        assert not (source.projects.get_project_path("demo") / "characters" / "Alice.png").exists()


async def test_failed_remote_import_installs_nothing_and_removes_new_objects(
    monkeypatch, tmp_path, source_sessions, file_db_factory
):
    bucket = _memory_tos(monkeypatch)
    with _source_instance(monkeypatch, tmp_path, source_sessions) as source:
        _upload(source.api, IMAGE_A)
        _upload(source.api, IMAGE_B)
        response = _export(source.api, "full")
        assert response.status_code == 200, response.text
        archive = response.content

    with _serving(monkeypatch, tmp_path / "target", file_db_factory) as other:
        await _use_storage(file_db_factory, "object_storage", _connection(TARGET_BUCKET, TARGET_SK))
        put = bucket.put_object
        uploads: list[str] = []

        def _second_put_fails(*, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
            uploads.append(Key)
            if len(uploads) == 2:
                memory.fail.add("put")
            return put(Bucket=Bucket, Key=Key, Body=Body, ContentType=ContentType)

        memory = bucket
        monkeypatch.setattr(bucket, "put_object", _second_put_fails)
        failed = other.api.post(
            "/api/v1/projects/import",
            files={"file": ("demo.zip", archive, "application/zip")},
            data={"confirm_report": "true"},
            headers={"Accept-Language": "zh"},
        )
        assert failed.status_code == 502, failed.text
        assert failed.json()["detail"] == "图片没能保存到对象存储，这次导入没有写入任何项目。检查对象存储连接后重试"
        assert not other.projects.projects_dir.joinpath("demo").exists()
        assert bucket.objects == {}
        async with file_db_factory() as session:
            assert list((await session.execute(select(FormalObjectRef))).scalars()) == []
            states = [row.state for row in (await session.execute(select(FormalObject))).scalars()]
        assert states
        assert set(states) == {"deleted"}


@pytest.mark.parametrize("target", ["local", "object_storage"])
async def test_current_archive_of_a_generated_image_follows_the_target_storage(
    monkeypatch, tmp_path, source_sessions, file_db_factory, target
):
    """仅当前版本的包裁掉了生成资产图的版本记录：导入到对象存储时补登内容版本并保存到目标桶；导入到本地时照旧不补登。"""
    bucket = _memory_tos(monkeypatch)
    with _source_instance(monkeypatch, tmp_path, source_sessions) as source:
        _upload(source.api, IMAGE_A)
        source_dir = source.projects.get_project_path("demo")
        (source_dir / "characters" / "Alice.png").write_bytes(IMAGE_B)
        VersionManager(source_dir).add_version(
            "characters", "Alice", "generated portrait", source_file=source_dir / "characters" / "Alice.png"
        )
        response = _export(source.api, "current")
        assert response.status_code == 200, response.text
        archive = response.content
    with zipfile.ZipFile(io.BytesIO(archive)) as package:
        assert "Alice" not in json.loads(package.read("demo/versions/versions.json")).get("characters", {})

    with _serving(monkeypatch, tmp_path / "target", file_db_factory) as other:
        if target == "object_storage":
            await _use_storage(file_db_factory, "object_storage", _connection(TARGET_BUCKET, TARGET_SK))
        imported = _import(other.api, archive)
        assert imported.status_code == 200, imported.text
        versions = read_version_history(other.projects.get_project_path("demo"))
        if target == "local":
            assert "Alice" not in versions.get("characters", {})
            assert bucket.objects == {}
            return

        [record] = versions["characters"]["Alice"]["versions"]
        assert record["content_digest"] == hashlib.sha256(IMAGE_B).hexdigest()
        assert (record["storage"]["bucket"], record["storage"]["key"]) == (TARGET_BUCKET, _key(IMAGE_B))
        assert list(bucket.objects) == [(TARGET_BUCKET, _key(IMAGE_B))]
        async with file_db_factory() as session:
            refs = list((await session.execute(select(FormalObjectRef))).scalars())
        assert [(ref.holder_id, ref.state, ref.content_version_id) for ref in refs] == [
            ("demo", "active", record["content_version_id"])
        ]
        assert _cleanup(other.api) == 2
        preview = other.api.get("/api/v1/files/demo/characters/Alice.png")
        assert preview.status_code == 200
        assert preview.content == IMAGE_B


def _encoded_image(fmt: str, color: tuple[int, int, int], size: tuple[int, int] = (32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def _seed_unversioned_episode_script(pm: ProjectManager, project_name: str = "demo") -> None:
    pm.save_script(
        project_name,
        {
            "episode": 1,
            "title": "Episode 1",
            "segments": [
                {
                    "segment_id": "E1S01",
                    "novel_text": "opening shot",
                    "duration_seconds": 5,
                    "image_prompt": "hero in rain",
                    "video_prompt": "slow dolly",
                    "characters_in_segment": ["Alice"],
                    "scenes": [],
                    "props": [],
                    "generated_assets": {},
                },
                {
                    "segment_id": "E1S02",
                    "novel_text": "second shot",
                    "duration_seconds": 5,
                    "image_prompt": "rain stops",
                    "video_prompt": "static",
                    "characters_in_segment": ["Alice"],
                    "scenes": [],
                    "props": [],
                    "generated_assets": {},
                },
            ],
        },
        "episode_1.json",
    )


def _key_with_ext(content: bytes, ext: str) -> str:
    digest = hashlib.sha256(content).hexdigest()
    normalized = ".jpg" if ext.lower() == ".jpeg" else ext.lower()
    return f"arcreel-materials/sha256/{digest[:2]}/{digest}{normalized}"


@pytest.mark.parametrize("target", ["local", "object_storage"])
@pytest.mark.parametrize("scope", ["current", "full"])
async def test_mixed_unversioned_archive_export_and_cross_instance_import(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source_sessions: async_sessionmaker[AsyncSession],
    file_db_factory: async_sessionmaker[AsyncSession],
    target: str,
    scope: str,
):
    """混合本地与远端的 4 类无版本图片（尾帧、角色原图、多格式商品原图、风格图）支持 full/current 导出、摘要校验、定位剥离与跨实例重新提交。"""
    bucket = _memory_tos(monkeypatch)

    end_frame_bytes = _encoded_image("PNG", (220, 30, 30))
    trashed_end_frame_bytes = _encoded_image("PNG", (180, 90, 20))
    char_ref_bytes = _encoded_image("PNG", (30, 180, 30))
    prod_local_png = _encoded_image("PNG", (30, 30, 220))
    prod_remote_jpg = _encoded_image("JPEG", (220, 220, 30))
    prod_remote_webp = _encoded_image("WEBP", (180, 30, 220))
    style_bytes = _encoded_image("PNG", (30, 200, 200))

    with _source_instance(monkeypatch, tmp_path, source_sessions) as source:
        _seed_unversioned_episode_script(source.projects)
        source.projects.add_product("demo", "Phone", "Flagship smartphone")

        r_local_prod = source.api.post(
            "/api/v1/projects/demo/upload/product_ref?name=Phone",
            files={"file": ("phone1.png", prod_local_png, "image/png")},
        )
        assert r_local_prod.status_code == 200, r_local_prod.text
        local_prod_rel = r_local_prod.json()["path"]

        await _use_storage(source_sessions, "object_storage", _connection(SOURCE_BUCKET, SOURCE_SK))

        r_ef1 = source.api.post(
            "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
            files={"file": ("ef1.png", end_frame_bytes, "image/png")},
        )
        assert r_ef1.status_code == 200, r_ef1.text
        ef1_rel = r_ef1.json()["end_frame_image"]

        r_ef2 = source.api.post(
            "/api/v1/projects/demo/shots/E1S02/end-frame/upload?script_file=episode_1.json",
            files={"file": ("ef2.png", trashed_end_frame_bytes, "image/png")},
        )
        assert r_ef2.status_code == 200, r_ef2.text
        del_ef2 = source.api.delete("/api/v1/projects/demo/shots/E1S02/end-frame?script_file=episode_1.json")
        assert del_ef2.status_code == 200, del_ef2.text

        r_char_ref = source.api.post(
            "/api/v1/projects/demo/upload/character_ref?name=Alice",
            files={"file": ("alice_ref.png", char_ref_bytes, "image/png")},
        )
        assert r_char_ref.status_code == 200, r_char_ref.text
        char_ref_rel = r_char_ref.json()["path"]

        r_prod_jpg = source.api.post(
            "/api/v1/projects/demo/upload/product_ref?name=Phone",
            files={"file": ("phone2.jpeg", prod_remote_jpg, "image/jpeg")},
        )
        assert r_prod_jpg.status_code == 200, r_prod_jpg.text
        remote_prod_jpg_rel = r_prod_jpg.json()["path"]

        r_prod_webp = source.api.post(
            "/api/v1/projects/demo/upload/product_ref?name=Phone",
            files={"file": ("phone3.webp", prod_remote_webp, "image/webp")},
        )
        assert r_prod_webp.status_code == 200, r_prod_webp.text
        remote_prod_webp_rel = r_prod_webp.json()["path"]

        r_style = source.api.post(
            "/api/v1/projects/demo/style-image",
            files={"file": ("style.png", style_bytes, "image/png")},
        )
        assert r_style.status_code == 200, r_style.text
        style_rel = r_style.json()["style_image"]

        expected_files = {
            ef1_rel: end_frame_bytes,
            char_ref_rel: char_ref_bytes,
            local_prod_rel: prod_local_png,
            remote_prod_jpg_rel: prod_remote_jpg,
            remote_prod_webp_rel: prod_remote_webp,
            style_rel: style_bytes,
        }

        assert _cleanup(source.api) == 5
        source_dir = source.projects.get_project_path("demo")
        assert (source_dir / local_prod_rel).is_file()
        for remote_rel in (ef1_rel, char_ref_rel, remote_prod_jpg_rel, remote_prod_webp_rel, style_rel):
            assert not (source_dir / remote_rel).exists()

        exported = _export(source.api, scope)
        assert exported.status_code == 200, exported.text
        archive = exported.content

        corrupted_path = source_dir / ef1_rel
        corrupted_path.write_bytes(b"corrupted-end-frame-bytes")
        assert _export(source.api, scope).status_code == 502

    with zipfile.ZipFile(io.BytesIO(archive)) as package:
        members = {name: package.read(name) for name in package.namelist() if not name.endswith("/")}
    for rel, raw_bytes in expected_files.items():
        member_bytes = members[f"demo/{rel}"]
        assert hashlib.sha256(member_bytes).hexdigest() == hashlib.sha256(raw_bytes).hexdigest()
    assert not any("history.sqlite3" in name or "/.trash/" in name for name in members)
    assert not any(secret.encode() in data for data in members.values() for secret in (SOURCE_BUCKET, SOURCE_SK))

    injected_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive), "r") as src_zip, zipfile.ZipFile(injected_buf, "w") as dst_zip:
        for info in src_zip.infolist():
            dst_zip.writestr(info, src_zip.read(info))
        dst_zip.writestr("demo/versions/history.sqlite3", b"fake-foreign-sqlite")
        dst_zip.writestr(
            "demo/.trash/fake-rec/record.json",
            json.dumps({"media_locators": [{"storage": {"kind": "object_storage", "bucket": SOURCE_BUCKET}}]}).encode(),
        )
    injected_archive = injected_buf.getvalue()

    bucket.objects = {loc: data for loc, data in bucket.objects.items() if loc[0] != SOURCE_BUCKET}
    bucket.calls.clear()

    with _serving(monkeypatch, tmp_path / "target", file_db_factory) as other:
        if target == "object_storage":
            await _use_storage(file_db_factory, "object_storage", _connection(TARGET_BUCKET, TARGET_SK))
        imported = _import(other.api, injected_archive)
        assert imported.status_code == 200, imported.text
        assert all(op != "get" for op, _key in bucket.calls)

        target_dir = other.projects.get_project_path("demo")
        if target == "local":
            assert bucket.objects == {}
            assert list_unversioned_media_locators(target_dir, remote_only=True) == []
        else:
            async with file_db_factory() as session:
                conn = await ObjectStorageConnectionRepository(session).get()
                refs = list((await session.execute(select(FormalObjectRef))).scalars())
            assert conn is not None
            locators = {loc.path: loc for loc in list_unversioned_media_locators(target_dir, remote_only=True)}
            assert set(locators) == set(expected_files)
            for rel, raw_bytes in expected_files.items():
                loc = locators[rel]
                expected_key = _key_with_ext(raw_bytes, Path(rel).suffix)
                assert loc.stored is not None
                assert (loc.stored.connection_id, loc.stored.bucket, loc.stored.key) == (
                    conn.id,
                    TARGET_BUCKET,
                    expected_key,
                )
                assert bucket.objects[(TARGET_BUCKET, expected_key)] == raw_bytes
            assert {ref.state for ref in refs} == {"active"}
            assert len(refs) == len(expected_files)
            assert _cleanup(other.api) == len(expected_files)

        for rel, raw_bytes in expected_files.items():
            preview = other.api.get(f"/api/v1/files/demo/{rel}")
            assert preview.status_code == 200, f"failed preview {rel}: {preview.text}"
            assert preview.content == raw_bytes


@pytest.mark.parametrize(
    ("bad_ref", "extra_file"),
    [
        ("../escape.png", None),
        ("characters/Alice.png", ("characters/Alice.png", IMAGE_A)),
        ("products/refs/Phone_1.txt", ("products/refs/Phone_1.txt", b"not-an-image")),
        ("", None),
        ("products/refs/missing.png", None),
    ],
    ids=["traversal", "outside_products_refs", "unsupported_ext", "empty_entry", "missing_file"],
)
async def test_import_validates_product_reference_images_list_item_by_item(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source_sessions: async_sessionmaker[AsyncSession],
    file_db_factory: async_sessionmaker[AsyncSession],
    bad_ref: str,
    extra_file: tuple[str, bytes] | None,
):
    """归档导入逐项校验商品原图列表：拒绝越界路径、目录外路径、不支持的扩展名、空路径与缺失文件。"""
    _memory_tos(monkeypatch)
    with _source_instance(monkeypatch, tmp_path, source_sessions) as source:
        source.projects.add_product("demo", "Phone", "Smartphone")
        exported = _export(source.api, "full")
        assert exported.status_code == 200, exported.text
        base_archive = exported.content

    tampered = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_archive), "r") as src_zip, zipfile.ZipFile(tampered, "w") as dst_zip:
        for info in src_zip.infolist():
            data = src_zip.read(info)
            if info.filename == "demo/project.json":
                payload = json.loads(data)
                payload["products"]["Phone"]["reference_images"] = [bad_ref]
                data = json.dumps(payload, ensure_ascii=False).encode()
            dst_zip.writestr(info, data)
        if extra_file is not None:
            dst_zip.writestr(f"demo/{extra_file[0]}", extra_file[1])

    with _serving(monkeypatch, tmp_path / "target", file_db_factory) as other:
        await _use_storage(file_db_factory, "object_storage", _connection(TARGET_BUCKET, TARGET_SK))
        resp = _import(other.api, tampered.getvalue())
        assert resp.status_code == 400, resp.text
        assert not other.projects.projects_dir.joinpath("demo").exists()


async def test_overwrite_import_failure_preserves_existing_project_unversioned_media_and_trash_refs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source_sessions: async_sessionmaker[AsyncSession],
    file_db_factory: async_sessionmaker[AsyncSession],
):
    """覆盖导入远端保存失败时旧项目的无版本图片与回收站引用保持完好；成功覆盖后旧项目转墓碑并保留引用。"""
    bucket = _memory_tos(monkeypatch)

    new_ef = _encoded_image("PNG", (10, 10, 240))
    new_char_ref = _encoded_image("PNG", (240, 10, 240))
    old_ef = _encoded_image("PNG", (10, 240, 10))
    old_trashed_ef = _encoded_image("PNG", (240, 120, 10))

    with _source_instance(monkeypatch, tmp_path, source_sessions) as source:
        _seed_unversioned_episode_script(source.projects)
        r_ef = source.api.post(
            "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
            files={"file": ("new_ef.png", new_ef, "image/png")},
        )
        assert r_ef.status_code == 200, r_ef.text
        r_cr = source.api.post(
            "/api/v1/projects/demo/upload/character_ref?name=Alice",
            files={"file": ("new_cr.png", new_char_ref, "image/png")},
        )
        assert r_cr.status_code == 200, r_cr.text
        exported = _export(source.api, "full")
        assert exported.status_code == 200, exported.text
        incoming_archive = exported.content

    with _serving(monkeypatch, tmp_path / "target", file_db_factory) as target:
        await _use_storage(file_db_factory, "object_storage", _connection(TARGET_BUCKET, TARGET_SK))
        target.projects.create_project("demo")
        target.projects.create_project_metadata("demo", "demo", "Anime", "narration")
        target.projects.add_character("demo", "Alice", "Existing Alice")
        _seed_unversioned_episode_script(target.projects)

        assert target.api.post(
            "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
            files={"file": ("old_ef.png", old_ef, "image/png")},
        ).is_success
        assert target.api.post(
            "/api/v1/projects/demo/shots/E1S02/end-frame/upload?script_file=episode_1.json",
            files={"file": ("old_trashed.png", old_trashed_ef, "image/png")},
        ).is_success
        assert target.api.delete("/api/v1/projects/demo/shots/E1S02/end-frame?script_file=episode_1.json").is_success
        assert _cleanup(target.api) == 1

        old_ef_key = _key_with_ext(old_ef, ".png")
        old_trashed_key = _key_with_ext(old_trashed_ef, ".png")
        assert (TARGET_BUCKET, old_ef_key) in bucket.objects
        assert (TARGET_BUCKET, old_trashed_key) in bucket.objects

        orig_put = bucket.put_object
        put_count = 0

        def _fail_second_put(*, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
            nonlocal put_count
            put_count += 1
            if put_count == 2:
                bucket.fail.add("put")
            return orig_put(Bucket=Bucket, Key=Key, Body=Body, ContentType=ContentType)

        with monkeypatch.context() as patch:
            patch.setattr(bucket, "put_object", _fail_second_put)
            failed = target.api.post(
                "/api/v1/projects/import",
                files={"file": ("demo.zip", incoming_archive, "application/zip")},
                data={"conflict_policy": "overwrite", "confirm_report": "true"},
            )
            assert failed.status_code == 502, failed.text
        bucket.fail.clear()

        assert (TARGET_BUCKET, old_ef_key) in bucket.objects
        assert (TARGET_BUCKET, old_trashed_key) in bucket.objects
        assert (TARGET_BUCKET, _key_with_ext(new_ef, ".png")) not in bucket.objects
        assert (TARGET_BUCKET, _key_with_ext(new_char_ref, ".png")) not in bucket.objects

        target_dir = target.projects.get_project_path("demo")
        assert get_unversioned_media_locator(target_dir, "end_frames/scene_E1S01.png") is not None
        preview_old = target.api.get("/api/v1/files/demo/end_frames/scene_E1S01.png")
        assert preview_old.status_code == 200
        assert preview_old.content == old_ef

        succeeded = target.api.post(
            "/api/v1/projects/import",
            files={"file": ("demo.zip", incoming_archive, "application/zip")},
            data={"conflict_policy": "overwrite", "confirm_report": "true"},
        )
        assert succeeded.status_code == 200, succeeded.text
        assert succeeded.json()["conflict_resolution"] == "overwritten"
        assert (TARGET_BUCKET, old_ef_key) in bucket.objects
        assert (TARGET_BUCKET, old_trashed_key) in bucket.objects
        assert (TARGET_BUCKET, _key_with_ext(new_ef, ".png")) in bucket.objects
        assert (TARGET_BUCKET, _key_with_ext(new_char_ref, ".png")) in bucket.objects

        async with file_db_factory() as session:
            refs = list((await session.execute(select(FormalObjectRef))).scalars())
        tombstone_refs = [ref for ref in refs if ref.holder_id != "demo"]
        active_demo_refs = [ref for ref in refs if ref.holder_id == "demo" and ref.state == "active"]
        assert len(tombstone_refs) == 2
        assert len(active_demo_refs) == 2


@pytest.mark.parametrize(("scope", "target"), [("current_only", "local"), ("full", "object_storage")])
async def test_owned_material_archive_is_portable(
    monkeypatch, tmp_path, source_sessions, file_db_factory, scope, target
):
    from lib.material.materials import create_project_material_from_bytes, get_project_material

    _memory_tos(monkeypatch)
    with _source_instance(monkeypatch, tmp_path, source_sessions) as source:
        await _use_storage(source_sessions, "object_storage", _connection(SOURCE_BUCKET, SOURCE_SK))
        root = source.projects.get_project_path("demo")
        item = await create_project_material_from_bytes(root, IMAGE_A, "palette.png")
        (root / item.relative_path).unlink()
        response = _export(source.api, scope)
        assert response.status_code == 200, response.text
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            assert z.read("demo/" + item.relative_path) == IMAGE_A
            assert SOURCE_BUCKET.encode() not in z.read("demo/materials/index.json")
    with _serving(monkeypatch, tmp_path / "target", file_db_factory) as other:
        if target == "object_storage":
            await _use_storage(file_db_factory, target, _connection(TARGET_BUCKET, TARGET_SK))
        imported = _import(other.api, response.content)
        assert imported.status_code == 200, imported.text
        root = other.projects.get_project_path("demo")
        restored = get_project_material(root, item.id)
        assert restored.content_version_id == item.content_version_id
        assert (restored.storage or {}).get("bucket") == (TARGET_BUCKET if target == "object_storage" else None)
        if restored.storage:
            (root / restored.relative_path).unlink()
        assert other.api.get("/api/v1/files/demo/" + item.relative_path).content == IMAGE_A
