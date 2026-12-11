"""四类无版本项目图片接入对象存储、逻辑占用校验、清除回收、风格分析竞态与收敛闭环集成测试（Spec #4206 / Issue #4216）。

保留真实 FastAPI 路由、SQLite 数据库、正式提交、项目锁、回收站、文件视图与收敛编排，
仅在对象存储 SDK（``use_object_storage_sdk``）与风格分析文本模型（``use_text_generator``）边界替换替身。
"""

import asyncio
import hashlib
import io
import os
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import portalocker
import pytest
from fastapi import Depends, FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lib.artifacts.artifact_planner import plan_artifact_target_state
from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.generation_input import asset_sheet_input, project_input_observation
from lib.artifacts.sqlite_history import SQLiteHistory
from lib.db import get_async_session
from lib.db.models.object_storage import FormalObject, FormalObjectRef
from lib.i18n import _
from lib.material.formal_objects import (
    REF_ACTIVE,
    REF_TRASHED,
    retain_formal_objects,
    sweep_formal_objects,
)
from lib.material.project_media import (
    get_unversioned_media_locator,
    save_unversioned_media,
)
from lib.material.remote_holders import ActiveProjectsHolder
from lib.material.work_files import (
    cleanup_work_cache,
    remote_work_file_digests,
)
from lib.project.data_validator import DataValidator
from lib.project.project_change_hints import register_project_change_listener
from lib.project.project_manager import ProjectManager
from lib.prompts.style_templates import list_template_ids
from lib.script.reference_video.execution_checkpoint import ProviderMediaInput, stage_provider_media_for_task
from lib.script.storyboard_sequence import resolve_end_frame_snapshot
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.dependencies import require_valid_project_name
from server.http.error_handlers import register_error_handlers
from server.routers.assets import characters, products
from server.routers.generation import end_frames, shot_uploads
from server.routers.projects import file_view, files, project_trash, projects
from server.routers.system import object_storage
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import (
    bind_session_factory,
    intercept_file_replace,
    intercept_sqlite_connect,
    s3_client_error,
    use_object_storage_sdk,
    use_project_manager,
    use_text_generator,
)

OLD_BUCKET = "unversioned-old-bucket"
NEW_BUCKET = "unversioned-new-bucket"
OLD_CONN = {
    "kind": "s3",
    "region": "cn-beijing",
    "endpoint": "https://tos-s3-cn-beijing.volces.com",
    "bucket": OLD_BUCKET,
    "addressing_style": "virtual",
    "access_key_id": "TEST-UNV-AK-0001",
    "secret_access_key": "TEST-UNV-SK-0001",
}
NEW_CONN = {
    "kind": "s3",
    "region": "us-east-1",
    "endpoint": "https://s3.us-east-1.amazonaws.com",
    "bucket": NEW_BUCKET,
    "addressing_style": "auto",
    "access_key_id": "TEST-UNV-AK-0002",
    "secret_access_key": "TEST-UNV-SK-0002",
}


class _MemoryS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.content_types: dict[tuple[str, str], str | None] = {}
        self.calls: list[tuple[str, str, str]] = []

    def _record(self, op: str, bucket: str, key: str) -> None:
        self.calls.append((op, bucket, key))

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
        self._record("put", Bucket, Key)
        self.objects[(Bucket, Key)] = Body
        self.content_types[(Bucket, Key)] = ContentType
        return {"ETag": "etag"}

    def head_object(self, *, Bucket: str, Key: str):
        self._record("head", Bucket, Key)
        if (Bucket, Key) not in self.objects:
            raise s3_client_error(404, "NoSuchKey")
        return {
            "ContentLength": len(self.objects[(Bucket, Key)]),
            "ETag": "etag",
            "ContentType": self.content_types.get((Bucket, Key)),
        }

    def get_object(self, *, Bucket: str, Key: str):
        self._record("get", Bucket, Key)
        if (Bucket, Key) not in self.objects:
            raise s3_client_error(404, "NoSuchKey")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def delete_object(self, *, Bucket: str, Key: str):
        self._record("delete", Bucket, Key)
        self.objects.pop((Bucket, Key), None)
        return {}

    def get_calls(self, key: str | None = None) -> list[tuple[str, str, str]]:
        return [call for call in self.calls if call[0] == "get" and (key is None or call[2] == key)]

    def put_calls(self, key: str | None = None) -> list[tuple[str, str, str]]:
        return [call for call in self.calls if call[0] == "put" and (key is None or call[2] == key)]


def _img_bytes(fmt: str, color: tuple[int, int, int], size: tuple[int, int] = (8, 8)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def _install_style_analyzer(monkeypatch: pytest.MonkeyPatch, text: str = "watercolor pastel style") -> None:
    async def generate(request: Any, *, project_name: str):
        assert await asyncio.to_thread(request.images[0].path.is_file)
        return SimpleNamespace(text=text)

    async def create(*args: Any, **kwargs: Any):
        return SimpleNamespace(generate=generate)

    use_text_generator(monkeypatch, create)


def _seed_episode_script(pm: ProjectManager, project_name: str) -> None:
    script = {
        "episode": 1,
        "title": "Episode 1",
        "segments": [
            {
                "segment_id": "E1S01",
                "novel_text": "opening shot",
                "duration_seconds": 5,
                "image_prompt": "a hero standing in rain",
                "video_prompt": "slow push in",
                "characters_in_segment": ["Alice"],
                "generated_assets": {},
            }
        ],
    }
    pm.save_script(project_name, script, "episode_1.json")


class _Env:
    def __init__(
        self,
        client: TestClient,
        pm: ProjectManager,
        project_dir: Path,
        bucket: _MemoryS3,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.client = client
        self.pm = pm
        self.project_dir = project_dir
        self.bucket = bucket
        self.session_factory = session_factory

    def run(self, coro: Any) -> Any:
        return asyncio.run(coro)

    def enable_object_storage(self) -> int:
        resp = self.client.put("/api/v1/object-storage/connection", json=OLD_CONN)
        assert resp.status_code == 200, resp.text
        conn_id = resp.json()["id"]
        target = self.client.put(
            "/api/v1/object-storage/new-image-target",
            json={"target": "object_storage"},
        )
        assert target.status_code == 200, target.text
        return conn_id

    def evict_all_cache(self) -> int:
        res = self.run(
            cleanup_work_cache(
                self.pm.projects_dir,
                min_idle=timedelta(seconds=-60),
                session_factory=self.session_factory,
            )
        )
        return res.removed

    def formal_objects(self) -> list[FormalObject]:
        async def _load() -> list[FormalObject]:
            async with self.session_factory() as session:
                return list((await session.execute(select(FormalObject))).scalars())

        return self.run(_load())

    def formal_refs(self) -> list[FormalObjectRef]:
        async def _load() -> list[FormalObjectRef]:
            async with self.session_factory() as session:
                return list((await session.execute(select(FormalObjectRef))).scalars())

        return self.run(_load())


@pytest.fixture
def media_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_engine: AsyncEngine,
) -> _Env:
    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    bind_session_factory(monkeypatch, session_factory)

    pm = ProjectManager(tmp_path / "data")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    project_dir = pm.get_project_path("demo")
    use_project_manager(monkeypatch, pm)

    bucket = _MemoryS3()
    use_object_storage_sdk(monkeypatch, lambda _cfg: bucket)
    _install_style_analyzer(monkeypatch)

    app = FastAPI(dependencies=[Depends(require_valid_project_name)])
    for module in (
        projects,
        characters,
        products,
        files,
        end_frames,
        file_view,
        project_trash,
        object_storage,
        shot_uploads,
    ):
        app.include_router(module.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(files.public_router, prefix="/api/v1")
    register_error_handlers(app)

    async def _override_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _override_session
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="admin", role="admin")

    client = TestClient(app, raise_server_exceptions=False)
    assert (
        client.post("/api/v1/projects/demo/characters", json={"name": "Alice", "description": "Hero"}).status_code
        == 200
    )
    assert (
        client.post("/api/v1/projects/demo/products", json={"name": "Mug", "description": "Ceramic mug"}).status_code
        == 200
    )
    _seed_episode_script(pm, "demo")
    return _Env(client, pm, project_dir, bucket, session_factory)


@pytest.mark.parametrize(
    ("kind", "ext", "pil_format", "color"),
    [
        ("end_frame_upload", ".png", "PNG", (220, 40, 40)),
        ("end_frame_select", ".png", "PNG", (40, 180, 90)),
        ("character_ref", ".png", "PNG", (40, 90, 220)),
        ("product_ref_png", ".png", "PNG", (200, 180, 30)),
        ("product_ref_jpg", ".jpeg", "JPEG", (180, 60, 180)),
        ("product_ref_webp", ".webp", "WEBP", (30, 180, 200)),
        ("style_image", ".png", "PNG", (120, 100, 80)),
    ],
)
def test_four_unversioned_media_types_full_remote_lifecycle(
    media_env: _Env,
    kind: str,
    ext: str,
    pil_format: str,
    color: tuple[int, int, int],
) -> None:
    """四类无版本图片参数化闭环：正式提交结算保留 → 清缓存 → 校验/状态/文件视图零 GET → 预览/下载/生成按需 GET。"""
    media_env.enable_object_storage()
    payload = _img_bytes(pil_format, color)

    if kind == "end_frame_upload":
        resp = media_env.client.post(
            "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
            files={"file": (f"ef{ext}", payload, "image/png")},
        )
        assert resp.status_code == 200, resp.text
        rel = resp.json()["end_frame_image"]
        expected_ext = ".png"
    elif kind == "end_frame_select":
        sb_resp = media_env.client.post(
            "/api/v1/projects/demo/shots/E1S01/upload/storyboard?script_file=episode_1.json",
            files={"file": ("sb.png", payload, "image/png")},
        )
        assert sb_resp.status_code == 200, sb_resp.text
        assert media_env.evict_all_cache() >= 1
        resp = media_env.client.post(
            "/api/v1/projects/demo/shots/E1S01/end-frame/select",
            json={"script_file": "episode_1.json", "source_path": "storyboards/scene_E1S01.png"},
        )
        assert resp.status_code == 200, resp.text
        rel = resp.json()["end_frame_image"]
        expected_ext = ".png"
    elif kind == "character_ref":
        resp = media_env.client.post(
            "/api/v1/projects/demo/upload/character_ref?name=Alice",
            files={"file": (f"alice{ext}", payload, "image/png")},
        )
        assert resp.status_code == 200, resp.text
        rel = resp.json()["path"]
        expected_ext = ".png"
    elif kind.startswith("product_ref_"):
        resp = media_env.client.post(
            "/api/v1/projects/demo/upload/product_ref?name=Mug",
            files={"file": (f"mug{ext}", payload, f"image/{pil_format.lower()}")},
        )
        assert resp.status_code == 200, resp.text
        rel = resp.json()["path"]
        expected_ext = ".jpg" if ext == ".jpeg" else ext
        assert rel.endswith(expected_ext)
    else:
        resp = media_env.client.post(
            "/api/v1/projects/demo/style-image",
            files={"file": (f"style{ext}", payload, "image/png")},
        )
        assert resp.status_code == 200, resp.text
        rel = resp.json()["style_image"]
        expected_ext = ".png"

    expected_bytes = (media_env.project_dir / rel).read_bytes()
    if kind == "end_frame_select":
        with Image.open(io.BytesIO(expected_bytes)) as selected, Image.open(io.BytesIO(payload)) as source:
            assert selected.size == source.size
            assert selected.convert("RGB").tobytes() == source.convert("RGB").tobytes()
    expected_digest = hashlib.sha256(expected_bytes).hexdigest()

    locator = get_unversioned_media_locator(media_env.project_dir, rel)
    assert locator is not None
    assert locator.stored is not None
    assert locator.extension == expected_ext
    assert locator.digest == expected_digest
    assert locator.stored.key.endswith(expected_ext)
    assert (OLD_BUCKET, locator.stored.key) in media_env.bucket.objects

    collected = media_env.run(
        retain_formal_objects(media_env.pm.projects_dir, session_factory=media_env.session_factory)
    )
    swept = media_env.run(sweep_formal_objects(session_factory=media_env.session_factory))
    assert collected == 0
    assert swept == 0
    assert (OLD_BUCKET, locator.stored.key) in media_env.bucket.objects
    assert any(
        ref.content_version_id == locator.content_id and ref.state == REF_ACTIVE for ref in media_env.formal_refs()
    )

    assert media_env.evict_all_cache() >= 1
    assert not (media_env.project_dir / rel).exists()
    assert (OLD_BUCKET, locator.stored.key) in media_env.bucket.objects

    gets_before = len(media_env.bucket.get_calls())
    validation = DataValidator(str(media_env.pm.projects_dir)).validate_project_tree(media_env.project_dir)
    assert validation.valid, validation.errors

    parent_rel = Path(rel).parent.as_posix()
    parent_query = "" if parent_rel == "." else parent_rel
    fv_resp = media_env.client.get(f"/api/v1/projects/demo/file-view?path={parent_query}")
    assert fv_resp.status_code == 200, fv_resp.text
    fv_entry = next((item for item in fv_resp.json()["entries"] if item["path"] == rel), None)
    assert fv_entry is not None
    assert fv_entry.get("remote_only") is True
    assert fv_entry["size"] == len(expected_bytes)
    assert fv_entry["role"] == "referenced"

    if kind.startswith("end_frame"):
        script = media_env.pm.load_script("demo", "episode_1.json")
        resolved_ef = resolve_end_frame_snapshot(
            project_path=media_env.project_dir, resource_id="E1S01", item=script["segments"][0]
        )
        assert resolved_ef == media_env.project_dir / rel
        plan_artifact_target_state(media_env.project_dir)
    elif kind in {"character_ref"} or kind.startswith("product_ref_"):
        project_data = media_env.pm.load_project("demo")
        asset_type = "character" if kind == "character_ref" else "product"
        asset_name = "Alice" if asset_type == "character" else "Mug"
        assembled = asset_sheet_input(
            project=project_data,
            asset_type=asset_type,
            name=asset_name,
            observation=project_input_observation(media_env.project_dir),
        )
        assert assembled.gaps == ()
        assert any(ref.artifact_path == rel for ref in assembled.references)

    assert len(media_env.bucket.get_calls()) == gets_before
    preview_gets_before = len(media_env.bucket.get_calls(locator.stored.key))

    preview_resp = media_env.client.get(f"/api/v1/files/demo/{rel}")
    assert preview_resp.status_code == 200
    assert preview_resp.content == expected_bytes
    assert len(media_env.bucket.get_calls(locator.stored.key)) == preview_gets_before + 1

    assert media_env.evict_all_cache() >= 1
    assert not (media_env.project_dir / rel).exists()
    content_resp = media_env.client.get(f"/api/v1/projects/demo/file-view/content?path={rel}&download=true")
    assert content_resp.status_code == 200
    assert content_resp.content == expected_bytes

    if kind.startswith("end_frame"):
        from lib.material.frozen_images import materialize_frozen_image
        from lib.script.reference_video.execution_checkpoint import cleanup_staged_provider_media_async

        assert media_env.evict_all_cache() >= 1
        assert not (media_env.project_dir / rel).exists()
        stage_gets_before = len(media_env.bucket.get_calls())
        staged = media_env.run(
            stage_provider_media_for_task(
                media_env.project_dir,
                "task-ef-1",
                (
                    ProviderMediaInput(
                        path=media_env.project_dir / rel,
                        role="end_image",
                        logical_type="storyboard",
                        logical_name="E1S01",
                        kind="last_frame",
                    ),
                ),
            )
        )
        assert len(media_env.bucket.get_calls()) == stage_gets_before
        assert staged[0].sha256 == expected_digest
        assert staged[0].staged_locator is None
        assert staged[0].storage == locator.stored
        assert staged[0].content_version_id == locator.content_id

        mat_dir = media_env.project_dir.parent / "_mat_end_frame"
        materialized = media_env.run(
            materialize_frozen_image(staged[0].to_frozen_image_descriptor(media_env.project_dir), mat_dir)
        )
        assert len(media_env.bucket.get_calls(locator.stored.key)) == preview_gets_before + 3
        assert materialized.read_bytes() == expected_bytes
        media_env.run(cleanup_staged_provider_media_async(media_env.project_dir, "task-ef-1"))


@pytest.mark.parametrize("recreate_before_install", [False, True])
@pytest.mark.parametrize("window", ["download", "enumeration"])
@pytest.mark.parametrize("file_view", [False, True])
def test_image_preview_during_project_deletion(
    media_env: _Env, monkeypatch, recreate_before_install: bool, window, file_view: bool
) -> None:
    media_env.enable_object_storage()
    client = media_env.client
    uploaded = client.post(
        "/api/v1/projects/demo/upload/character_ref?name=Alice",
        files={"file": ("alice.png", _img_bytes("PNG", (20, 30, 40)), "image/png")},
    )
    assert uploaded.status_code == 200
    rel = uploaded.json()["path"]
    original = (media_env.project_dir / rel).read_bytes()
    assert media_env.evict_all_cache() == 1
    downloaded, resume = Event(), Event()
    get_object = media_env.bucket.get_object

    def paused_download(**request):
        result = get_object(**request)
        downloaded.set()
        resume.wait()
        return result

    move_ready, allow_move = Event(), Event()
    if window == "download":
        monkeypatch.setattr(media_env.bucket, "get_object", paused_download)
    else:
        rename = os.rename

        def paused_rename(src, dst, *args, **kwargs):
            if Path(src) == media_env.project_dir:
                move_ready.set()
                allow_move.wait()
            return rename(src, dst, *args, **kwargs)

        monkeypatch.setattr(os, "rename", paused_rename)
        connect = sqlite3.connect
        uri = SQLiteHistory(media_env.project_dir).path.absolute().as_uri() + "?mode=rw"

        def paused_connect(database, *args, **kwargs):
            if move_ready.is_set() and database == uri and not downloaded.is_set():
                downloaded.set()
                resume.wait()
            return connect(database, *args, **kwargs)

        intercept_sqlite_connect(monkeypatch, paused_connect)

    def recreate():
        response = client.post(
            "/api/v1/projects", json={"name": "demo", "title": "New", "generation_mode": "storyboard"}
        )
        assert response.status_code == 200, response.text

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            deletion = None
            if window == "enumeration":
                deletion = pool.submit(client.delete, "/api/v1/projects/demo")
                assert move_ready.wait(10)
            url = f"/api/v1/projects/demo/file-view/content?path={rel}" if file_view else f"/api/v1/files/demo/{rel}"
            preview = pool.submit(client.get, url)
            assert downloaded.wait(10)
            allow_move.set()
            if deletion is None:
                deletion = pool.submit(client.delete, "/api/v1/projects/demo")
            deleted = deletion.result(timeout=10)
            assert deleted.status_code == 200
            if recreate_before_install:
                pool.submit(recreate).result(timeout=10)
                replacement = media_env.project_dir / rel
                replacement.parent.mkdir(parents=True, exist_ok=True)
                replacement.write_bytes(b"new project")
        finally:
            allow_move.set()
            resume.set()
        assert preview.result(timeout=10).status_code == 404
    if not recreate_before_install:
        assert not media_env.project_dir.exists()
        recreate()
    if recreate_before_install:
        assert (media_env.project_dir / rel).read_bytes() == b"new project"
    else:
        assert not (media_env.project_dir / rel).parent.exists()
    (entry,) = client.get("/api/v1/deleted-projects").json()["projects"]
    assert [ref.project_name for ref in media_env.formal_refs()] == [entry["id"]]
    restored = client.post(f"/api/v1/deleted-projects/{quote(entry['id'], safe='')}/restore")
    assert restored.json() == {"name": "demo-2"}
    assert [ref.project_name for ref in media_env.formal_refs()] == ["demo-2"]
    assert client.get(f"/api/v1/files/demo-2/{rel}").content == original


def test_preview_propagates_database_failure_in_existing_project(media_env: _Env, monkeypatch):
    uri = SQLiteHistory(media_env.project_dir).path.absolute().as_uri() + "?mode=rw"
    connect = sqlite3.connect

    def fail_connect(database, *args, **kwargs):
        if database == uri:
            raise sqlite3.OperationalError("injected database failure")
        return connect(database, *args, **kwargs)

    intercept_sqlite_connect(monkeypatch, fail_connect)
    with pytest.raises(sqlite3.OperationalError, match="injected database failure"):
        TestClient(media_env.client.app, raise_server_exceptions=True).get(
            "/api/v1/files/demo/characters/refs/Alice.png"
        )


def test_product_ref_sequence_does_not_collide_after_cache_eviction(media_env: _Env) -> None:
    """清掉商品原图本地工作缓存后再上传多格式新图，不撞序号、不覆盖远端旧图。"""
    media_env.enable_object_storage()
    uploads: list[tuple[str, bytes]] = []
    for filename, fmt, color in (
        ("a.png", "PNG", (10, 0, 0)),
        ("b.jpeg", "JPEG", (0, 10, 0)),
        ("c.webp", "WEBP", (0, 0, 10)),
    ):
        raw = _img_bytes(fmt, color)
        resp = media_env.client.post(
            "/api/v1/projects/demo/upload/product_ref?name=Mug",
            files={"file": (filename, raw, f"image/{fmt.lower()}")},
        )
        assert resp.status_code == 200, resp.text
        uploads.append((resp.json()["path"], raw))

    assert [p for p, _ in uploads] == [
        "products/refs/Mug_1.png",
        "products/refs/Mug_2.jpg",
        "products/refs/Mug_3.webp",
    ]
    assert media_env.evict_all_cache() == 3
    for path, _raw in uploads:
        assert not (media_env.project_dir / path).exists()

    for filename, fmt, color, expected_path in (
        ("d.png", "PNG", (20, 20, 0), "products/refs/Mug_4.png"),
        ("e.jpg", "JPEG", (0, 20, 20), "products/refs/Mug_5.jpg"),
    ):
        raw = _img_bytes(fmt, color)
        resp = media_env.client.post(
            "/api/v1/projects/demo/upload/product_ref?name=Mug",
            files={"file": (filename, raw, f"image/{fmt.lower()}")},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["path"] == expected_path
        uploads.append((expected_path, raw))

    product = media_env.pm.load_project("demo")["products"]["Mug"]
    assert product["reference_images"] == [p for p, _ in uploads]
    for path, raw in uploads:
        preview = media_env.client.get(f"/api/v1/files/demo/{path}")
        assert preview.status_code == 200
        assert preview.content == raw


def test_asset_rename_relocates_evicted_remote_reference_images_without_network_io(media_env: _Env) -> None:
    """重命名角色与商品资产时，缓存已清理的远端原图零下载、零重复上传同步迁移定位，且检测远端目标碰撞。"""
    media_env.enable_object_storage()
    char_bytes = _img_bytes("PNG", (99, 10, 10))
    prod_png = _img_bytes("PNG", (10, 99, 10))
    prod_jpg = _img_bytes("JPEG", (10, 10, 99))

    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/character_ref?name=Alice",
            files={"file": ("alice.png", char_bytes, "image/png")},
        ).status_code
        == 200
    )
    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/product_ref?name=Mug",
            files={"file": ("m1.png", prod_png, "image/png")},
        ).status_code
        == 200
    )
    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/product_ref?name=Mug",
            files={"file": ("m2.jpg", prod_jpg, "image/jpeg")},
        ).status_code
        == 200
    )

    old_char_loc = get_unversioned_media_locator(media_env.project_dir, "characters/refs/Alice.png")
    sheet = media_env.client.patch(
        "/api/v1/projects/demo/products/Mug", json={"product_sheet": "products/refs/Mug_1.png"}
    )
    assert sheet.status_code == 200, sheet.text
    old_prod1_loc = get_unversioned_media_locator(media_env.project_dir, "products/refs/Mug_1.png")
    old_prod2_loc = get_unversioned_media_locator(media_env.project_dir, "products/refs/Mug_2.jpg")
    assert old_char_loc
    assert old_prod1_loc
    assert old_prod2_loc

    assert media_env.evict_all_cache() == 3
    gets_before = len(media_env.bucket.get_calls())
    puts_before = len(media_env.bucket.put_calls())

    char_rename = media_env.client.post("/api/v1/projects/demo/characters/Alice/rename", json={"new_name": "Alicia"})
    assert char_rename.status_code == 200, char_rename.text
    assert char_rename.json()["files"] >= 1

    prod_rename = media_env.client.post("/api/v1/projects/demo/products/Mug/rename", json={"new_name": "Cup"})
    assert prod_rename.status_code == 200, prod_rename.text
    assert prod_rename.json()["files"] >= 2

    assert len(media_env.bucket.get_calls()) == gets_before
    assert len(media_env.bucket.put_calls()) == puts_before

    project = media_env.pm.load_project("demo")
    assert project["characters"]["Alicia"]["reference_image"] == "characters/refs/Alicia.png"
    assert project["products"]["Cup"]["product_sheet"] == "products/refs/Cup_1.png"
    assert project["products"]["Cup"]["reference_images"] == [
        "products/refs/Cup_1.png",
        "products/refs/Cup_2.jpg",
    ]
    assert get_unversioned_media_locator(media_env.project_dir, "characters/refs/Alice.png") is None
    new_char_loc = get_unversioned_media_locator(media_env.project_dir, "characters/refs/Alicia.png")
    new_prod1_loc = get_unversioned_media_locator(media_env.project_dir, "products/refs/Cup_1.png")
    new_prod2_loc = get_unversioned_media_locator(media_env.project_dir, "products/refs/Cup_2.jpg")
    assert new_char_loc is not None
    assert new_char_loc.content_id == old_char_loc.content_id
    assert new_char_loc.stored == old_char_loc.stored
    assert new_prod1_loc is not None
    assert new_prod1_loc.content_id == old_prod1_loc.content_id
    assert new_prod2_loc is not None
    assert new_prod2_loc.content_id == old_prod2_loc.content_id

    assert media_env.client.get("/api/v1/files/demo/characters/refs/Alicia.png").content == char_bytes
    assert media_env.client.get("/api/v1/files/demo/products/refs/Cup_1.png").content == prod_png
    assert media_env.client.get("/api/v1/files/demo/products/refs/Cup_2.jpg").content == prod_jpg

    assert media_env.evict_all_cache() == 3
    assert (
        media_env.client.post(
            "/api/v1/projects/demo/characters", json={"name": "Clara", "description": "Guest"}
        ).status_code
        == 200
    )
    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/character_ref?name=Clara",
            files={"file": ("clara.png", _img_bytes("PNG", (55, 66, 77)), "image/png")},
        ).status_code
        == 200
    )
    assert media_env.evict_all_cache() >= 1
    assert not (media_env.project_dir / "characters/refs/Alicia.png").exists()
    alicia_loc = get_unversioned_media_locator(media_env.project_dir, "characters/refs/Alicia.png")
    assert alicia_loc is not None
    assert media_env.client.delete("/api/v1/projects/demo/characters/Alicia").status_code == 200
    from lib.material.project_media import restore_unversioned_media_locator

    restore_unversioned_media_locator(media_env.project_dir, "characters/refs/Alicia.png", alicia_loc)
    collision = media_env.client.post("/api/v1/projects/demo/characters/Clara/rename", json={"new_name": "Alicia"})
    assert collision.status_code == 409


def test_evicted_remote_end_frame_trash_restore_and_empty_releases_object(media_env: _Env) -> None:
    """无本地缓存时删除远端尾帧正常进回收站、恢复零下载且可读、清空回收站后自动释放远端对象。"""
    media_env.enable_object_storage()
    raw = _img_bytes("PNG", (240, 120, 30))
    resp = media_env.client.post(
        "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
        files={"file": ("ef.png", raw, "image/png")},
    )
    assert resp.status_code == 200
    rel = resp.json()["end_frame_image"]
    expected_bytes = (media_env.project_dir / rel).read_bytes()
    locator = get_unversioned_media_locator(media_env.project_dir, rel)
    assert locator is not None
    assert locator.stored is not None
    obj_key = locator.stored.key

    assert media_env.evict_all_cache() == 1
    assert not (media_env.project_dir / rel).exists()

    del_resp = media_env.client.delete("/api/v1/projects/demo/shots/E1S01/end-frame?script_file=episode_1.json")
    assert del_resp.status_code == 200, del_resp.text
    assert get_unversioned_media_locator(media_env.project_dir, rel) is None

    records = media_env.client.get("/api/v1/projects/demo/trash").json()["records"]
    assert len(records) == 1
    record = records[0]
    assert record["object"]["kind"] == "end_frame"
    assert rel in record["files"]
    assert len(record["media_locators"]) == 1
    assert record["media_locators"][0]["content_version_id"] == locator.content_id

    assert (
        media_env.run(retain_formal_objects(media_env.pm.projects_dir, session_factory=media_env.session_factory)) == 0
    )
    assert (OLD_BUCKET, obj_key) in media_env.bucket.objects
    assert any(
        ref.content_version_id == locator.content_id and ref.state == REF_TRASHED for ref in media_env.formal_refs()
    )

    gets_before = media_env.bucket.get_calls()
    restore_resp = media_env.client.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")
    assert restore_resp.status_code == 200, restore_resp.text
    assert media_env.bucket.get_calls() == gets_before
    restored_loc = get_unversioned_media_locator(media_env.project_dir, rel)
    assert restored_loc is not None
    assert restored_loc.stored == locator.stored
    assert media_env.pm.load_script("demo", "episode_1.json")["segments"][0]["end_frame_image"] == rel
    assert media_env.client.get(f"/api/v1/files/demo/{rel}").content == expected_bytes

    assert (
        media_env.client.delete("/api/v1/projects/demo/shots/E1S01/end-frame?script_file=episode_1.json").status_code
        == 200
    )
    empty_resp = media_env.client.delete("/api/v1/projects/demo/trash")
    assert empty_resp.status_code == 200
    assert (OLD_BUCKET, obj_key) not in media_env.bucket.objects


def test_whole_asset_delete_restore_and_purge_preserves_and_releases_evicted_remote_originals(media_env: _Env) -> None:
    """整资产删除（含清缓存的远端角色原图与多张商品原图）进回收站保留引用，恢复后可读，清空回收站释放远端对象。"""
    media_env.enable_object_storage()
    char_bytes = _img_bytes("PNG", (55, 66, 77))
    prod_bytes = _img_bytes("WEBP", (88, 99, 111))

    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/character_ref?name=Alice",
            files={"file": ("a.png", char_bytes, "image/png")},
        ).status_code
        == 200
    )
    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/product_ref?name=Mug",
            files={"file": ("m.webp", prod_bytes, "image/webp")},
        ).status_code
        == 200
    )
    char_loc = get_unversioned_media_locator(media_env.project_dir, "characters/refs/Alice.png")
    prod_loc = get_unversioned_media_locator(media_env.project_dir, "products/refs/Mug_1.webp")
    assert char_loc
    assert char_loc.stored
    assert prod_loc
    assert prod_loc.stored

    assert media_env.evict_all_cache() == 2

    assert media_env.client.delete("/api/v1/projects/demo/characters/Alice").status_code == 200
    assert media_env.client.delete("/api/v1/projects/demo/products/Mug").status_code == 200
    assert get_unversioned_media_locator(media_env.project_dir, "characters/refs/Alice.png") is None
    assert get_unversioned_media_locator(media_env.project_dir, "products/refs/Mug_1.webp") is None

    assert (
        media_env.run(retain_formal_objects(media_env.pm.projects_dir, session_factory=media_env.session_factory)) == 0
    )
    assert (OLD_BUCKET, char_loc.stored.key) in media_env.bucket.objects
    assert (OLD_BUCKET, prod_loc.stored.key) in media_env.bucket.objects

    records = media_env.client.get("/api/v1/projects/demo/trash").json()["records"]
    assert len(records) == 2
    for rec in records:
        assert media_env.client.post(f"/api/v1/projects/demo/trash/{rec['id']}/restore").status_code == 200

    assert media_env.client.get("/api/v1/files/demo/characters/refs/Alice.png").content == char_bytes
    assert media_env.client.get("/api/v1/files/demo/products/refs/Mug_1.webp").content == prod_bytes

    assert media_env.client.delete("/api/v1/projects/demo/characters/Alice").status_code == 200
    assert media_env.client.delete("/api/v1/projects/demo/products/Mug").status_code == 200
    assert media_env.client.delete("/api/v1/projects/demo/trash").status_code == 200
    assert (OLD_BUCKET, char_loc.stored.key) not in media_env.bucket.objects
    assert (OLD_BUCKET, prod_loc.stored.key) not in media_env.bucket.objects


@pytest.mark.asyncio
async def test_slow_style_analysis_does_not_overwrite_newer_template_selection(
    media_env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """慢风格分析在独立临时副本执行；分析期间用户切回风格模板，慢请求提交复核返回 409 且零远端上传。"""
    media_env.enable_object_storage()
    started = asyncio.Event()
    resume = asyncio.Event()

    async def slow_generate(request: Any, *, project_name: str):
        assert await asyncio.to_thread(request.images[0].path.is_file)
        assert not await asyncio.to_thread((media_env.project_dir / "style_reference.png").exists)
        started.set()
        await resume.wait()
        return SimpleNamespace(text="slow analyzed style")

    async def create(*args: Any, **kwargs: Any):
        return SimpleNamespace(generate=slow_generate)

    use_text_generator(monkeypatch, create)
    puts_before = len(media_env.bucket.put_calls())
    slow_task = asyncio.create_task(
        files.upload_style_image(
            "demo",
            _,
            UploadFile(io.BytesIO(_img_bytes("PNG", (250, 10, 10))), filename="slow.png"),
        )
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=10)

        assert not (media_env.project_dir / "style_reference.png").exists()
        template_id = list_template_ids()[0]
        patch_resp = await projects.update_project(
            "demo",
            projects.UpdateProjectRequest(style_template_id=template_id),
            _,
        )
        assert patch_resp["success"] is True

        resume.set()
        with pytest.raises(HTTPException) as exc_info:
            await slow_task
    finally:
        resume.set()
        await asyncio.gather(slow_task, return_exceptions=True)
    assert exc_info.value.status_code == 409

    saved = media_env.pm.load_project("demo")
    assert saved.get("style_template_id") == template_id
    assert "style_image" not in saved
    assert not (media_env.project_dir / "style_reference.png").exists()
    assert get_unversioned_media_locator(media_env.project_dir, "style_reference.png") is None
    assert len(media_env.bucket.put_calls()) == puts_before


def test_clearing_or_replacing_character_ref_pointing_to_sheet_preserves_active_sheet(media_env: _Env) -> None:
    """角色 reference_image 指向当前正式角色图时，清除或重新上传原图绝不删除仍在使用的角色图。"""
    sheet_bytes = _img_bytes("PNG", (30, 140, 210))
    ref_bytes = _img_bytes("PNG", (210, 140, 30))

    sheet_upload = media_env.client.post(
        "/api/v1/projects/demo/upload/character?name=Alice",
        files={"file": ("alice_sheet.png", sheet_bytes, "image/png")},
    )
    assert sheet_upload.status_code == 200, sheet_upload.text
    sheet_path = media_env.project_dir / "characters/Alice.png"
    assert sheet_path.is_file()

    def _point_ref_to_sheet(project: dict[str, Any]) -> None:
        project["characters"]["Alice"]["reference_image"] = "characters/Alice.png"

    media_env.pm.update_project("demo", _point_ref_to_sheet)

    clear_resp = media_env.client.patch(
        "/api/v1/projects/demo/characters/Alice",
        json={"reference_image": ""},
    )
    assert clear_resp.status_code == 200, clear_resp.text
    assert media_env.pm.load_project("demo")["characters"]["Alice"]["reference_image"] == ""
    assert sheet_path.is_file()
    assert sheet_path.read_bytes() == sheet_bytes

    media_env.pm.update_project("demo", _point_ref_to_sheet)
    replace_resp = media_env.client.post(
        "/api/v1/projects/demo/upload/character_ref?name=Alice",
        files={"file": ("alice_new_ref.png", ref_bytes, "image/png")},
    )
    assert replace_resp.status_code == 200, replace_resp.text
    assert sheet_path.is_file()
    assert sheet_path.read_bytes() == sheet_bytes
    assert (media_env.project_dir / "characters/refs/Alice.png").is_file()


def test_degraded_trash_restore_preserves_evicted_remote_media_when_snapshot_migration_fails(
    media_env: _Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """结构快照迁移在写回 staged media_locator 前失败降级时，仍保留并恢复缓存已清的远端无版本图片。"""
    media_env.enable_object_storage()
    ef_bytes = _img_bytes("PNG", (90, 200, 120))
    assert (
        media_env.client.post(
            "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
            files={"file": ("ef.png", ef_bytes, "image/png")},
        ).status_code
        == 200
    )
    expected_bytes = (media_env.project_dir / "end_frames/scene_E1S01.png").read_bytes()
    assert media_env.evict_all_cache() == 1

    assert (
        media_env.client.delete("/api/v1/projects/demo/shots/E1S01/end-frame?script_file=episode_1.json").status_code
        == 200
    )
    records = media_env.client.get("/api/v1/projects/demo/trash").json()["records"]
    assert len(records) == 1
    record_id = records[0]["id"]

    from lib.project import project_trash, trash_restore

    snapshot_dir = project_trash.trash_dir(media_env.project_dir) / record_id / project_trash.SNAPSHOT_DIRNAME
    (snapshot_dir / "scripts" / "episode_1.json").write_text('{"episode": 1, "segments": [', encoding="utf-8")

    def _fail_snapshot_migration(*_args, **_kwargs):
        raise ValueError("corrupted snapshot script")

    monkeypatch.setattr(trash_restore, "migrate_project_dir", _fail_snapshot_migration)

    restore_resp = media_env.client.post(f"/api/v1/projects/demo/trash/{record_id}/restore")
    assert restore_resp.status_code == 200, restore_resp.text
    body = restore_resp.json()
    assert body["degraded"] is True
    assert any(item["path"] == "end_frames/scene_E1S01.png" for item in body["restored"])
    restored_loc = get_unversioned_media_locator(media_env.project_dir, "end_frames/scene_E1S01.png")
    assert restored_loc is not None
    assert restored_loc.stored is not None

    preview = media_env.client.get("/api/v1/files/demo/end_frames/scene_E1S01.png")
    assert preview.status_code == 200
    assert preview.content == expected_bytes


def test_brand_new_project_rolls_back_media_locator_on_compound_write_failure(tmp_path: Path) -> None:
    """全新尚无 history.sqlite3 的项目经 ensure_project_media_store 进入复合事务后，失败可完整回滚 media_locator。"""
    from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
    from lib.material.project_media import commit_unversioned_media_bytes, ensure_project_media_store

    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("fresh")
    pm.create_project_metadata("fresh", "Fresh", "Anime", "narration")
    pm.add_product("fresh", "Mug", "Ceramic mug")
    project_dir = pm.get_project_path("fresh")
    history_db = project_dir / "versions" / "history.sqlite3"
    if history_db.exists():
        history_db.unlink()
    assert not history_db.exists()

    ensure_project_media_store(project_dir)
    img = _img_bytes("PNG", (50, 120, 220))
    rel = "products/refs/Mug_1.png"

    def _failing_compound_write() -> None:
        with formal_write_transaction(project_dir / ProjectManager.PROJECT_FILE, project_dir / rel):
            commit_unversioned_media_bytes(project_dir, rel, img, extension=".png")
            assert get_unversioned_media_locator(project_dir, rel) is not None
            raise RuntimeError("boom")

    with project_metadata_lock(project_dir):
        with pytest.raises(RuntimeError, match="boom"):
            _failing_compound_write()
        assert not (project_dir / rel).exists()
        assert get_unversioned_media_locator(project_dir, rel) is None

    assert not (project_dir / rel).exists()
    assert get_unversioned_media_locator(project_dir, rel) is None


def test_style_cleanup_failure_preserves_pending_upload(media_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    png = _img_bytes("PNG", (1, 2, 3))
    response = media_env.client.post(
        "/api/v1/projects/demo/style-image", files={"file": ("style.png", png, "image/png")}
    )
    assert response.status_code == 200
    rel = response.json()["style_image"]
    marker = media_env.project_dir / files.STYLE_UPLOAD_MARKER
    marker.write_text("pending-upload")
    project = media_env.project_dir / "project.json"
    before = project.read_bytes()
    locator = get_unversioned_media_locator(media_env.project_dir, rel)
    unlink = Path.unlink

    cleanup_hit = False

    def fail_cleanup(path: Path, *args, **kwargs):
        nonlocal cleanup_hit
        if path == media_env.project_dir / rel:
            cleanup_hit = True
            raise PermissionError("style cleanup failed")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_cleanup)
    assert media_env.client.patch("/api/v1/projects/demo", json={"clear_style_image": True}).status_code == 500
    assert cleanup_hit
    assert project.read_bytes() == before
    assert get_unversioned_media_locator(media_env.project_dir, rel) == locator
    assert marker.read_text() == "pending-upload"


@pytest.mark.parametrize("existing_image", [False, True])
def test_style_marker_removal_failure_rolls_back_clear(
    media_env: _Env, monkeypatch: pytest.MonkeyPatch, existing_image: bool
) -> None:
    png = _img_bytes("PNG", (1, 2, 3))
    rel = None
    locator = None
    if existing_image:
        response = media_env.client.post(
            "/api/v1/projects/demo/style-image", files={"file": ("style.png", png, "image/png")}
        )
        assert response.status_code == 200
        rel = response.json()["style_image"]
        locator = get_unversioned_media_locator(media_env.project_dir, rel)
        assert locator is not None

    marker = media_env.project_dir / files.STYLE_UPLOAD_MARKER
    marker.write_text("pending-upload")
    project = media_env.project_dir / "project.json"
    before = project.read_bytes()
    unlink = Path.unlink

    marker_hit_after_cleanup = False

    def fail_marker_removal(path: Path, *args, **kwargs):
        nonlocal marker_hit_after_cleanup
        if path == marker:
            marker_hit_after_cleanup = rel is None or not (media_env.project_dir / rel).exists()
            raise PermissionError("marker removal failed")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_marker_removal)
    response = media_env.client.patch("/api/v1/projects/demo", json={"clear_style_image": True, "title": "Changed"})
    assert response.status_code == 500
    assert marker_hit_after_cleanup
    assert marker.read_text() == "pending-upload"
    assert project.read_bytes() == before
    if rel is not None:
        assert (media_env.project_dir / rel).read_bytes() == png
        assert get_unversioned_media_locator(media_env.project_dir, rel) == locator


def _before_end_frame_project_lock(
    monkeypatch: pytest.MonkeyPatch, project_dir: Path, action: Callable[[], None]
) -> None:
    """在剧本锁已获取、正式项目锁尚未获取时运行一次独立的媒体操作。"""
    script_lock = project_dir / "scripts/.episode_1.json.lock"
    project_lock = project_dir / ".project.json.lock"
    acquire = portalocker.Lock.acquire
    script_locked = False

    def acquire_with_media_operation(lock, *args, **kwargs):
        nonlocal script_locked
        path = Path(lock.filename)
        if script_locked and path == project_lock:
            script_locked = False
            action()
        handle = acquire(lock, *args, **kwargs)
        if path == script_lock:
            script_locked = True
        return handle

    monkeypatch.setattr(portalocker.Lock, "acquire", acquire_with_media_operation)


def test_failed_end_frame_replacement_preserves_promoted_file(media_env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    connection_id = media_env.enable_object_storage()
    url = "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json"
    png = _img_bytes("PNG", (1, 2, 3))
    response = media_env.client.post(url, files={"file": ("old.png", png, "image/png")})
    assert response.status_code == 200
    rel = response.json()["end_frame_image"]
    target = media_env.project_dir / rel
    assert media_env.evict_all_cache() == 1
    assert not target.exists()
    holder = ActiveProjectsHolder(media_env.pm.layout)
    (item,) = media_env.run(holder.enumerate_remote_items(connection_id, OLD_BUCKET))

    attempted = []

    def fail_write(path: Path, script: dict) -> None:
        attempted.append(path)
        raise OSError("script write failed")

    manager = ProjectManager(media_env.pm.layout.root, script_writer=fail_write)

    def promote() -> None:
        assert media_env.run(holder.promote_item(item, png)).promoted

    _before_end_frame_project_lock(monkeypatch, media_env.project_dir, promote)
    use_project_manager(monkeypatch, manager)
    failed = media_env.client.post(url, files={"file": ("new.png", _img_bytes("PNG", (4, 5, 6)), "image/png")})
    assert failed.status_code == 500
    assert attempted == [media_env.project_dir / "scripts/episode_1.json"]
    locator = get_unversioned_media_locator(media_env.project_dir, rel)
    assert locator is not None
    assert locator.stored is None
    assert target.read_bytes() == png
    assert manager.load_script("demo", "episode_1.json")["segments"][0]["end_frame_image"] == rel


@pytest.mark.parametrize("evict", [False, True])
def test_trash_original_promotion_retry_counts_file_once(media_env: _Env, monkeypatch, evict: bool) -> None:
    conn = media_env.enable_object_storage()
    payload = _img_bytes("PNG", (1, 2, 3))
    client = media_env.client
    upload = client.post("/api/v1/projects/demo/upload/product_ref?name=Mug", files={"file": ("ref.png", payload)})
    assert upload.is_success
    if evict:
        media_env.evict_all_cache()
    assert client.delete("/api/v1/projects/demo/products/Mug").is_success
    (entry,) = client.get("/api/v1/projects/demo/trash").json()["records"]
    holder = ActiveProjectsHolder(media_env.pm.layout)
    (item,) = media_env.run(holder.enumerate_remote_items(conn, OLD_BUCKET))
    (target,) = item.local_paths
    assert target.is_file() != evict
    replace = os.replace

    def fail_record_write(src, dst, **kwargs):
        if Path(dst).name == "record.json":
            raise OSError("failed record update")
        return replace(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        intercept_file_replace(patch, fail_record_write)
        with pytest.raises(OSError, match="failed record update"):
            media_env.run(holder.promote_item(item, payload))
    assert target.read_bytes() == payload
    assert media_env.run(holder.promote_item(item, payload)).promoted
    (after,) = client.get("/api/v1/projects/demo/trash").json()["records"]
    assert after["size"] == entry["size"] + (len(payload) if evict else 0)
    assert not media_env.run(holder.enumerate_remote_items(conn, OLD_BUCKET))


def test_work_file_digest_waits_for_locator_move(media_env: _Env, monkeypatch) -> None:
    media_env.enable_object_storage()
    rel = "products/refs/Mug_1.png"
    data = _img_bytes("PNG", (1, 2, 3))
    root = media_env.project_dir
    media_env.run(save_unversioned_media("demo", root, rel, data))
    reached_lock = Event()
    acquire = portalocker.Lock.acquire

    def observe_acquire(lock, *args, **kwargs):
        if Path(lock.filename) == root / ".project.json.lock":
            reached_lock.set()
        return acquire(lock, *args, **kwargs)

    with ThreadPoolExecutor(max_workers=1) as pool:
        store = SQLiteHistory(root)
        destination = "products/refs/Renamed_1.png"
        with project_metadata_lock(root):
            original = store.delete_media_locator(rel)
            assert original is not None
            monkeypatch.setattr(portalocker.Lock, "acquire", observe_acquire)
            reader = pool.submit(remote_work_file_digests, root)
            reader.add_done_callback(lambda _: reached_lock.set())
            assert reached_lock.wait(5)
            store.put_media_locator(
                destination,
                digest=original.digest,
                extension=original.extension,
                stored=original.stored,
                content_id=original.content_id,
            )
        index = reader.result(timeout=5)
        assert rel not in index
        assert index[destination] == hashlib.sha256(data).hexdigest()


def test_product_original_hint_follows_journal_settlement(media_env: _Env) -> None:
    root = media_env.project_dir
    db_path = SQLiteHistory(root).path
    events = []
    unregister = register_project_change_listener(lambda *args: events.append(args))
    payload = _img_bytes("PNG", (1, 2, 3))
    url = "/api/v1/projects/demo/upload/product_ref?name=Mug"
    try:
        with closing(sqlite3.connect(db_path)) as db:
            db.execute(
                "CREATE TRIGGER fail_settlement BEFORE DELETE ON undo_file "
                "WHEN EXISTS (SELECT 1 FROM media_locator) BEGIN SELECT RAISE(ABORT, 'settlement'); END"
            )
            with pytest.raises(sqlite3.IntegrityError, match="settlement"):
                TestClient(media_env.client.app, raise_server_exceptions=True).post(
                    url, files={"file": ("ref.png", payload)}
                )
            assert events == []
            first_ref = "products/refs/Mug_1.png"
            db.execute("DROP TRIGGER fail_settlement")
        with project_metadata_lock(root):
            assert not media_env.pm.load_project("demo")["products"]["Mug"].get("reference_images")
        assert not (root / first_ref).exists()
        assert get_unversioned_media_locator(root, first_ref) is None
        response = media_env.client.post(url, files={"file": ("ref.png", payload)})
        assert response.is_success, response.text
        assert response.json()["path"] == first_ref
        assert events == [("demo", "webui", ("project.json",))]
    finally:
        unregister()
