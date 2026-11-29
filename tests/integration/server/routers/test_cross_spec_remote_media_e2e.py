"""跨三份 Spec（#4204 对象存储收敛 + #4205 外部 URL 传图 + #4206 无版本远端图片）端到端联合集成测试（Issue #4217）。

全链路采用真实 FastAPI 路由、SQLite 数据库、正式提交、工作缓存清理、内置视频通道 URL 传图执行冻结、
项目回收站与对象存储收敛编排，仅在 S3 SDK 与模型供应商的 HTTP 传输层替换网络边界。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
from collections.abc import Generator
from pathlib import Path
from threading import Event
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.external_image_inputs import external_image_lease_context
from lib.backends.video_backends.kling import KlingVideoBackend
from lib.config.service import ConfigService
from lib.db import get_async_session
from lib.db.models.external_image_lease import ExternalImageLease
from lib.db.models.object_storage import FormalObjectRef
from lib.material.external_image_supply import resolve_frozen_image_source_for_path
from lib.material.formal_objects import TASK_HOLDER_PREFIX
from lib.material.project_media import get_unversioned_media_locator
from lib.project.project_manager import ProjectManager
from server.auth import CurrentUserInfo, get_current_user
from server.error_handlers import register_error_handlers
from server.routers import (
    end_frames,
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
    use_projects_session_factory,
)
from tests.http_capture import capture_http, only_request, request_json

BUCKET = "cross-spec-bucket"
S3_CONN = {
    "kind": "s3",
    "region": "cn-beijing",
    "endpoint": "https://tos-s3-cn-beijing.volces.com",
    "bucket": BUCKET,
    "addressing_style": "virtual",
    "access_key_id": "TEST-CROSS-AK-0001",
    "secret_access_key": "TEST-CROSS-SK-0001",
}


class _CrossSpecS3:
    def __init__(self) -> None:
        self.download_started = Event()
        self.allow_download = Event()
        self.allow_download.set()
        self.issued_urls: set[str] = set()
        self.objects: dict[tuple[str, str], bytes] = {}
        self.calls: list[tuple[str, str, str]] = []

    def head_bucket(self, *, Bucket: str):
        self.calls.append(("head_bucket", Bucket, ""))
        return {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
        self.calls.append(("put", Bucket, Key))
        self.objects[(Bucket, Key)] = Body
        return {"ETag": '"etag"'}

    def head_object(self, *, Bucket: str, Key: str):
        self.calls.append(("head", Bucket, Key))
        if (Bucket, Key) not in self.objects:
            raise s3_client_error(404, "NoSuchKey")
        return {"ContentLength": len(self.objects[(Bucket, Key)]), "ETag": '"etag"'}

    def get_object(self, *, Bucket: str, Key: str):
        self.calls.append(("get", Bucket, Key))
        self.download_started.set()
        assert self.allow_download.wait(timeout=10), "relocation download was not released"
        if (Bucket, Key) not in self.objects:
            raise s3_client_error(404, "NoSuchKey")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def delete_object(self, *, Bucket: str, Key: str):
        self.calls.append(("delete", Bucket, Key))
        self.objects.pop((Bucket, Key), None)
        return {}

    def generate_presigned_url(self, _client_method: str, *, Params: dict[str, Any], ExpiresIn: int) -> str:
        bucket, key = Params["Bucket"], Params["Key"]
        self.calls.append(("presign", bucket, key))
        url = f"https://{bucket}.s3.example/{key}?X-Amz-Expires={ExpiresIn}&X-Amz-Signature=test-signature"
        self.issued_urls.add(url)
        return url


def _img_bytes(fmt: str, color: tuple[int, int, int], size: tuple[int, int] = (32, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


@pytest.fixture
def cross_spec_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_engine: AsyncEngine,
) -> Generator[tuple[TestClient, ProjectManager, _CrossSpecS3, async_sessionmaker[AsyncSession]]]:
    sessions = async_sessionmaker(db_engine, expire_on_commit=False)
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.add_character("demo", "Alice", "Heroine")
    pm.add_product("demo", "Phone", "Flagship")
    pm.save_script(
        "demo",
        {
            "episode": 1,
            "title": "Episode 1",
            "segments": [
                {
                    "segment_id": "E1S01",
                    "novel_text": "opening scene",
                    "duration_seconds": 5,
                    "image_prompt": "neon alley",
                    "video_prompt": "slow push",
                    "characters_in_segment": ["Alice"],
                    "scenes": [],
                    "props": [],
                    "generated_assets": {},
                }
            ],
        },
        "episode_1.json",
    )

    s3 = _CrossSpecS3()
    with monkeypatch.context() as patch:
        use_project_manager(patch, pm)
        bind_session_factory(patch, sessions)
        patch.setattr("lib.db.engine.async_session_factory", sessions)
        use_projects_session_factory(patch, sessions)
        use_object_storage_sdk(patch, lambda _cfg: s3)

        app = FastAPI()

        async def _session():
            async with sessions() as session:
                yield session

        app.dependency_overrides[get_async_session] = _session
        app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="tester", role="admin")
        for router in (
            files.router,
            object_storage.router,
            projects.router,
            products.router,
            end_frames.router,
            project_trash.router,
            shot_uploads.router,
        ):
            app.include_router(router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        app.include_router(files.public_router, prefix="/api/v1")
        register_error_handlers(app)

        with TestClient(app) as client:
            yield client, pm, s3, sessions


async def test_cross_spec_remote_end_frame_url_generation_trash_and_convergence_to_local(
    cross_spec_env: tuple[TestClient, ProjectManager, _CrossSpecS3, async_sessionmaker[AsyncSession]],
):
    """Spec #4204 + #4205 + #4206 端到端联合验收：
    远端上传尾帧与原图 → 清本地工作缓存 → URL 传图视频生成冻结（零 GET/PUT 直签、无 Cookie 拉取一致字节）
    → 在途期间删除尾帧进回收站 → 在途取图与切桶收敛回本地协同 → 从回收站恢复尾帧后本地可读且字节完好。
    """
    api, pm, s3, sessions = cross_spec_env
    project_dir = pm.get_project_path("demo")

    assert api.put("/api/v1/object-storage/connection", json=S3_CONN).is_success
    assert api.put("/api/v1/object-storage/new-image-target", json={"target": "object_storage"}).is_success

    start_frame_bytes = _img_bytes("PNG", (20, 80, 220))
    end_frame_bytes = _img_bytes("PNG", (220, 40, 40))
    char_ref_bytes = _img_bytes("PNG", (40, 200, 60))
    prod_ref_bytes = _img_bytes("JPEG", (220, 180, 20))
    style_bytes = _img_bytes("PNG", (140, 40, 220))

    assert api.post(
        "/api/v1/projects/demo/shots/E1S01/upload/storyboard?script_file=episode_1.json",
        files={"file": ("start.png", start_frame_bytes, "image/png")},
    ).is_success
    r_ef = api.post(
        "/api/v1/projects/demo/shots/E1S01/end-frame/upload?script_file=episode_1.json",
        files={"file": ("end.png", end_frame_bytes, "image/png")},
    )
    assert r_ef.status_code == 200, r_ef.text
    r_cr = api.post(
        "/api/v1/projects/demo/upload/character_ref?name=Alice",
        files={"file": ("alice_ref.png", char_ref_bytes, "image/png")},
    )
    assert r_cr.status_code == 200, r_cr.text
    r_pr = api.post(
        "/api/v1/projects/demo/upload/product_ref?name=Phone",
        files={"file": ("phone_ref.jpeg", prod_ref_bytes, "image/jpeg")},
    )
    assert r_pr.status_code == 200, r_pr.text
    prod_ref_rel = r_pr.json()["path"]
    async with sessions.begin() as session:
        config = ConfigService(session)
        await config.set_provider_config("gemini-aistudio", "api_key", "test-gemini-key")
        await config.set_setting("default_text_backend", "gemini-aistudio/gemini-3-flash-preview")

    style_description = "cinematic neon style"
    candidate = {"content": {"parts": [{"text": style_description}]}, "finishReason": "STOP"}
    with capture_http() as router:
        analyze = router.post(path__regex="gemini-3-flash-preview:streamGenerateContent$").respond(
            200,
            headers={"Content-Type": "text/event-stream"},
            content="data: " + json.dumps({"candidates": [candidate]}) + "\n\n",
        )
        r_st = api.post(
            "/api/v1/projects/demo/style-image",
            files={"file": ("style.png", style_bytes, "image/png")},
        )
        assert r_st.status_code == 200, r_st.text
        assert r_st.json()["style_description"] == style_description
        parts = request_json(only_request(analyze))["contents"][0]["parts"]
        (image,) = [part["inlineData"] for part in parts if "inlineData" in part]
        assert image["mime_type"] == "image/png"
        assert base64.urlsafe_b64decode(image["data"]) == style_bytes

    cleanup = api.post("/api/v1/object-storage/work-cache/cleanup", json={})
    assert cleanup.status_code == 200, cleanup.text
    assert cleanup.json()["removed"] >= 5

    start_path = project_dir / "storyboards" / "scene_E1S01.png"
    end_path = project_dir / "end_frames" / "scene_E1S01.png"
    char_ref_path = project_dir / "characters" / "refs" / "Alice.png"
    prod_ref_path = project_dir / prod_ref_rel
    style_path = project_dir / "style_reference.png"
    for evicted in (start_path, end_path, char_ref_path, prod_ref_path, style_path):
        assert not evicted.exists()

    s3.calls.clear()

    char_frozen = await resolve_frozen_image_source_for_path(char_ref_path, session_factory=sessions)
    prod_frozen = await resolve_frozen_image_source_for_path(prod_ref_path, session_factory=sessions)
    assert char_frozen.formal_locator is not None
    assert prod_frozen.formal_locator is not None
    assert [op for op, _b, _k in s3.calls if op in ("get", "put")] == []

    submitted_event = asyncio.Event()
    allow_finish_event = asyncio.Event()
    captured_payload: dict[str, Any] = {}

    def _serve_presigned(request: httpx.Request) -> httpx.Response:
        assert "cookie" not in request.headers
        assert "authorization" not in request.headers
        if str(request.url) not in s3.issued_urls:
            return httpx.Response(403)
        key = request.url.path.lstrip("/")
        data = s3.objects.get((BUCKET, key))
        if data is None:
            return httpx.Response(404)
        return httpx.Response(200, content=data)

    async def _poll_video(_request: httpx.Request) -> httpx.Response:
        await allow_finish_event.wait()
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "task_status": "succeed",
                    "task_result": {"videos": [{"url": "https://kling.test/out.mp4", "duration": "5"}]},
                },
            },
        )

    def _submit_video(request: httpx.Request) -> httpx.Response:
        captured_payload.update(json.loads(request.content))
        submitted_event.set()
        return httpx.Response(200, json={"code": 0, "data": {"task_id": "kling-cross-1"}})

    with capture_http() as router:
        router.post("https://kling.test/v1/videos/image2video").mock(side_effect=_submit_video)
        router.get("https://kling.test/v1/videos/image2video/kling-cross-1").mock(side_effect=_poll_video)
        router.get("https://kling.test/out.mp4").mock(return_value=httpx.Response(200, content=b"fake-mp4"))
        router.get(url__regex=rf"^https://{BUCKET}\.s3\.example/.*").mock(side_effect=_serve_presigned)

        backend = KlingVideoBackend(
            access_key="ak",
            secret_key="sk",
            base_url="https://kling.test/v1",
        ).with_prefer_image_url(True)

        async def _run_video_generation():
            with external_image_lease_context(
                holder_kind="task",
                holder_id="cross-spec-video-1",
                session_factory=sessions,
                data_root=pm.data_root,
            ):
                return await backend.generate(
                    VideoGenerationRequest(
                        prompt="slow push",
                        output_path=project_dir / "videos" / "scene_E1S01.mp4",
                        start_image=start_path,
                        end_image=end_path,
                        resolution="1080p",
                    )
                )

        gen_task = asyncio.create_task(_run_video_generation())

        try:
            await asyncio.wait_for(submitted_event.wait(), timeout=5.0)

            end_url = captured_payload["image_tail"]
            start_url = captured_payload["image"]
            assert start_url in s3.issued_urls
            assert end_url in s3.issued_urls
            assert [op for op, _b, _k in s3.calls if op in ("get", "put")] == []

            async with httpx.AsyncClient() as anon_client:
                for url in (start_url, end_url):
                    unsigned = httpx.URL(url).copy_with(query=None)
                    assert (await anon_client.get(unsigned)).status_code == 403
                fetched_end = await anon_client.get(end_url)
                assert fetched_end.status_code == 200
                assert hashlib.sha256(fetched_end.content).hexdigest() == hashlib.sha256(end_frame_bytes).hexdigest()

            del_ef = api.delete("/api/v1/projects/demo/shots/E1S01/end-frame?script_file=episode_1.json")
            assert del_ef.status_code == 200, del_ef.text
            trash_items = api.get("/api/v1/projects/demo/trash").json()["records"]
            assert len(trash_items) == 1
            trash_record_id = trash_items[0]["id"]
            assert get_unversioned_media_locator(project_dir, "end_frames/scene_E1S01.png") is None

            async with sessions() as session:
                task_refs = list(
                    (
                        await session.execute(
                            select(FormalObjectRef).where(FormalObjectRef.project_name.startswith(TASK_HOLDER_PREFIX))
                        )
                    ).scalars()
                )
                active_leases = list(
                    (
                        await session.execute(select(ExternalImageLease).where(ExternalImageLease.state == "active"))
                    ).scalars()
                )
            assert len(task_refs) >= 2
            assert len(active_leases) >= 2

            async with httpx.AsyncClient() as anon_client:
                fetched_after_delete = await anon_client.get(end_url)
                assert fetched_after_delete.status_code == 200
                assert (
                    hashlib.sha256(fetched_after_delete.content).hexdigest()
                    == hashlib.sha256(end_frame_bytes).hexdigest()
                )

            plan_resp = api.get("/api/v1/object-storage/connection/relocation-plan")
            assert plan_resp.status_code == 200, plan_resp.text
            plan = plan_resp.json()
            assert plan["in_use_object_count"] >= 5

            s3.download_started.clear()
            s3.allow_download.clear()
            relocation = asyncio.create_task(
                asyncio.to_thread(
                    api.post,
                    "/api/v1/object-storage/connection/relocation/run",
                    json={
                        "mode": "delete",
                        "expected_connection_id": plan["connection_id"],
                        "delete_remote_objects": True,
                    },
                )
            )
            try:
                assert await asyncio.to_thread(s3.download_started.wait, 5), "relocation did not start downloading"
                progress = api.get("/api/v1/object-storage/connection/relocation-status")
                assert progress.status_code == 200, progress.text
                assert progress.json()["phase"] == "converging"
                assert not gen_task.done()
                async with httpx.AsyncClient() as anon_client:
                    for url, expected in ((start_url, start_frame_bytes), (end_url, end_frame_bytes)):
                        fetched = await anon_client.get(url)
                        assert fetched.status_code == 200
                        assert fetched.content == expected
            finally:
                s3.allow_download.set()
                await asyncio.gather(relocation, return_exceptions=True)

            run_reloc = await relocation
            assert run_reloc.status_code == 200, run_reloc.text
            assert run_reloc.json()["status"] == "completed"
            assert run_reloc.json()["new_image_target"] == "local"
            assert not gen_task.done()
            async with httpx.AsyncClient() as anon_client:
                for url in (start_url, end_url):
                    assert (await anon_client.get(url)).status_code == 404

            allow_finish_event.set()
            gen_result = await asyncio.wait_for(gen_task, timeout=5.0)
        finally:
            allow_finish_event.set()
            if not gen_task.done():
                gen_task.cancel()
            await asyncio.gather(gen_task, return_exceptions=True)

        assert gen_result.video_path == project_dir / "videos" / "scene_E1S01.mp4"
        assert (project_dir / "videos" / "scene_E1S01.mp4").read_bytes() == b"fake-mp4"

    for localized_path, expected_bytes in (
        (start_path, start_frame_bytes),
        (char_ref_path, char_ref_bytes),
        (prod_ref_path, prod_ref_bytes),
        (style_path, style_bytes),
    ):
        assert localized_path.is_file()
        assert localized_path.read_bytes() == expected_bytes

    restored = api.post(f"/api/v1/projects/demo/trash/{trash_record_id}/restore")
    assert restored.status_code == 200, restored.text
    assert end_path.is_file()
    assert hashlib.sha256(end_path.read_bytes()).hexdigest() == hashlib.sha256(end_frame_bytes).hexdigest()

    preview = api.get("/api/v1/files/demo/end_frames/scene_E1S01.png")
    assert preview.status_code == 200
    assert preview.content == end_frame_bytes
