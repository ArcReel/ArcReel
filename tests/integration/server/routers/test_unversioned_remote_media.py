"""四类无版本项目图片接入对象存储、逻辑占用校验、清除回收、风格分析竞态与收敛闭环集成测试（Spec #4206 / Issue #4216）。

保留真实 FastAPI 路由、SQLite 数据库、正式提交、项目锁、回收站、文件视图与收敛编排，
仅在对象存储 SDK（``use_object_storage_sdk``）与风格分析文本模型（``use_text_generator``）边界替换替身。
"""

from __future__ import annotations

import asyncio
import hashlib
import io
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lib.artifacts.artifact_planner import plan_artifact_target_state
from lib.artifacts.generation_input import asset_sheet_input, project_input_observation
from lib.db import get_async_session
from lib.db.models.object_storage import FormalObject, FormalObjectRef
from lib.i18n import _
from lib.material.formal_objects import (
    REF_ACTIVE,
    REF_TRASHED,
    retain_formal_objects,
    sweep_formal_objects,
)
from lib.material.project_media import get_unversioned_media_locator, list_unversioned_media_locators
from lib.material.work_files import cleanup_work_cache
from lib.project.data_validator import DataValidator
from lib.project.project_manager import ProjectManager
from lib.prompts.style_templates import list_template_ids
from lib.script.reference_video.execution_checkpoint import ProviderMediaInput, stage_provider_media_for_task
from lib.script.storyboard_sequence import resolve_end_frame_snapshot
from server.auth import CurrentUserInfo, get_current_user
from server.error_handlers import register_error_handlers
from server.routers import (
    characters,
    end_frames,
    file_view,
    files,
    object_storage,
    products,
    project_trash,
    projects,
    shot_uploads,
)
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import (
    bind_session_factory,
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

    app = FastAPI()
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

    client = TestClient(app)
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

    gets_before = len(media_env.bucket.get_calls(locator.stored.key))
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

    assert len(media_env.bucket.get_calls(locator.stored.key)) == gets_before

    preview_resp = media_env.client.get(f"/api/v1/files/demo/{rel}")
    assert preview_resp.status_code == 200
    assert preview_resp.content == expected_bytes
    assert len(media_env.bucket.get_calls(locator.stored.key)) == gets_before + 1

    assert media_env.evict_all_cache() >= 1
    assert not (media_env.project_dir / rel).exists()
    content_resp = media_env.client.get(f"/api/v1/projects/demo/file-view/content?path={rel}&download=true")
    assert content_resp.status_code == 200
    assert content_resp.content == expected_bytes

    if kind.startswith("end_frame"):
        assert media_env.evict_all_cache() >= 1
        assert not (media_env.project_dir / rel).exists()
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
        assert staged[0].sha256 == expected_digest
        assert (media_env.project_dir / staged[0].staged_locator).read_bytes() == expected_bytes


def test_legacy_local_unversioned_images_remain_readable_without_forced_migration(media_env: _Env) -> None:
    """开启对象存储前已存在于本地的无版本图片保持原位可读，不强制批量搬迁。"""
    legacy_png = _img_bytes("PNG", (11, 22, 33))
    resp = media_env.client.post(
        "/api/v1/projects/demo/upload/character_ref?name=Alice",
        files={"file": ("legacy.png", legacy_png, "image/png")},
    )
    assert resp.status_code == 200
    rel = resp.json()["path"]

    media_env.enable_object_storage()
    locator = get_unversioned_media_locator(media_env.project_dir, rel)
    assert locator is not None
    assert locator.stored is None
    assert not media_env.bucket.objects
    assert media_env.evict_all_cache() == 0
    assert (media_env.project_dir / rel).read_bytes() == legacy_png
    preview = media_env.client.get(f"/api/v1/files/demo/{rel}")
    assert preview.status_code == 200
    assert preview.content == legacy_png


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

    gets_before = len(media_env.bucket.get_calls(obj_key))
    restore_resp = media_env.client.post(f"/api/v1/projects/demo/trash/{record['id']}/restore")
    assert restore_resp.status_code == 200, restore_resp.text
    assert len(media_env.bucket.get_calls(obj_key)) == gets_before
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


def test_script_entry_delete_and_overwrite_trash_carry_evicted_remote_end_frame(media_env: _Env) -> None:
    """分镜删除与脚本覆盖的回收站记录携带无本地缓存的远端尾帧，支持恢复/下载并在清空后释放对象。"""
    media_env.enable_object_storage()
    ef_bytes = _img_bytes("PNG", (150, 40, 200))
    resp = media_env.client.post(
        "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
        files={"file": ("ef.png", ef_bytes, "image/png")},
    )
    assert resp.status_code == 200
    expected_bytes = (media_env.project_dir / "end_frames/scene_E1S01.png").read_bytes()
    locator = get_unversioned_media_locator(media_env.project_dir, "end_frames/scene_E1S01.png")
    assert locator is not None
    assert locator.stored is not None
    obj_key = locator.stored.key
    assert media_env.evict_all_cache() == 1

    script_data = media_env.pm.load_script("demo", "episode_1.json")
    script_data["segments"] = []
    media_env.pm.save_script("demo", script_data, "episode_1.json")
    records = media_env.client.get("/api/v1/projects/demo/trash").json()["records"]
    assert len(records) == 1
    assert records[0]["media_locators"][0]["path"] == "end_frames/scene_E1S01.png"
    assert get_unversioned_media_locator(media_env.project_dir, "end_frames/scene_E1S01.png") is None
    assert (
        media_env.run(retain_formal_objects(media_env.pm.projects_dir, session_factory=media_env.session_factory)) == 0
    )
    assert (OLD_BUCKET, obj_key) in media_env.bucket.objects

    restore_resp = media_env.client.post(f"/api/v1/projects/demo/trash/{records[0]['id']}/restore")
    assert restore_resp.status_code == 200, restore_resp.text
    new_id = restore_resp.json()["object"]["id"]
    new_ef_rel = f"end_frames/scene_{new_id}.png"
    assert media_env.pm.load_script("demo", "episode_1.json")["segments"][0]["end_frame_image"] == new_ef_rel
    assert media_env.client.get(f"/api/v1/files/demo/{new_ef_rel}").content == expected_bytes

    assert media_env.evict_all_cache() == 1
    replacement = {
        "episode": 1,
        "title": "Episode 1",
        "segments": [
            {
                "segment_id": "E1S03",
                "novel_text": "brand new shot",
                "duration_seconds": 5,
                "image_prompt": "sunrise",
                "video_prompt": "static",
                "characters_in_segment": ["Alice"],
                "generated_assets": {},
            }
        ],
    }
    media_env.pm.save_script("demo", replacement, "episode_1.json", new_script_version=True)
    assert get_unversioned_media_locator(media_env.project_dir, new_ef_rel) is None
    assert (
        media_env.run(retain_formal_objects(media_env.pm.projects_dir, session_factory=media_env.session_factory)) == 0
    )
    assert (OLD_BUCKET, obj_key) in media_env.bucket.objects

    overwrite_record = media_env.client.get("/api/v1/projects/demo/trash").json()["records"][0]
    dl = media_env.client.get(f"/api/v1/projects/demo/trash/{overwrite_record['id']}/files?path={new_ef_rel}")
    assert dl.status_code == 200
    assert dl.content == expected_bytes

    assert media_env.client.delete(f"/api/v1/projects/demo/trash/{overwrite_record['id']}").status_code == 200
    assert (OLD_BUCKET, obj_key) not in media_env.bucket.objects


def test_clearing_or_replacing_single_originals_and_style_image_removes_files_and_collects_objects(
    media_env: _Env,
) -> None:
    """清除/替换单张角色原图、商品原图与风格参考图（含切回风格模板）时同步删本地文件与定位并释放远端对象。"""
    media_env.enable_object_storage()
    char1 = _img_bytes("PNG", (11, 22, 33))
    char2 = _img_bytes("PNG", (44, 55, 66))
    prod1 = _img_bytes("PNG", (77, 88, 99))
    prod2 = _img_bytes("JPEG", (111, 122, 133))
    style1 = _img_bytes("PNG", (144, 155, 166))
    style2 = _img_bytes("PNG", (177, 188, 199))

    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/character_ref?name=Alice",
            files={"file": ("c1.png", char1, "image/png")},
        ).status_code
        == 200
    )
    loc_c1 = get_unversioned_media_locator(media_env.project_dir, "characters/refs/Alice.png")
    assert loc_c1
    assert loc_c1.stored

    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/character_ref?name=Alice",
            files={"file": ("c2.png", char2, "image/png")},
        ).status_code
        == 200
    )
    loc_c2 = get_unversioned_media_locator(media_env.project_dir, "characters/refs/Alice.png")
    assert loc_c2
    assert loc_c2.stored
    assert (OLD_BUCKET, loc_c1.stored.key) not in media_env.bucket.objects
    assert (OLD_BUCKET, loc_c2.stored.key) in media_env.bucket.objects

    patch_char = media_env.client.patch("/api/v1/projects/demo/characters/Alice", json={"reference_image": ""})
    assert patch_char.status_code == 200, patch_char.text
    assert not (media_env.project_dir / "characters/refs/Alice.png").exists()
    assert get_unversioned_media_locator(media_env.project_dir, "characters/refs/Alice.png") is None
    assert (OLD_BUCKET, loc_c2.stored.key) not in media_env.bucket.objects

    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/product_ref?name=Mug",
            files={"file": ("p1.png", prod1, "image/png")},
        ).status_code
        == 200
    )
    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/product_ref?name=Mug",
            files={"file": ("p2.jpg", prod2, "image/jpeg")},
        ).status_code
        == 200
    )
    loc_p1 = get_unversioned_media_locator(media_env.project_dir, "products/refs/Mug_1.png")
    loc_p2 = get_unversioned_media_locator(media_env.project_dir, "products/refs/Mug_2.jpg")
    assert loc_p1
    assert loc_p1.stored
    assert loc_p2
    assert loc_p2.stored

    patch_prod = media_env.client.patch(
        "/api/v1/projects/demo/products/Mug",
        json={"reference_images": ["products/refs/Mug_2.jpg"]},
    )
    assert patch_prod.status_code == 200, patch_prod.text
    assert not (media_env.project_dir / "products/refs/Mug_1.png").exists()
    assert get_unversioned_media_locator(media_env.project_dir, "products/refs/Mug_1.png") is None
    assert (OLD_BUCKET, loc_p1.stored.key) not in media_env.bucket.objects
    assert (OLD_BUCKET, loc_p2.stored.key) in media_env.bucket.objects

    assert (
        media_env.client.post(
            "/api/v1/projects/demo/style-image",
            files={"file": ("s1.png", style1, "image/png")},
        ).status_code
        == 200
    )
    loc_s1 = get_unversioned_media_locator(media_env.project_dir, "style_reference.png")
    assert loc_s1
    assert loc_s1.stored

    clear_resp = media_env.client.patch("/api/v1/projects/demo", json={"clear_style_image": True})
    assert clear_resp.status_code == 200, clear_resp.text
    assert not (media_env.project_dir / "style_reference.png").exists()
    assert get_unversioned_media_locator(media_env.project_dir, "style_reference.png") is None
    assert (OLD_BUCKET, loc_s1.stored.key) not in media_env.bucket.objects

    assert (
        media_env.client.post(
            "/api/v1/projects/demo/style-image",
            files={"file": ("s2.png", style2, "image/png")},
        ).status_code
        == 200
    )
    loc_s2 = get_unversioned_media_locator(media_env.project_dir, "style_reference.png")
    assert loc_s2
    assert loc_s2.stored

    template_id = list_template_ids()[0]
    switch_resp = media_env.client.patch("/api/v1/projects/demo", json={"style_template_id": template_id})
    assert switch_resp.status_code == 200, switch_resp.text
    assert not (media_env.project_dir / "style_reference.png").exists()
    assert get_unversioned_media_locator(media_env.project_dir, "style_reference.png") is None
    assert (OLD_BUCKET, loc_s2.stored.key) not in media_env.bucket.objects
    assert media_env.pm.load_project("demo")["style_template_id"] == template_id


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
    assert exc_info.value.status_code == 409

    saved = media_env.pm.load_project("demo")
    assert saved.get("style_template_id") == template_id
    assert "style_image" not in saved
    assert not (media_env.project_dir / "style_reference.png").exists()
    assert get_unversioned_media_locator(media_env.project_dir, "style_reference.png") is None
    assert len(media_env.bucket.put_calls()) == puts_before


def test_four_unversioned_media_types_and_trash_converge_to_local_on_bucket_switch(media_env: _Env) -> None:
    """4 类活跃无版本远端图片 + 回收站远端尾帧随 Stage 1 连接收敛切桶一并拉回本地转正。"""
    conn_id = media_env.enable_object_storage()
    ef_live = _img_bytes("PNG", (1, 100, 200))
    ef_trashed = _img_bytes("PNG", (2, 100, 200))
    char_ref = _img_bytes("PNG", (3, 100, 200))
    prod_ref = _img_bytes("WEBP", (4, 100, 200))
    style_ref = _img_bytes("PNG", (5, 100, 200))

    assert (
        media_env.client.post(
            "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
            files={"file": ("ef_old.png", ef_trashed, "image/png")},
        ).status_code
        == 200
    )
    trashed_expected = (media_env.project_dir / "end_frames/scene_E1S01.png").read_bytes()
    assert media_env.evict_all_cache() == 1
    assert (
        media_env.client.delete("/api/v1/projects/demo/shots/E1S01/end-frame?script_file=episode_1.json").status_code
        == 200
    )

    assert (
        media_env.client.post(
            "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
            files={"file": ("ef_live.png", ef_live, "image/png")},
        ).status_code
        == 200
    )
    live_ef_expected = (media_env.project_dir / "end_frames/scene_E1S01.png").read_bytes()
    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/character_ref?name=Alice",
            files={"file": ("char.png", char_ref, "image/png")},
        ).status_code
        == 200
    )
    assert (
        media_env.client.post(
            "/api/v1/projects/demo/upload/product_ref?name=Mug",
            files={"file": ("prod.webp", prod_ref, "image/webp")},
        ).status_code
        == 200
    )
    assert (
        media_env.client.post(
            "/api/v1/projects/demo/style-image",
            files={"file": ("style.png", style_ref, "image/png")},
        ).status_code
        == 200
    )
    assert media_env.evict_all_cache() == 4
    for rel in (
        "end_frames/scene_E1S01.png",
        "characters/refs/Alice.png",
        "products/refs/Mug_1.webp",
        "style_reference.png",
    ):
        assert not (media_env.project_dir / rel).exists()

    plan_resp = media_env.client.get("/api/v1/object-storage/connection/relocation-plan")
    assert plan_resp.status_code == 200, plan_resp.text
    plan = plan_resp.json()
    assert plan["in_use_object_count"] == 5

    run_resp = media_env.client.post(
        "/api/v1/object-storage/connection/relocation/run",
        json={
            "mode": "switch",
            "expected_connection_id": conn_id,
            "delete_remote_objects": True,
            "target": NEW_CONN,
        },
    )
    assert run_resp.status_code == 200, run_resp.text
    result = run_resp.json()
    assert result["status"] == "completed"
    assert result["downloaded_objects"] == 5

    assert list_unversioned_media_locators(media_env.project_dir, remote_only=True) == []
    assert (media_env.project_dir / "end_frames/scene_E1S01.png").read_bytes() == live_ef_expected
    assert (media_env.project_dir / "characters/refs/Alice.png").read_bytes() == char_ref
    assert (media_env.project_dir / "products/refs/Mug_1.webp").read_bytes() == prod_ref
    assert (media_env.project_dir / "style_reference.png").read_bytes() == style_ref
    assert not any(bucket == OLD_BUCKET for bucket, _ in media_env.bucket.objects)

    trash_record = media_env.client.get("/api/v1/projects/demo/trash").json()["records"][0]
    assert "storage" not in trash_record["media_locators"][0]
    restore_resp = media_env.client.post(f"/api/v1/projects/demo/trash/{trash_record['id']}/restore")
    assert restore_resp.status_code == 200, restore_resp.text
    restored_path = restore_resp.json()["object"]["path"]
    assert (media_env.project_dir / restored_path).read_bytes() == trashed_expected
