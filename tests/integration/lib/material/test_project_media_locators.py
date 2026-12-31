"""项目 SQLite 独立媒体存储定位表及其全链路集成测试（Spec #4206 / Issue #4209）。

覆盖：
- ``media_locator`` 读写、同路径替换分配独立内容身份、扩展名规范化（``.jpg`` / ``.jpeg`` 共享同一对象 key，
  ``.png`` / ``.webp`` 按规范化扩展名保留）；
- 版本历史表与 ``media_locator`` 表双权威互不重叠，以及素材存储层统一查询/枚举视图；
- 既有不含 ``media_locator`` / ``undo_media_locator`` 的存量项目 SQLite 数据库平滑幂等升级；
- ``project_write_journal`` 异常回滚、崩溃残留启动恢复与 ``formal_write_transaction`` 进程内回滚；
- 正式提交结算、零引用回收保护、启动补结算（``recover_formal_commits``）与定期重算（``retain_formal_objects``）；
- 本地工作缓存清理后状态/摘要/文件视图零远端 GET，以及实际消费按需回源与 SHA-256 核验；
- 整项目退役墓碑化、恢复与彻底删除释放引用；
- 与 Stage 1 连接收敛回本地 / 旧桶失联强制断开 SHA-256 跨持有方抢救的集成；
- 与 Stage 2 外部图片 URL 直签（``GET=0, PUT=0``）的集成。
"""

import asyncio
import hashlib
import io
import json
import os
import sqlite3
import threading
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any

import portalocker
import pytest
from botocore.exceptions import EndpointConnectionError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.artifacts.version_manager import VersionManager
from lib.db.models.object_storage import FormalObject, FormalObjectRef
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.infra.async_thread import run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.infra.project_write_journal import HISTORY_UNDO_RELATIVE_PATH, project_operation
from lib.material import work_files
from lib.material.convergence import (
    RelocationTargetConfig,
    force_disconnect_connection,
    inspect_relocation_plan,
    run_relocation,
)
from lib.material.external_image_supply import (
    issue_external_image_url,
    resolve_frozen_image_source_for_path,
)
from lib.material.formal_objects import (
    REF_ACTIVE,
    REF_PENDING,
    ProjectRetiringError,
    collect_unreferenced_objects,
    formal_commit,
    formal_object_key,
    reconcile_and_collect,
    recover_formal_commits,
    retain_formal_objects,
    set_new_content_target,
)
from lib.material.project_media import (
    commit_unversioned_media_bytes,
    get_project_media,
    get_unversioned_media_locator,
    list_project_media,
    list_unversioned_media_locators,
    project_media_path_occupied,
    relocate_unversioned_media,
    remove_unversioned_media,
    save_unversioned_media,
)
from lib.material.work_files import (
    MaterialFetchFailedError,
    cleanup_work_cache,
    ensure_work_file,
    find_remote_work_file,
    hold_work_file,
    local_work_files,
    material_file_digest,
    material_file_present,
    remote_work_file_digests,
)
from lib.project import deleted_projects
from lib.project.file_view import list_file_view
from lib.project.project_manager import ProjectManager
from server.routers.projects.projects import purge_deleted_project
from server.services.project.project_retirement import restore_retired_project, retiring_project
from tests.fakes import (
    bind_session_factory,
    s3_client_error,
    use_object_storage_sdk,
    use_project_manager,
)
from tests.integration.server.derivative_sheet_support import solid_png_bytes

BUCKET = "media-locator-bucket"
NEW_BUCKET = "media-locator-new-bucket"

_LEGACY_SQLITE_SCHEMA = """
CREATE TABLE history_bucket(kind TEXT PRIMARY KEY);
CREATE TABLE history_state(revision BLOB NOT NULL);
INSERT INTO history_state VALUES (randomblob(16));
CREATE TABLE staged_file(path TEXT PRIMARY KEY);
CREATE TABLE undo_file(path TEXT PRIMARY KEY, backup TEXT);
CREATE TABLE undo_resource(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, normalized TEXT, attributes TEXT);
CREATE TABLE undo_version(resource INTEGER,number INTEGER,position INTEGER,payload TEXT,PRIMARY KEY(resource,number));
CREATE TABLE resource (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, name TEXT NOT NULL, normalized TEXT NOT NULL,
    attributes TEXT NOT NULL, current_version GENERATED ALWAYS AS (json_extract(attributes,'$.current_version')), UNIQUE(kind, name)
);
CREATE INDEX equivalent_name ON resource(kind,normalized);
CREATE TABLE version_record (
    resource INTEGER NOT NULL REFERENCES resource ON DELETE CASCADE,
    number INTEGER NOT NULL, position INTEGER NOT NULL, payload TEXT NOT NULL,
    file TEXT GENERATED ALWAYS AS (json_extract(payload, '$.file')) VIRTUAL,
    content_id TEXT GENERATED ALWAYS AS (json_extract(payload, '$.content_version_id')) VIRTUAL,
    PRIMARY KEY(resource, number)
);
CREATE INDEX by_file ON version_record(file);
CREATE INDEX by_content ON version_record(content_id);
CREATE INDEX remote_records ON version_record(resource,position) WHERE json_type(payload,'$.storage')='object';
CREATE INDEX by_position ON version_record(resource, position);
"""


class MemoryS3:
    """多桶内存 S3 客户端替身，记录全部网络操作并支持故障与字节篡改注入。"""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.content_types: dict[tuple[str, str], str | None] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.unreachable_buckets: set[str] = set()

    def _record(self, op: str, bucket: str, key: str) -> None:
        self.calls.append((op, bucket, key))
        if bucket in self.unreachable_buckets:
            raise EndpointConnectionError(endpoint_url=f"https://{bucket}.unreachable.invalid")

    def head_bucket(self, *, Bucket: str) -> dict[str, Any]:
        self._record("head_bucket", Bucket, "")
        return {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None) -> dict[str, Any]:
        self._record("put", Bucket, Key)
        self.objects[(Bucket, Key)] = Body
        self.content_types[(Bucket, Key)] = ContentType
        return {"ETag": '"etag"'}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._record("head", Bucket, Key)
        if (Bucket, Key) not in self.objects:
            raise s3_client_error(404, "NoSuchKey")
        return {
            "ContentLength": len(self.objects[(Bucket, Key)]),
            "ETag": '"etag"',
            "ContentType": self.content_types.get((Bucket, Key)),
        }

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._record("get", Bucket, Key)
        if (Bucket, Key) not in self.objects:
            raise s3_client_error(404, "NoSuchKey")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._record("delete", Bucket, Key)
        self.objects.pop((Bucket, Key), None)
        return {}

    def generate_presigned_url(self, client_method: str, *, Params: dict[str, Any], ExpiresIn: int) -> str:
        self._record(f"presign:{client_method}", Params["Bucket"], Params["Key"])
        return f"https://{Params['Bucket']}.example/{Params['Key']}?expires={ExpiresIn}"


@pytest.fixture
def s3(monkeypatch: pytest.MonkeyPatch) -> MemoryS3:
    memory = MemoryS3()
    use_object_storage_sdk(monkeypatch, lambda _config: memory)
    return memory


@pytest.fixture
def media_locator_sessions(db_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> async_sessionmaker[AsyncSession]:
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    bind_session_factory(monkeypatch, factory)
    return factory


@pytest.fixture
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> DataRootLayout:
    root = tmp_path / "data"
    root.mkdir(parents=True, exist_ok=True)
    data_layout = DataRootLayout(root)
    manager = ProjectManager(data_layout.root)
    manager.create_project("demo")
    manager.create_project_metadata("demo", "demo", "Anime", "narration")
    manager.add_character("demo", "Alice", "银发少女")
    use_project_manager(monkeypatch, manager)
    return data_layout


async def _enable_object_storage(sessions: async_sessionmaker[AsyncSession], *, bucket: str = BUCKET) -> int:
    async with sessions() as session:
        conn = await ObjectStorageConnectionRepository(session).save(
            region="cn-beijing",
            endpoint="https://tos-s3-cn-beijing.volces.com",
            bucket=bucket,
            access_key_id="TEST-AK-0001",
            secret_access_key="TEST-SK-0001",
        )
        await set_new_content_target(session, "object_storage")
        await session.commit()
        return conn.id


async def _all_formal_refs(sessions: async_sessionmaker[AsyncSession]) -> list[tuple[str, str | None, str, str]]:
    async with sessions() as session:
        rows = (
            await session.execute(
                select(
                    FormalObjectRef.holder_id,
                    FormalObjectRef.content_version_id,
                    FormalObjectRef.state,
                    FormalObject.object_key,
                ).join(FormalObject, FormalObject.id == FormalObjectRef.object_id)
            )
        ).all()
        return [(holder, cid, state, key) for holder, cid, state, key in rows]


def _make_old(path: Path, seconds: int = 48 * 3600) -> None:
    past = path.stat().st_mtime - seconds
    os.utime(path, (past, past))


@pytest.mark.asyncio
async def test_media_locator_crud_replacement_identity_and_extension_normalization(
    media_locator_sessions: async_sessionmaker[AsyncSession],
    layout: DataRootLayout,
    s3: MemoryS3,
) -> None:
    sessions = media_locator_sessions
    conn_id = await _enable_object_storage(sessions)
    project_dir = layout.projects_dir / "demo"

    jpg_bytes = b"\xff\xd8\xff\xe0fake-jpeg-payload-1"
    jpg_digest = hashlib.sha256(jpg_bytes).hexdigest()
    webp_bytes = b"RIFF\x00\x00\x00\x00WEBPVP8 fake-webp"
    webp_digest = hashlib.sha256(webp_bytes).hexdigest()
    png_bytes = solid_png_bytes((12, 80, 200), size=(16, 16))
    png_digest = hashlib.sha256(png_bytes).hexdigest()

    loc_jpg = await save_unversioned_media(
        "demo", project_dir, "products/refs/Cola_1.jpg", jpg_bytes, session_factory=sessions
    )
    loc_jpeg = await save_unversioned_media(
        "demo", project_dir, "products/refs/Cola_2.jpeg", jpg_bytes, session_factory=sessions
    )
    loc_webp = await save_unversioned_media(
        "demo", project_dir, "products/refs/Cola_3.WEBP", webp_bytes, session_factory=sessions
    )
    loc_png = await save_unversioned_media(
        "demo", project_dir, "end_frames/scene_E01S01.png", png_bytes, session_factory=sessions
    )

    assert loc_jpg.extension == ".jpg"
    assert loc_jpeg.extension == ".jpg"
    assert loc_webp.extension == ".webp"
    assert loc_png.extension == ".png"

    assert loc_jpg.stored is not None
    assert loc_jpeg.stored is not None
    assert loc_jpg.stored == loc_jpeg.stored
    assert loc_jpg.stored.connection_id == conn_id
    assert loc_jpg.stored.key == formal_object_key(jpg_digest, ".jpg")
    assert loc_jpg.content_id != loc_jpeg.content_id

    assert loc_webp.stored is not None
    assert loc_webp.stored.key == formal_object_key(webp_digest, ".webp")
    assert loc_png.stored is not None
    assert loc_png.stored.key == formal_object_key(png_digest, ".png")
    assert s3.content_types[(BUCKET, loc_jpg.stored.key)] == "image/jpeg"
    assert s3.content_types[(BUCKET, loc_webp.stored.key)] == "image/webp"
    assert s3.content_types[(BUCKET, loc_png.stored.key)] == "image/png"
    put_jpg_count = sum(1 for op, b, k in s3.calls if op == "put" and b == BUCKET and k == loc_jpg.stored.key)
    assert put_jpg_count == 1

    replaced_same_bytes = await save_unversioned_media(
        "demo", project_dir, "end_frames/scene_E01S01.png", png_bytes, session_factory=sessions
    )
    assert replaced_same_bytes.content_id != loc_png.content_id
    assert replaced_same_bytes.digest == png_digest
    assert replaced_same_bytes.stored == loc_png.stored

    other_png = solid_png_bytes((220, 40, 20), size=(16, 16))
    replaced_diff_bytes = await save_unversioned_media(
        "demo", project_dir, "end_frames/scene_E01S01.png", other_png, session_factory=sessions
    )
    assert replaced_diff_bytes.content_id != replaced_same_bytes.content_id
    assert replaced_diff_bytes.digest == hashlib.sha256(other_png).hexdigest()
    assert get_unversioned_media_locator(project_dir, "end_frames/scene_E01S01.png") == replaced_diff_bytes

    product_locs = list_unversioned_media_locators(project_dir, prefix="products/refs/")
    assert [loc.path for loc in product_locs] == [
        "products/refs/Cola_1.jpg",
        "products/refs/Cola_2.jpeg",
        "products/refs/Cola_3.WEBP",
    ]


@pytest.mark.asyncio
async def test_dual_authority_non_overlap_and_unified_query_enumeration(
    media_locator_sessions: async_sessionmaker[AsyncSession],
    layout: DataRootLayout,
    s3: MemoryS3,
) -> None:
    sessions = media_locator_sessions
    await _enable_object_storage(sessions)
    project_dir = layout.projects_dir / "demo"
    sheet_bytes = solid_png_bytes((30, 120, 60), size=(16, 16))
    ref_bytes = solid_png_bytes((180, 90, 30), size=(16, 16))

    staged_sheet = project_dir / "characters" / "Alice.png"
    staged_sheet.parent.mkdir(parents=True, exist_ok=True)
    staged_sheet.write_bytes(sheet_bytes)
    async with formal_commit("demo", session_factory=sessions):
        await run_sync_transaction(
            VersionManager(project_dir).add_version, "characters", "Alice", "alice sheet", staged_sheet
        )
    ProjectManager(layout.root).update_project_character_sheet("demo", "Alice", "characters/Alice.png")

    ref_loc = await save_unversioned_media(
        "demo", project_dir, "characters/refs/Alice.png", ref_bytes, session_factory=sessions
    )

    with pytest.raises(ValueError, match="versioned resource path"):
        await save_unversioned_media("demo", project_dir, "characters/Alice.png", ref_bytes, session_factory=sessions)

    version_rec = VersionManager(project_dir).get_current_record("characters", "Alice")
    assert version_rec is not None
    with pytest.raises(ValueError, match="reserved path"):
        await save_unversioned_media("demo", project_dir, version_rec["file"], ref_bytes, session_factory=sessions)

    end_frame_loc = await save_unversioned_media(
        "demo", project_dir, "end_frames/scene_E01S01.png", ref_bytes, session_factory=sessions
    )
    with pytest.raises(ValueError, match="media_locator"):
        SQLiteHistory(project_dir).append_selected(
            ("end_frames", "E01S01"),
            {"version": 1, "file": "versions/end_frames/E01S01_v1_20261129.png"},
        )

    assert SQLiteHistory(project_dir).current_record(("end_frames", "E01S01")) is None
    assert SQLiteHistory(project_dir).get_media_locator(end_frame_loc.path) == end_frame_loc

    sheet_entry = get_project_media(project_dir, "characters/Alice.png")
    assert sheet_entry is not None
    assert sheet_entry.source == "version_history"
    assert sheet_entry.resource_type == "characters"
    assert sheet_entry.resource_id == "Alice"
    assert sheet_entry.stored is not None

    ref_entry = get_project_media(project_dir, "characters/refs/Alice.png")
    assert ref_entry is not None
    assert ref_entry.source == "media_locator"
    assert ref_entry.content_id == ref_loc.content_id
    assert ref_entry.stored == ref_loc.stored

    all_formal = list_project_media(project_dir, remote_only=True, include_snapshots=False)
    paths = [entry.path for entry in all_formal]
    assert len(paths) == len(set(paths))
    assert set(paths) == {"characters/Alice.png", "characters/refs/Alice.png", end_frame_loc.path}
    assert all(
        entry.source == ("version_history" if entry.path == "characters/Alice.png" else "media_locator")
        for entry in all_formal
    )


@pytest.mark.parametrize("sqlite", [True, False])
def test_media_queries_read_project_with_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sqlite: bool) -> None:
    rel = "products/Mug.jpg"
    history = {"products": {"Mug": {"current_version": 1, "versions": [{"version": 1, "file": "versions/Mug.png"}]}}}
    project_file = tmp_path / "project.json"
    project_file.write_text(json.dumps({"products": {"Mug": {"product_sheet": rel}}}), encoding="utf-8")
    manager = VersionManager(tmp_path)
    if sqlite:
        manager.enable_sqlite_history(history)
    else:
        manager.versions_dir.mkdir()
        manager.versions_file.write_text(json.dumps(history), encoding="utf-8")
    previous_files = set(tmp_path.rglob("*"))
    read_text = Path.read_text
    observed_read = False

    def read_while_writer_excluded(path, *args, **kwargs):
        nonlocal observed_read
        if path == project_file and sqlite:
            observed_read = True
            with (
                pytest.raises(portalocker.exceptions.AlreadyLocked),
                portalocker.Lock(tmp_path / ".project.json.lock", mode="a", timeout=0),
            ):
                pytest.fail("project.json read outside the project lock")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_while_writer_excluded)
    (entry,) = list_project_media(tmp_path, include_snapshots=False)
    assert entry.path == rel
    if sqlite:
        assert observed_read
    observed_read = False
    assert get_project_media(tmp_path, rel) == entry
    if sqlite:
        assert observed_read
    assert list_project_media(tmp_path, remote_only=True) == []
    assert list_project_media(tmp_path, source="media_locator") == []
    if not sqlite:
        assert set(tmp_path.rglob("*")) == previous_files


def test_legacy_sqlite_database_upgrades_smoothly_and_idempotently(tmp_path: Path) -> None:
    project_dir = tmp_path / "legacy-project"
    (project_dir / "versions").mkdir(parents=True)
    db_path = project_dir / "versions" / "history.sqlite3"
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(_LEGACY_SQLITE_SCHEMA)
        db.execute(
            "INSERT INTO resource(kind,name,normalized,attributes) VALUES (?,?,?,?)",
            ("characters", "Alice", "alice", '{"current_version": 1}'),
        )
        rid = db.execute("SELECT id FROM resource WHERE kind='characters' AND name='Alice'").fetchone()[0]
        db.execute(
            "INSERT INTO version_record(resource,number,position,payload) VALUES (?,?,?,?)",
            (rid, 1, 0, '{"version": 1, "file": "versions/characters/Alice_v1_20260101.png"}'),
        )

    store = SQLiteHistory(project_dir)
    assert store.get_media_locator("style_reference.png") is None
    assert store.list_media_locators() == []
    assert remote_work_file_digests(project_dir) == {}

    assert store.upgrade_schema() is True
    assert store.upgrade_schema() is False

    digest = hashlib.sha256(b"style-img").hexdigest()
    written = store.put_media_locator("style_reference.jpeg", digest=digest, extension=".jpeg")
    assert written.extension == ".jpg"
    assert store.get_media_locator("style_reference.jpeg") == written
    existing_version = store.current_record(("characters", "Alice"))
    assert existing_version is not None
    assert existing_version["version"] == 1


def test_journal_and_formal_write_transaction_rollback_media_locators(layout: DataRootLayout) -> None:
    project_dir = layout.projects_dir / "demo"
    first_bytes = solid_png_bytes((10, 20, 30), size=(16, 16))
    second_bytes = solid_png_bytes((200, 100, 50), size=(16, 16))

    initial = commit_unversioned_media_bytes(project_dir, "style_reference.png", first_bytes)
    assert (project_dir / "style_reference.png").read_bytes() == first_bytes

    def write_and_verify(path: str) -> None:
        commit_unversioned_media_bytes(project_dir, path, second_bytes)
        locator = get_unversioned_media_locator(project_dir, path)
        assert locator is not None
        assert locator.digest == hashlib.sha256(second_bytes).hexdigest()
        assert (project_dir / path).read_bytes() == second_bytes

    def _abort_outer() -> None:
        with project_metadata_lock(project_dir):
            write_and_verify("style_reference.png")
            write_and_verify("products/refs/New_1.png")
            raise RuntimeError("abort outer operation")

    with pytest.raises(RuntimeError, match="abort outer operation"):
        _abort_outer()

    assert get_unversioned_media_locator(project_dir, "style_reference.png") == initial
    assert (project_dir / "style_reference.png").read_bytes() == first_bytes
    assert get_unversioned_media_locator(project_dir, "products/refs/New_1.png") is None
    assert not (project_dir / "products/refs/New_1.png").exists()

    def _abort_nested() -> None:
        with formal_write_transaction(project_dir / "style_reference.png"):
            write_and_verify("style_reference.png")
            raise RuntimeError("abort nested transaction")

    with project_metadata_lock(project_dir):
        with pytest.raises(RuntimeError, match="abort nested transaction"):
            _abort_nested()
        assert get_unversioned_media_locator(project_dir, "style_reference.png") == initial
        assert (project_dir / "style_reference.png").read_bytes() == first_bytes

    store = SQLiteHistory(project_dir)
    stage_dir = project_dir / HISTORY_UNDO_RELATIVE_PATH
    stage_dir.mkdir(exist_ok=True)
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute(
            "INSERT INTO media_locator(path,content_id,digest,extension,storage,updated_at) VALUES (?,?,?,?,?,?)",
            (
                "end_frames/scene_E99S01.png",
                "crash-cid",
                hashlib.sha256(b"x").hexdigest(),
                ".png",
                None,
                "2026-11-29T00:00:00+00:00",
            ),
        )
        db.execute(
            "INSERT INTO undo_media_locator(path,content_id,digest,extension,storage,updated_at) VALUES (?,NULL,NULL,NULL,NULL,NULL)",
            ("end_frames/scene_E99S01.png",),
        )
    with project_operation(project_dir):
        pass
    assert get_unversioned_media_locator(project_dir, "end_frames/scene_E99S01.png") is None
    assert not stage_dir.exists()


@pytest.mark.asyncio
async def test_formal_commit_settlement_startup_recovery_and_zero_ref_collection(
    media_locator_sessions: async_sessionmaker[AsyncSession],
    layout: DataRootLayout,
    s3: MemoryS3,
) -> None:
    sessions = media_locator_sessions
    await _enable_object_storage(sessions)
    project_dir = layout.projects_dir / "demo"

    shared_bytes = solid_png_bytes((50, 150, 220), size=(16, 16))
    shared_digest = hashlib.sha256(shared_bytes).hexdigest()
    shared_key = formal_object_key(shared_digest, ".png")

    loc_a = await save_unversioned_media(
        "demo", project_dir, "end_frames/scene_E01S01.png", shared_bytes, session_factory=sessions
    )
    loc_b = await save_unversioned_media(
        "demo", project_dir, "characters/refs/Alice.png", shared_bytes, session_factory=sessions
    )
    assert loc_a.stored is not None
    assert loc_b.stored is not None
    assert loc_a.stored.key == shared_key

    refs = await _all_formal_refs(sessions)
    assert ("demo", loc_a.content_id, REF_ACTIVE, shared_key) in refs
    assert ("demo", loc_b.content_id, REF_ACTIVE, shared_key) in refs
    assert not any(state == REF_PENDING for _h, _c, state, _k in refs)

    async with sessions() as session:
        obj_id = (
            await session.execute(select(FormalObject.id).where(FormalObject.object_key == shared_key))
        ).scalar_one()

    assert await collect_unreferenced_objects([obj_id], session_factory=sessions) == 0
    assert await retain_formal_objects(layout.projects_dir, session_factory=sessions) == 0
    assert (BUCKET, shared_key) in s3.objects

    remove_unversioned_media(project_dir, "end_frames/scene_E01S01.png")
    assert await reconcile_and_collect("demo", project_dir, session_factory=sessions) == 0
    assert (BUCKET, shared_key) in s3.objects

    remove_unversioned_media(project_dir, "characters/refs/Alice.png")
    assert await reconcile_and_collect("demo", project_dir, session_factory=sessions) == 1
    assert (BUCKET, shared_key) not in s3.objects

    recovered_bytes = solid_png_bytes((90, 200, 90), size=(16, 16))
    recovered_digest = hashlib.sha256(recovered_bytes).hexdigest()
    recovered_key = formal_object_key(recovered_digest, ".png")
    s3.objects[(BUCKET, recovered_key)] = recovered_bytes
    async with sessions() as session:
        conn = await ObjectStorageConnectionRepository(session).get()
        assert conn is not None
        obj = FormalObject(
            connection_id=conn.id,
            endpoint=conn.endpoint,
            bucket=conn.bucket,
            object_key=recovered_key,
            content_digest=recovered_digest,
            size=len(recovered_bytes),
            state="stored",
            created_attempt="interrupted-attempt-1",
            delete_attempts=0,
        )
        session.add(obj)
        await session.flush()
        session.add(
            FormalObjectRef(
                object_id=obj.id,
                holder_kind="project",
                holder_id="demo",
                attempt_id="interrupted-attempt-1",
                state=REF_PENDING,
            )
        )
        await session.commit()
        from lib.material.storage import ObjectLocator

        stored_locator = ObjectLocator(conn.id, conn.bucket, recovered_key)

    unsettled_loc = SQLiteHistory(project_dir).put_media_locator(
        "style_reference.png", digest=recovered_digest, extension=".png", stored=stored_locator
    )
    settled_count = await recover_formal_commits(sessions, project_path_of=lambda name: layout.projects_dir / name)
    assert settled_count == 1
    assert await recover_formal_commits(sessions, project_path_of=lambda name: layout.projects_dir / name) == 0
    assert ("demo", unsettled_loc.content_id, REF_ACTIVE, recovered_key) in await _all_formal_refs(sessions)
    assert (BUCKET, recovered_key) in s3.objects


@pytest.mark.asyncio
async def test_evicted_work_file_zero_get_status_and_verified_on_demand_fetch(
    media_locator_sessions: async_sessionmaker[AsyncSession],
    layout: DataRootLayout,
    s3: MemoryS3,
) -> None:
    sessions = media_locator_sessions
    await _enable_object_storage(sessions)
    project_dir = layout.projects_dir / "demo"
    end_bytes = solid_png_bytes((240, 180, 40), size=(16, 16))
    end_digest = hashlib.sha256(end_bytes).hexdigest()
    held_bytes = solid_png_bytes((40, 200, 180), size=(16, 16))

    loc_end = await save_unversioned_media(
        "demo", project_dir, "end_frames/scene_E01S01.png", end_bytes, session_factory=sessions
    )
    loc_held = await save_unversioned_media(
        "demo", project_dir, "characters/refs/Alice.png", held_bytes, session_factory=sessions
    )
    assert loc_end.stored is not None
    assert loc_held.stored is not None

    end_path = project_dir / loc_end.path
    held_path = project_dir / loc_held.path
    _make_old(end_path)
    _make_old(held_path)

    with hold_work_file(held_path):
        cleanup = await cleanup_work_cache(layout.projects_dir, min_idle=timedelta(hours=1), session_factory=sessions)
    assert cleanup.removed == 1
    assert cleanup.kept_in_use == 1
    assert not end_path.exists()
    assert held_path.is_file()

    s3.calls.clear()
    assert material_file_present(end_path) is True
    assert material_file_digest(end_path) == end_digest
    assert project_media_path_occupied(project_dir, loc_end.path) is True
    entries = await list_file_view(project_dir, "end_frames", session_factory=sessions)
    assert any(entry.path == loc_end.path and entry.remote_only and entry.size == len(end_bytes) for entry in entries)
    assert [op for op, _b, _k in s3.calls if op == "get"] == []

    async with local_work_files(project_dir, [loc_end.path], session_factory=sessions):
        assert end_path.is_file()
        assert end_path.read_bytes() == end_bytes
    assert [op for op, _b, _k in s3.calls if op == "get"] == ["get"]

    _make_old(end_path)
    recent_cleanup = await cleanup_work_cache(
        layout.projects_dir, min_idle=timedelta(hours=1), session_factory=sessions
    )
    assert recent_cleanup.kept_in_use >= 1
    assert end_path.is_file()

    await cleanup_work_cache(layout.projects_dir, min_idle=timedelta(seconds=-1), session_factory=sessions)
    assert not end_path.exists()
    s3.objects[(BUCKET, loc_end.stored.key)] = b"corrupted-remote-bytes"
    with pytest.raises(MaterialFetchFailedError) as error:
        await ensure_work_file(project_dir, loc_end.path, session_factory=sessions)
    assert error.value.params["reason"] == "content_mismatch"
    assert not end_path.exists()


@pytest.mark.parametrize("query", ["present", "digest"])
async def test_work_file_appearing_during_digest_lookup(media_locator_sessions, layout, s3, monkeypatch, query):
    await _enable_object_storage(media_locator_sessions)
    project = layout.projects_dir / "demo"
    rel = "end_frames/scene_E01S01.png"
    await save_unversioned_media("demo", project, rel, b"registered", session_factory=media_locator_sessions)
    path = project / rel
    path.unlink()
    if query == "present":
        path = path.with_name("newly-local.png")
    connect = sqlite3.connect

    def publish_during_lookup(*args, **kwargs):
        connection = connect(*args, **kwargs)
        if not path.exists():
            path.write_bytes(b"now local")
        return connection

    monkeypatch.setattr(sqlite3, "connect", publish_during_lookup)
    if query == "present":
        assert material_file_present(path)
    else:
        assert material_file_digest(path) == hashlib.sha256(b"now local").hexdigest()
    assert not any(op == "get" for op, _, _ in s3.calls)


async def test_failed_batch_holds_fetch_lock_until_install_finishes(media_locator_sessions, layout, s3, monkeypatch):
    await _enable_object_storage(media_locator_sessions)
    project = layout.projects_dir / "demo"
    installing = asyncio.Event()
    allow_failure = threading.Event()
    metadata_ready = asyncio.Barrier(3)
    download = work_files._download

    async def download_after_all_lookups(stored, session_factory):
        await asyncio.wait_for(metadata_ready.wait(), timeout=10)
        return await download(stored, session_factory)

    monkeypatch.setattr(work_files, "_download", download_after_all_lookups)
    pending_download = threading.Event()
    sibling_started = asyncio.Event()
    sibling_finished = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    paths = []
    keys = []
    for name in ("a", "b", "c"):
        locator = await save_unversioned_media(
            "demo", project, f"end_frames/{name}.png", name.encode(), session_factory=media_locator_sessions
        )
        paths.append(locator.path)
        assert locator.stored is not None
        keys.append(locator.stored.key)
        (project / locator.path).unlink()
    get_object = s3.get_object
    replace = os.replace
    target = project / paths[0]

    def fetch(*, Bucket, Key):
        if Key == keys[1]:
            allow_failure.wait()
            raise s3_client_error(404, "NoSuchKey")
        if Key == keys[2]:
            pending_download.set()
            loop.call_soon_threadsafe(sibling_started.set)
            try:
                release.wait()
                return get_object(Bucket=Bucket, Key=Key)
            finally:
                loop.call_soon_threadsafe(sibling_finished.set)
        return get_object(Bucket=Bucket, Key=Key)

    def pause_before_publish(src, dst, **kwargs):
        if Path(dst) == target:
            loop.call_soon_threadsafe(installing.set)
            release.wait()
        return replace(src, dst, **kwargs)

    async def batch():
        async with work_files.held_work_files(project, paths, session_factory=media_locator_sessions):
            pytest.fail("failed download must stop the batch")

    monkeypatch.setattr(s3, "get_object", fetch)
    monkeypatch.setattr(os, "replace", pause_before_publish)
    task = asyncio.create_task(batch())
    try:
        await asyncio.wait_for(asyncio.gather(installing.wait(), sibling_started.wait()), 10)
        allow_failure.set()
        async with asyncio.timeout(10), work_files._fetch_lock(project / paths[2]):
            pass
        locked = work_files._fetch_lock(target).locked()
        leased = work_files.in_use_or_recent(target, project.stat(), float("inf"))
    finally:
        allow_failure.set()
        release.set()
        if pending_download.is_set():
            await asyncio.wait_for(sibling_finished.wait(), 10)
        with pytest.raises(MaterialFetchFailedError) as error:
            await task
        assert error.value.params["reason"] == "not_found"
    assert locked
    assert leased
    assert target.read_bytes() == b"a"
    assert not work_files._fetch_lock(target).locked()
    assert not work_files.in_use_or_recent(target, project.stat(), float("inf"))


@pytest.mark.asyncio
async def test_evicted_image_with_explicit_extension(media_locator_sessions, layout, s3):
    sessions = media_locator_sessions
    await _enable_object_storage(sessions)
    project = layout.projects_dir / "demo"
    relative = "characters/refs/portrait"
    data = solid_png_bytes((10, 20, 30))
    await save_unversioned_media("demo", project, relative, data, extension=".png", session_factory=sessions)
    (project / relative).unlink()
    assert material_file_digest(project / relative) == hashlib.sha256(data).hexdigest()


@pytest.mark.asyncio
async def test_project_retirement_restore_and_permanent_delete_for_unversioned_media(
    file_session_factory: async_sessionmaker[AsyncSession],
    layout: DataRootLayout,
    s3: MemoryS3,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bind_session_factory(monkeypatch, file_session_factory)
    sessions = file_session_factory
    await _enable_object_storage(sessions)
    project_dir = layout.projects_dir / "demo"
    style_bytes = solid_png_bytes((150, 40, 190), size=(16, 16))
    loc = await save_unversioned_media(
        "demo", project_dir, "style_reference.png", style_bytes, session_factory=sessions
    )
    assert loc.stored is not None

    async with retiring_project(sessions, project_dir) as tombstone:
        with pytest.raises(ProjectRetiringError):
            await save_unversioned_media(
                "demo",
                project_dir,
                "end_frames/scene_E01S02.png",
                solid_png_bytes((10, 10, 10), size=(8, 8)),
                session_factory=sessions,
            )
        tombstone_dir = deleted_projects.move_in(layout, project_dir, tombstone)

    refs_after_retire = await _all_formal_refs(sessions)
    assert (tombstone, loc.content_id, REF_ACTIVE, loc.stored.key) in refs_after_retire
    assert not any(holder == "demo" for holder, _c, _s, _k in refs_after_retire)

    restored_dir = deleted_projects.move_out(layout, tombstone)
    assert restored_dir == layout.projects_dir / "demo"
    assert not tombstone_dir.exists()
    await restore_retired_project(sessions, tombstone, restored_dir)
    refs_after_restore = await _all_formal_refs(sessions)
    assert ("demo", loc.content_id, REF_ACTIVE, loc.stored.key) in refs_after_restore

    async with retiring_project(sessions, restored_dir) as retired_again:
        tombstone_dir = deleted_projects.move_in(layout, restored_dir, retired_again)
    assert (retired_again, loc.content_id, REF_ACTIVE, loc.stored.key) in await _all_formal_refs(sessions)
    await purge_deleted_project(retired_again)
    assert not tombstone_dir.exists()
    async with sessions() as session:
        assert (await session.scalars(select(FormalObjectRef.id))).all() == []
    assert (BUCKET, loc.stored.key) not in s3.objects


@pytest.mark.asyncio
async def test_relocation_convergence_and_force_disconnect_include_active_and_tombstone_media_locators(
    media_locator_sessions: async_sessionmaker[AsyncSession],
    layout: DataRootLayout,
    s3: MemoryS3,
) -> None:
    sessions = media_locator_sessions
    conn_id = await _enable_object_storage(sessions)
    pm = ProjectManager(layout.root)
    demo_dir = layout.projects_dir / "demo"
    tomb_source_dir = pm.create_project("retired")
    pm.create_project_metadata("retired", "retired", "Anime", "narration")

    active_bytes = solid_png_bytes((15, 160, 240), size=(16, 16))
    tomb_bytes = solid_png_bytes((240, 90, 15), size=(16, 16))

    active_loc = await save_unversioned_media(
        "demo", demo_dir, "end_frames/scene_E01S01.png", active_bytes, session_factory=sessions
    )
    tomb_loc = await save_unversioned_media(
        "retired", tomb_source_dir, "products/refs/Bottle_1.webp", tomb_bytes, session_factory=sessions
    )
    assert active_loc.stored is not None
    assert tomb_loc.stored is not None

    _make_old(demo_dir / active_loc.path)
    _make_old(tomb_source_dir / tomb_loc.path)
    await cleanup_work_cache(layout.projects_dir, min_idle=timedelta(hours=1), session_factory=sessions)
    assert not (demo_dir / active_loc.path).exists()
    assert not (tomb_source_dir / tomb_loc.path).exists()

    async with retiring_project(sessions, tomb_source_dir) as tombstone_id:
        deleted_projects.move_in(layout, tomb_source_dir, tombstone_id)

    same_name_dir = pm.create_project("retired")
    pm.create_project_metadata("retired", "retired", "Anime", "narration")

    plan = await inspect_relocation_plan(layout, sessions)
    assert plan.in_use_reference_count == 2
    assert plan.in_use_object_count == 2

    target = RelocationTargetConfig(
        region="us-east-1",
        endpoint="https://s3.us-east-1.amazonaws.com",
        bucket=NEW_BUCKET,
        addressing_style="auto",
        access_key_id="TEST-NEW-AK",
        secret_access_key="TEST-NEW-SK",
    )
    result = await run_relocation(
        layout,
        sessions,
        mode="switch",
        target=target,
        delete_remote_objects=True,
        expected_connection_id=conn_id,
    )
    assert result.status == "completed"
    assert result.promoted_references == 2

    promoted_active = get_unversioned_media_locator(demo_dir, active_loc.path)
    assert promoted_active is not None
    assert promoted_active.stored is None
    assert (demo_dir / active_loc.path).read_bytes() == active_bytes

    tombstone_dir = layout.deleted_projects_dir / tombstone_id
    promoted_tomb = get_unversioned_media_locator(tombstone_dir, tomb_loc.path)
    assert promoted_tomb is not None
    assert promoted_tomb.stored is None
    assert (tombstone_dir / tomb_loc.path).read_bytes() == tomb_bytes
    assert not (same_name_dir / tomb_loc.path).exists()

    async with sessions() as session:
        new_conn = await ObjectStorageConnectionRepository(session).get()
        assert new_conn is not None
        assert new_conn.bucket == NEW_BUCKET
        new_conn_id = new_conn.id

    salvage_bytes = solid_png_bytes((77, 88, 99), size=(16, 16))
    remote_evicted = await save_unversioned_media(
        "demo", demo_dir, "style_reference.png", salvage_bytes, session_factory=sessions
    )
    assert remote_evicted.stored is not None
    _make_old(demo_dir / remote_evicted.path)
    await cleanup_work_cache(layout.projects_dir, min_idle=timedelta(hours=1), session_factory=sessions)
    assert not (demo_dir / remote_evicted.path).exists()

    commit_unversioned_media_bytes(same_name_dir, "characters/refs/LocalCopy.png", salvage_bytes)
    s3.unreachable_buckets.add(NEW_BUCKET)

    disconnect = await force_disconnect_connection(
        layout,
        sessions,
        expected_connection_id=new_conn_id,
        acknowledged_unrecoverable_keys=(),
    )
    assert disconnect.salvaged_references == 1
    assert disconnect.unrecoverable_items == ()
    salvaged_loc = get_unversioned_media_locator(demo_dir, remote_evicted.path)
    assert salvaged_loc is not None
    assert salvaged_loc.stored is None
    assert (demo_dir / remote_evicted.path).read_bytes() == salvage_bytes


@pytest.mark.asyncio
async def test_external_image_url_direct_sign_hits_evicted_unversioned_media_zero_get_zero_put(
    media_locator_sessions: async_sessionmaker[AsyncSession],
    layout: DataRootLayout,
    s3: MemoryS3,
) -> None:
    sessions = media_locator_sessions
    await _enable_object_storage(sessions)

    project_dir = layout.projects_dir / "demo"
    jpeg_bytes = b"\xff\xd8\xff\xe0unversioned-direct-sign-jpeg"
    loc = await save_unversioned_media(
        "demo", project_dir, "products/refs/Drink_1.jpeg", jpeg_bytes, session_factory=sessions
    )
    assert loc.stored is not None
    target_path = project_dir / loc.path
    _make_old(target_path)
    await cleanup_work_cache(layout.projects_dir, min_idle=timedelta(hours=1), session_factory=sessions)
    assert not target_path.exists()

    s3.calls.clear()
    found = find_remote_work_file(target_path)
    assert found is not None
    found_project, work_file = found
    assert found_project == project_dir
    assert work_file.stored == loc.stored
    assert work_file.extension == ".jpg"

    source = await resolve_frozen_image_source_for_path(target_path, session_factory=sessions)
    assert source.formal_locator == loc.stored
    assert source.file_ext == ".jpg"
    assert source.content_version_id == loc.content_id

    issued = await issue_external_image_url(
        sessions,
        source=source,
        holder_kind="task",
        holder_id="task-unversioned-direct-1",
        data_root=layout.root,
    )
    assert issued.mode == "formal_object"
    assert [op for op, _b, _k in s3.calls if op in ("get", "put")] == []
    assert [call for call in s3.calls if call[0].startswith("presign:")] == [
        ("presign:get_object", loc.stored.bucket, loc.stored.key)
    ]

    relocated = relocate_unversioned_media(project_dir, loc.path, "products/refs/Soda_1.jpeg")
    assert relocated is not None
    assert relocated.content_id == loc.content_id
    assert relocated.stored == loc.stored
    assert get_unversioned_media_locator(project_dir, loc.path) is None
    assert find_remote_work_file(project_dir / "products/refs/Soda_1.jpeg") is not None


async def test_upgrade_evicted_video_preserves_uncertain_range(tmp_path, session_factory, monkeypatch, s3):
    from zipfile import ZipFile

    from lib.edit_timeline import EditTimelineService, RevisionAuthor
    from lib.project.project_migrations.runner import migrate_project_dir
    from tests.factories import make_test_video

    manager = ProjectManager(tmp_path)
    bind_session_factory(monkeypatch, session_factory)
    await _enable_object_storage(session_factory)
    with ZipFile(Path(__file__).parents[3] / "fixtures/released_archives/v0.40.0/planning-v22.zip") as archive:
        archive.extractall(manager.projects_dir)
    root = manager.projects_dir / "planning"
    path = root / "edit_timelines/episode_1/tl-3d7be782.json"
    old = json.loads(path.read_bytes())
    clips = old["revisions"][0]["content"]["clips"]
    clips.append({**clips[0], "id": "c2", "carries_narration": False, "trim": {"in_us": 100_000, "out_us": 900_000}})
    old["next_clip_number"] = 3
    path.write_text(json.dumps(old))

    # 已有远端定位的 v22 交换记录，两份工作文件都已清理。新视频仍按本地策略保存。
    source = root / "reference_videos/E1U4.mp4"
    make_test_video(source, duration_sec=1.5)
    versions = VersionManager(root)
    versions.add_version("reference_videos", "E1U4", "old", source_file=source)
    history = json.loads(versions.versions_file.read_bytes())
    record = history["reference_videos"]["E1U4"]["versions"][0]
    record.pop("media_info")
    async with formal_commit("planning", session_factory=session_factory) as storage:
        assert storage
        stored = await run_sync_transaction(storage.store, source, record["content_digest"])
        record["storage"] = stored.to_record()
        versions.versions_file.write_text(json.dumps(history))
        storage.track(root)
    cleanup = await cleanup_work_cache(manager.projects_dir, min_idle=timedelta(0), session_factory=session_factory)
    assert cleanup.removed == 2
    assert migrate_project_dir(root)
    s3.unreachable_buckets.add(BUCKET)
    service = EditTimelineService(manager)
    first = await service.read("planning", old["id"])
    assert [clip.status for clip in first.clips] == ["range_unknown", "video_unreadable"]
    s3.unreachable_buckets.clear()
    fresh = await service.create_from_script(
        "planning", episode=1, name="新剪法", author=RevisionAuthor(kind="creator", user_id="default")
    )
    assert fresh.duration == 1.5
    assert fresh.clips[0].trim
    assert fresh.clips[0].trim.basis_version == 1
    assert not migrate_project_dir(root)
    again = await EditTimelineService(ProjectManager(tmp_path)).read("planning", old["id"])
    assert [clip.status for clip in again.clips] == ["range_unknown", "ready"]
    assert again.clips[1].duration == 0.8
    current = VersionManager(root).get_current_record("reference_videos", "E1U4")
    assert current
    assert current["media_info"]["video_us"] == 1_500_000
