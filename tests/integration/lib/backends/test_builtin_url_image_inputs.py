"""内置高频通道 URL 传图、MiniMax H3 JSON 变体、Grok SDK、直签零回源、asset:// 优先级、压缩跳过与安全续跑集成测试。"""

from __future__ import annotations

import hashlib
import io
import json
import logging
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from arcreel_market_core.video_backend_contract import (
    VideoCapabilities,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.asset_library.bindings import AssetLibraryScope
from lib.asset_library.generation_inputs import ProviderAssetLinkUnavailableError, ReferenceImageSource, choose_in_scope
from lib.backends.external_image_inputs import (
    UrlImageInputMixin,
    external_image_lease_context,
    external_image_url_session,
)
from lib.backends.image_backends.ark import ArkImageBackend
from lib.backends.image_backends.base import (
    ImageGenerationRequest,
    ReferenceImage,
)
from lib.backends.image_backends.dashscope import DashScopeImageBackend
from lib.backends.image_backends.minimax import MiniMaxH3ImageBackend
from lib.backends.image_backends.openai_chat import OpenAIChatImageBackend
from lib.backends.image_backends.openrouter import OpenRouterImageBackend
from lib.backends.video_backends.ark import Seedance2VideoBackend
from lib.backends.video_backends.dashscope import DashScopeVideoBackend
from lib.backends.video_backends.grok import GrokMixedVideoBackend, GrokVideoBackend
from lib.backends.video_backends.kling import KlingVideoBackend
from lib.backends.video_backends.vidu import ViduVideoBackend
from lib.billing.ledger import Ledger
from lib.custom_provider.builtin_definitions import builtin_definitions
from lib.custom_provider.declarative_backend import DeclarativeVideoBackend
from lib.db import get_async_session
from lib.db.models.asset_library import AssetLibraryAccount, ProviderAssetLink
from lib.db.models.external_image_lease import ExternalImageLease
from lib.db.models.object_storage import FormalObject, FormalObjectRef
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.generation.media_generator import MediaGenerator
from lib.material.external_image_supply import (
    ExternalImageSupplyUnavailableError,
    set_public_base_url,
)
from lib.material.storage import ObjectLocator
from lib.project.project_manager import ProjectManager
from server.routers import external_image_relay
from tests.fakes import (
    bind_session_factory,
    bounded_poll_clock,
    captured_ark_clients,
    captured_grok_clients,
    s3_client_error,
    use_object_storage_sdk,
    use_project_manager,
)
from tests.http_capture import capture_http


def _solid_png(color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buf, format="PNG")
    return buf.getvalue()


PNG_BYTES = _solid_png((40, 120, 210))
PNG_SHA256 = hashlib.sha256(PNG_BYTES).hexdigest()
PNG_BYTES_2 = _solid_png((210, 90, 40))

BUCKET = "builtin-url-bucket"
PUBLIC_BASE_URL = "https://arcreel-public.example.invalid"
S3_CONN = {
    "kind": "s3",
    "region": "cn-beijing",
    "endpoint": "https://tos-s3-cn-beijing.volces.com",
    "bucket": BUCKET,
    "addressing_style": "virtual",
    "access_key_id": "TEST-S3-AK-4215",
    "secret_access_key": "TEST-S3-SECRET-4215",
}


class _MemoryBucket:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.calls: list[tuple[str, str, str]] = []

    def client(self, _config: Any) -> Any:
        store = self

        class _Client:
            def head_bucket(self, *, Bucket: str):
                store.calls.append(("head_bucket", Bucket, ""))
                return {}

            def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
                store.calls.append(("put", Bucket, Key))
                store.objects[(Bucket, Key)] = Body
                return {"ETag": "etag"}

            def get_object(self, *, Bucket: str, Key: str):
                store.calls.append(("get", Bucket, Key))
                if (Bucket, Key) not in store.objects:
                    raise s3_client_error(404, "NoSuchKey")
                return {"Body": io.BytesIO(store.objects[(Bucket, Key)])}

            def generate_presigned_url(self, _client_method: str, *, Params: dict[str, Any], ExpiresIn: int) -> str:
                b, k = Params["Bucket"], Params["Key"]
                store.calls.append(("presign", b, k))
                return f"https://{b}.s3.example/{k}?X-Amz-Signature=top-secret-sig-{ExpiresIn}&X-Amz-Credential=ak"

            def delete_object(self, *, Bucket: str, Key: str):
                store.calls.append(("delete", Bucket, Key))
                store.objects.pop((Bucket, Key), None)
                return {}

        return _Client()


@pytest.fixture
def bucket_store(monkeypatch: pytest.MonkeyPatch):
    store = _MemoryBucket()
    use_object_storage_sdk(monkeypatch, store.client)
    return store


async def _configure_s3(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        conn = await ObjectStorageConnectionRepository(session).save(**S3_CONN)
        await session.commit()
        return conn.id


def _build_unauthenticated_relay_app(session_factory: async_sessionmaker[AsyncSession]) -> FastAPI:
    app = FastAPI()

    async def _session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_async_session] = _session
    app.include_router(external_image_relay.router, prefix="/api/v1")
    return app


async def _fetch_public_relay_without_cookie(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: async_sessionmaker[AsyncSession],
    data_root: Path,
    external_url: str,
) -> httpx.Response:
    """用不带任何登录 Cookie/Token 的独立 HTTP 客户端拉取外发载荷里的单文件回源 URL。"""
    parsed = urlsplit(external_url)
    path_and_query = f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
    app = _build_unauthenticated_relay_app(session_factory)
    transport = httpx.ASGITransport(app=app)
    use_project_manager(monkeypatch, ProjectManager(data_root=data_root))
    async with httpx.AsyncClient(transport=transport, base_url="http://relay.local") as client:
        return await client.get(path_and_query)


async def _seed_formal_project_image(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
    bucket: _MemoryBucket,
    *,
    conn_id: int,
    object_key: str = "arcreel-materials/formal-shot-1.png",
    evict_local: bool = True,
) -> tuple[Path, Path]:
    project_path = tmp_path / "demo_project"
    project_path.mkdir(parents=True, exist_ok=True)
    bucket.objects[(BUCKET, object_key)] = PNG_BYTES
    locator = ObjectLocator(conn_id, BUCKET, object_key)

    async with session_factory() as session:
        formal = FormalObject(
            connection_id=conn_id,
            endpoint=S3_CONN["endpoint"],
            bucket=BUCKET,
            object_key=object_key,
            content_digest=PNG_SHA256,
            size=len(PNG_BYTES),
            state="stored",
        )
        session.add(formal)
        await session.flush()
        session.add(
            FormalObjectRef(
                object_id=formal.id,
                project_name="demo_project",
                content_version_id="cv-shot-1",
                state="active",
            )
        )
        await session.commit()

    (project_path / "project.json").write_text(json.dumps({"name": "demo_project"}), encoding="utf-8")
    versions_dir = project_path / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    (versions_dir / "versions.json").write_text(
        json.dumps(
            {
                "storyboards": {
                    "E1S01": {
                        "current_version": 1,
                        "versions": [
                            {
                                "version": 1,
                                "file": "versions/storyboards/E1S01/v1.png",
                                "content_version_id": "cv-shot-1",
                                "content_digest": PNG_SHA256,
                                "storage": locator.to_record(),
                            }
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    img_path = project_path / "versions/storyboards/E1S01/v1.png"
    if not evict_local:
        img_path.parent.mkdir(parents=True, exist_ok=True)
        img_path.write_bytes(PNG_BYTES)
    return project_path, img_path


def _write_over_8mib_png(path: Path) -> bytes:
    """构造超过 8 MiB 的合法 PNG（未压缩存储，可正常 JPEG 压缩降档）。"""
    width, height = 2200, 1500
    row = bytes((x % 256, (x * 2) % 256, (x * 3) % 256)[c] for x in range(width) for c in range(3))
    img = Image.frombytes("RGB", (width, height), row * height)
    buf = io.BytesIO()
    img.save(buf, format="PNG", compress_level=0)
    data = buf.getvalue()
    assert len(data) > 8 * 1024 * 1024
    path.write_bytes(data)
    return data


async def test_minimax_h3_json_url_variant_frozen_fetch_after_delete_and_log_redaction(
    tmp_path: Path,
    db_factory: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MiniMax H3 默认走 multipart，开启 URL 偏好后走 JSON images[].image_url；删原图后无 Cookie 独立拉取 SHA-256 一致且日志脱敏。"""
    data_root = tmp_path / "data_root"
    data_root.mkdir(parents=True, exist_ok=True)
    async with db_factory() as session:
        await set_public_base_url(session, PUBLIC_BASE_URL)
        await session.commit()

    ref_path = tmp_path / "project" / "hero.png"
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    ref_path.write_bytes(PNG_BYTES)

    default_backend = MiniMaxH3ImageBackend(api_key="mm-key", base_url="https://api.minimax.test/v1")
    default_ct: list[str] = []
    with capture_http() as router:

        def _capture_default(req: httpx.Request) -> httpx.Response:
            default_ct.append(req.headers.get("content-type", ""))
            return httpx.Response(200, json={"data": [{"url": "https://cdn.minimax.test/out1.png"}]})

        router.post("https://api.minimax.test/v1/images/edits").mock(side_effect=_capture_default)
        router.get("https://cdn.minimax.test/out1.png").mock(return_value=httpx.Response(200, content=PNG_BYTES))
        await default_backend.generate(
            ImageGenerationRequest(
                prompt="edit hero",
                output_path=tmp_path / "out_default.png",
                reference_images=[ReferenceImage(path=str(ref_path))],
            )
        )
    assert "multipart/form-data" in default_ct[0]

    url_backend = default_backend.with_prefer_image_url(True)
    captured_json: dict[str, Any] = {}
    captured_ct: list[str] = []
    caplog.set_level(logging.INFO)
    with (
        external_image_lease_context(
            holder_kind="task",
            holder_id="test-holder",
            session_factory=db_factory,
            data_root=data_root,
        ),
        capture_http() as router,
    ):

        def _capture_json(req: httpx.Request) -> httpx.Response:
            captured_ct.append(req.headers.get("content-type", ""))
            captured_json.update(json.loads(req.content))
            return httpx.Response(200, json={"data": [{"url": "https://cdn.minimax.test/out2.png"}]})

        router.post("https://api.minimax.test/v1/images/edits").mock(side_effect=_capture_json)
        router.get("https://cdn.minimax.test/out2.png").mock(return_value=httpx.Response(200, content=PNG_BYTES))
        await url_backend.generate(
            ImageGenerationRequest(
                prompt="edit hero via url",
                output_path=tmp_path / "out_url.png",
                reference_images=[ReferenceImage(path=str(ref_path))],
                task_id="task-h3-1",
            )
        )

    assert "application/json" in captured_ct[0]
    assert isinstance(captured_json["images"], list)
    assert len(captured_json["images"]) == 1
    issued_url = captured_json["images"][0]["image_url"]
    assert issued_url.startswith(f"{PUBLIC_BASE_URL}/api/v1/external-image-relay/")
    token_part = urlsplit(issued_url).query

    joined_logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert token_part
    assert token_part not in joined_logs

    ref_path.unlink()
    assert not ref_path.exists()
    relay_resp = await _fetch_public_relay_without_cookie(monkeypatch, db_factory, data_root, issued_url)
    assert relay_resp.status_code == 200
    assert hashlib.sha256(relay_resp.content).hexdigest() == PNG_SHA256


async def test_grok_video_sdk_url_params_and_frozen_fetch(
    tmp_path: Path,
    db_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Grok 视频 SDK 在 URL 偏好下向 image_url / last_frame_url / reference_image_urls 传入冻结 URL，删原图后无 Cookie 可取。"""
    data_root = tmp_path / "data_root"
    data_root.mkdir(parents=True, exist_ok=True)
    async with db_factory() as session:
        await set_public_base_url(session, PUBLIC_BASE_URL)
        await session.commit()

    start_img = tmp_path / "start.png"
    end_img = tmp_path / "end.png"
    ref_img = tmp_path / "ref.png"
    start_img.write_bytes(PNG_BYTES)
    end_img.write_bytes(PNG_BYTES_2)
    ref_bytes = _solid_png((12, 45, 78))
    ref_img.write_bytes(ref_bytes)

    from xai_sdk.proto import deferred_pb2, video_pb2

    captured_kwargs: list[dict[str, Any]] = []
    done_resp = video_pb2.GetDeferredVideoResponse(
        status=deferred_pb2.DeferredStatus.DONE,
        response=video_pb2.VideoResponse(video=video_pb2.GeneratedVideo(url="https://vidgen.x.ai/out.mp4", duration=5)),
    )

    async def _fake_start(**kwargs: Any):
        captured_kwargs.append(kwargs)
        return deferred_pb2.StartDeferredResponse(request_id="req-grok-1")

    mock_client = MagicMock()
    mock_client.video = MagicMock(
        start=AsyncMock(side_effect=_fake_start),
        get=AsyncMock(return_value=done_resp),
    )

    with (
        captured_grok_clients("lib.backends.video_backends.grok", mock_client),
        external_image_lease_context(
            holder_kind="task",
            holder_id="test-holder",
            session_factory=db_factory,
            data_root=data_root,
        ),
        capture_http() as router,
    ):
        router.get("https://vidgen.x.ai/out.mp4").mock(return_value=httpx.Response(200, content=b"mp4-grok"))

        classic_default = GrokVideoBackend(api_key="xai-key")
        await classic_default.generate(
            VideoGenerationRequest(
                prompt="default",
                output_path=tmp_path / "grok_default.mp4",
                start_image=start_img,
            )
        )
        assert captured_kwargs[-1]["image_url"].startswith("data:image/")

        mixed_url = GrokMixedVideoBackend(api_key="xai-key").with_prefer_image_url(True)
        await mixed_url.generate(
            VideoGenerationRequest(
                prompt="url mode",
                output_path=tmp_path / "grok_url.mp4",
                start_image=start_img,
                end_image=end_img,
                reference_images=[ref_img],
                resolution="720p",
                task_id="task-grok-1",
            )
        )

    url_call = captured_kwargs[-1]
    assert url_call["image_url"].startswith(f"{PUBLIC_BASE_URL}/api/v1/external-image-relay/")
    assert url_call["last_frame_url"].startswith(f"{PUBLIC_BASE_URL}/api/v1/external-image-relay/")
    assert len(url_call["reference_image_urls"]) == 1
    assert url_call["reference_image_urls"][0].startswith(f"{PUBLIC_BASE_URL}/api/v1/external-image-relay/")

    for path in (start_img, end_img, ref_img):
        path.unlink()
    for url, expected in (
        (url_call["image_url"], PNG_BYTES),
        (url_call["last_frame_url"], PNG_BYTES_2),
        (url_call["reference_image_urls"][0], ref_bytes),
    ):
        response = await _fetch_public_relay_without_cookie(monkeypatch, db_factory, data_root, url)
        assert response.status_code == 200
        assert response.content == expected


async def test_builtin_high_frequency_json_channels_send_urls_and_direct_presign_zero_get_put(
    tmp_path: Path,
    db_factory: async_sessionmaker[AsyncSession],
    bucket_store: _MemoryBucket,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """首批高频内置通道（Ark/DashScope/Vidu/Kling/OpenRouter/OpenAI Chat/MiniMax H3 视频）走 URL 传图；远端正式对象直签 GET=0, PUT=0 且日志脱敏。"""
    bind_session_factory(monkeypatch, db_factory)
    conn_id = await _configure_s3(db_factory)
    _project_path, evicted_formal = await _seed_formal_project_image(
        tmp_path, db_factory, bucket_store, conn_id=conn_id, evict_local=True
    )
    assert not evicted_formal.exists()
    local_img = tmp_path / "local.png"
    local_img.write_bytes(PNG_BYTES_2)
    bucket_store.calls.clear()
    caplog.set_level(logging.INFO)

    ark_create_kwargs: list[dict[str, Any]] = []

    def _ark_create(**kwargs: Any):
        ark_create_kwargs.append(kwargs)
        return MagicMock(id="cgt-ark-1")

    def _ark_get(*, task_id: str):
        return MagicMock(
            status="succeeded",
            content=MagicMock(video_url="https://ark-cdn.example/v.mp4"),
            duration=5,
            ratio="16:9",
            resolution="720p",
            usage=MagicMock(completion_tokens=100),
            error=None,
        )

    mock_ark = MagicMock()
    mock_ark.content_generation.tasks.create = MagicMock(side_effect=_ark_create)
    mock_ark.content_generation.tasks.get = MagicMock(side_effect=_ark_get)

    with (
        captured_ark_clients("lib.backends.video_backends.ark", mock_ark),
        external_image_lease_context(
            holder_kind="task",
            holder_id="test-holder",
            session_factory=db_factory,
            data_root=tmp_path / "data",
        ),
        capture_http() as router,
    ):
        router.get("https://ark-cdn.example/v.mp4").mock(return_value=httpx.Response(200, content=b"mp4"))
        ark_vid = Seedance2VideoBackend(api_key="ark-key", model="doubao-seedance-2-0").with_prefer_image_url(True)
        await ark_vid.generate(
            VideoGenerationRequest(
                prompt="mixed ref",
                output_path=tmp_path / "ark_vid.mp4",
                reference_images=[local_img, evicted_formal],
                reference_image_asset_uris=["asset://volc-asset-001", None],
                task_id="task-ark-mixed",
            )
        )

    image_items = [c for c in ark_create_kwargs[0]["content"] if c.get("type") == "image_url"]
    assert len(image_items) == 2
    assert image_items[0]["image_url"]["url"] == "asset://volc-asset-001"
    assert image_items[1]["image_url"]["url"].startswith(
        f"https://{BUCKET}.s3.example/arcreel-materials/formal-shot-1.png?"
    )
    assert [op for op, _, _ in bucket_store.calls if op in ("get", "put")] == []
    assert [op for op, _, _ in bucket_store.calls if op == "presign"] == ["presign"]
    assert "top-secret-sig" not in "\n".join(rec.getMessage() for rec in caplog.records)

    with external_image_lease_context(
        holder_kind="task",
        holder_id="test-holder",
        session_factory=db_factory,
        data_root=tmp_path / "data",
    ):
        ark_img_calls: list[dict[str, Any]] = []
        mock_ark_img = MagicMock()
        mock_ark_img.images.generate = MagicMock(
            side_effect=lambda **kw: (
                ark_img_calls.append(kw),
                MagicMock(data=[MagicMock(url="https://ark-cdn.example/i.png", b64_json=None)]),
            )[1]
        )
        with (
            captured_ark_clients("lib.backends.image_backends.ark", mock_ark_img),
            capture_http() as router,
        ):
            router.get("https://ark-cdn.example/i.png").mock(return_value=httpx.Response(200, content=PNG_BYTES))
            await (
                ArkImageBackend(api_key="ark-key")
                .with_prefer_image_url(True)
                .generate(
                    ImageGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "ark_img.png",
                        reference_images=[ReferenceImage(path=str(evicted_formal))],
                    )
                )
            )
        ark_img_val = ark_img_calls[0]["image"]
        ark_img_url = ark_img_val[0] if isinstance(ark_img_val, list) else ark_img_val
        assert ark_img_url.startswith(f"https://{BUCKET}.s3.example/")

        with capture_http() as router:
            ds_img_body: dict[str, Any] = {}
            router.post("https://dashscope.test/api/v1/services/aigc/multimodal-generation/generation").mock(
                side_effect=lambda r: (
                    ds_img_body.update(json.loads(r.content)),
                    httpx.Response(
                        200,
                        json={"output": {"choices": [{"message": {"content": [{"image": "https://ds.test/i.png"}]}}]}},
                    ),
                )[1]
            )
            router.get("https://ds.test/i.png").mock(return_value=httpx.Response(200, content=PNG_BYTES))
            await (
                DashScopeImageBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
                .with_prefer_image_url(True)
                .generate(
                    ImageGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "ds_img.png",
                        reference_images=[ReferenceImage(path=str(evicted_formal))],
                    )
                )
            )
            content_list = ds_img_body["input"]["messages"][0]["content"]
            assert any(
                isinstance(item, dict) and str(item.get("image", "")).startswith(f"https://{BUCKET}.s3.example/")
                for item in content_list
            )

            ds_vid_body: dict[str, Any] = {}
            router.post("https://dashscope.test/api/v1/services/aigc/video-generation/video-synthesis").mock(
                side_effect=lambda r: (
                    ds_vid_body.update(json.loads(r.content)),
                    httpx.Response(200, json={"output": {"task_id": "ds-job-1"}}),
                )[1]
            )
            router.get("https://dashscope.test/api/v1/tasks/ds-job-1").mock(
                return_value=httpx.Response(
                    200, json={"output": {"task_status": "SUCCEEDED", "video_url": "https://ds.test/v.mp4"}}
                )
            )
            router.get("https://ds.test/v.mp4").mock(return_value=httpx.Response(200, content=b"mp4"))
            await (
                DashScopeVideoBackend(api_key="ds-k", base_url="https://dashscope.test/api/v1")
                .with_prefer_image_url(True)
                .generate(
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "ds_vid.mp4",
                        start_image=evicted_formal,
                    )
                )
            )
            ds_media = ds_vid_body["input"].get("media")
            if ds_media:
                assert ds_media[0]["url"].startswith(f"https://{BUCKET}.s3.example/")
            else:
                assert ds_vid_body["input"]["img_url"].startswith(f"https://{BUCKET}.s3.example/")

            vidu_body: dict[str, Any] = {}
            router.post("https://vidu.test/ent/v2/img2video").mock(
                side_effect=lambda r: (
                    vidu_body.update(json.loads(r.content)),
                    httpx.Response(200, json={"task_id": "vidu-j1"}),
                )[1]
            )
            router.get("https://vidu.test/ent/v2/tasks/vidu-j1/creations").mock(
                return_value=httpx.Response(
                    200, json={"state": "success", "creations": [{"url": "https://vidu.test/v.mp4"}]}
                )
            )
            router.get("https://vidu.test/v.mp4").mock(return_value=httpx.Response(200, content=b"mp4"))
            await (
                ViduVideoBackend(api_key="vidu-k", base_url="https://vidu.test/ent/v2")
                .with_prefer_image_url(True)
                .generate(
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "vidu_vid.mp4",
                        start_image=evicted_formal,
                    )
                )
            )
            assert vidu_body["images"][0].startswith(f"https://{BUCKET}.s3.example/")

            kling_body: dict[str, Any] = {}
            router.post("https://kling.test/v1/videos/image2video").mock(
                side_effect=lambda r: (
                    kling_body.update(json.loads(r.content)),
                    httpx.Response(200, json={"code": 0, "data": {"task_id": "kling-j1"}}),
                )[1]
            )
            router.get("https://kling.test/v1/videos/image2video/kling-j1").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "task_status": "succeed",
                            "task_result": {"videos": [{"url": "https://kling.test/v.mp4", "duration": "5"}]},
                        },
                    },
                )
            )
            router.get("https://kling.test/v.mp4").mock(return_value=httpx.Response(200, content=b"mp4"))
            await (
                KlingVideoBackend(access_key="ak", secret_key="sk", base_url="https://kling.test/v1")
                .with_prefer_image_url(True)
                .generate(
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "kling_vid.mp4",
                        start_image=evicted_formal,
                    )
                )
            )
            assert kling_body["image"].startswith(f"https://{BUCKET}.s3.example/")

            or_body: dict[str, Any] = {}
            router.get("https://openrouter.test/api/v1/images/models").mock(
                return_value=httpx.Response(200, json={"data": []})
            )
            router.post("https://openrouter.test/api/v1/images").mock(
                side_effect=lambda r: (
                    or_body.update(json.loads(r.content)),
                    httpx.Response(200, json={"data": [{"url": "https://or.test/out.png"}]}),
                )[1]
            )
            router.get("https://or.test/out.png").mock(return_value=httpx.Response(200, content=PNG_BYTES))
            await (
                OpenRouterImageBackend(api_key="or-k", base_url="https://openrouter.test/api/v1")
                .with_prefer_image_url(True)
                .generate(
                    ImageGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "or_img.png",
                        reference_images=[ReferenceImage(path=str(evicted_formal))],
                    )
                )
            )
            assert or_body["input_references"][0]["image_url"]["url"].startswith(f"https://{BUCKET}.s3.example/")

            oa_body: dict[str, Any] = {}
            router.post("https://oa-chat.test/v1/chat/completions").mock(
                side_effect=lambda r: (
                    oa_body.update(json.loads(r.content)),
                    httpx.Response(
                        200,
                        json={"choices": [{"message": {"content": "![img](https://oa-chat.test/out.png)"}}]},
                    ),
                )[1]
            )
            router.get("https://oa-chat.test/out.png").mock(return_value=httpx.Response(200, content=PNG_BYTES))
            await (
                OpenAIChatImageBackend(api_key="oa-k", base_url="https://oa-chat.test/v1", model="gpt-image-chat")
                .with_prefer_image_url(True)
                .generate(
                    ImageGenerationRequest(
                        prompt="p",
                        output_path=tmp_path / "oa_img.png",
                        reference_images=[ReferenceImage(path=str(evicted_formal))],
                    )
                )
            )
            oa_parts = oa_body["messages"][0]["content"]
            assert any(
                part.get("type") == "image_url" and part["image_url"]["url"].startswith(f"https://{BUCKET}.s3.example/")
                for part in oa_parts
            )

            mm_vid_body: dict[str, Any] = {}
            router.post("https://mm-vid.test/v2/video_generation").mock(
                side_effect=lambda r: (
                    mm_vid_body.update(json.loads(r.content)),
                    httpx.Response(200, json={"task_id": "mm-j1", "base_resp": {"status_code": 0}}),
                )[1]
            )
            router.get("https://mm-vid.test/v2/query/video_generation/mm-j1").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "task": {"status": "succeeded", "content": {"url": "https://mm-vid.test/out.mp4"}},
                        "base_resp": {"status_code": 0},
                    },
                )
            )
            router.get("https://mm-vid.test/out.mp4").mock(return_value=httpx.Response(200, content=b"mp4"))
            mm_vid_backend = DeclarativeVideoBackend(
                api_key="mm-k",
                base_url="https://mm-vid.test",
                model="MiniMax-H3",
                definition=builtin_definitions()["minimax-h3"],
                provider="minimax",
                external_image_session_factory=db_factory,
            ).with_prefer_image_url(True)
            await mm_vid_backend.generate(
                VideoGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "mm_vid.mp4",
                    start_image=evicted_formal,
                    duration_seconds=6,
                    resolution="768p",
                )
            )
            mm_first_frame = next(item for item in mm_vid_body["content"] if item.get("role") == "first_frame")
            assert mm_first_frame["image_url"]["url"].startswith(f"https://{BUCKET}.s3.example/")


async def test_admission_skips_t2i_t2v_all_asset_and_blocks_processing_asset_or_unready_url(
    tmp_path: Path,
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    """外部供给未就绪时：纯文生图/文生视频/全命中 asset:// 放行；处理中 asset:// 阻断不回退；实际需 URL 槽位准入失败不建账。"""
    project_path = tmp_path / "adm_project"
    project_path.mkdir(parents=True, exist_ok=True)
    (project_path / "project.json").write_text(json.dumps({"name": "adm_project"}), encoding="utf-8")
    ref1 = project_path / "ref1.png"
    ref1.write_bytes(PNG_BYTES)

    mm_h3 = MiniMaxH3ImageBackend(api_key="mm-k", base_url="https://api.minimax.test/v1").with_prefer_image_url(True)
    gen = MediaGenerator(project_path=project_path, image_backend=mm_h3, image_provider_id="minimax")
    gen.ledger = Ledger(session_factory=db_factory)

    with (
        external_image_lease_context(
            holder_kind="task",
            holder_id="test-holder",
            session_factory=db_factory,
            data_root=tmp_path / "data",
        ),
        capture_http() as router,
    ):
        t2i_route = router.post("https://api.minimax.test/v1/images/generations").mock(
            return_value=httpx.Response(200, json={"data": [{"url": "https://cdn.test/t2i.png"}]})
        )
        router.get("https://cdn.test/t2i.png").mock(return_value=httpx.Response(200, content=PNG_BYTES))
        out, _ = await gen.generate_image_async(
            prompt="pure text",
            resource_type="storyboards",
            resource_id="E1S01",
            reference_images=None,
        )
        assert out.is_file()
        assert t2i_route.call_count == 1

        edit_route = router.post("https://api.minimax.test/v1/images/edits").mock(
            return_value=httpx.Response(200, json={"data": [{"url": "https://cdn.test/never.png"}]})
        )
        with pytest.raises(ExternalImageSupplyUnavailableError):
            await gen.generate_image_async(
                prompt="needs url",
                resource_type="storyboards",
                resource_id="E1S02",
                reference_images=[ref1],
            )
        assert edit_route.call_count == 0

    ark_create_mock = MagicMock(return_value=MagicMock(id="cgt-t2v-1"))
    ark_get_mock = MagicMock(
        return_value=MagicMock(
            status="succeeded",
            content=MagicMock(video_url="https://ark-cdn.example/t2v.mp4"),
            duration=5,
            ratio="16:9",
            resolution="720p",
            seed=None,
            usage=MagicMock(completion_tokens=50),
            error=None,
        )
    )
    mock_ark_adm = MagicMock()
    mock_ark_adm.content_generation.tasks.create = ark_create_mock
    mock_ark_adm.content_generation.tasks.get = ark_get_mock

    with (
        captured_ark_clients("lib.backends.video_backends.ark", mock_ark_adm),
        external_image_lease_context(
            holder_kind="task",
            holder_id="test-holder",
            session_factory=db_factory,
            data_root=tmp_path / "data",
        ),
        capture_http() as router,
    ):
        router.get("https://ark-cdn.example/t2v.mp4").mock(return_value=httpx.Response(200, content=b"mp4-t2v"))
        ark_vid = Seedance2VideoBackend(api_key="ark-k", model="doubao-seedance-2-0").with_prefer_image_url(True)
        vid_gen = MediaGenerator(project_path=project_path, video_backend=ark_vid, video_provider_id="ark")
        vid_gen.ledger = Ledger(session_factory=db_factory)

        t2v_out, *_ = await vid_gen.generate_video_async(
            prompt="pure t2v",
            resource_type="videos",
            resource_id="E1S01",
            start_image=None,
            duration_seconds=5,
        )
        assert t2v_out.is_file()
        assert ark_create_mock.call_count == 1

        asset_out, *_ = await vid_gen.generate_video_async(
            prompt="all asset refs",
            resource_type="videos",
            resource_id="E1S02",
            start_image=None,
            reference_images=[ref1],
            reference_image_asset_uris=["asset://volc-ready-1"],
            duration_seconds=5,
        )
        assert asset_out.is_file()
        assert ark_create_mock.call_count == 2

        with pytest.raises(ExternalImageSupplyUnavailableError):
            await vid_gen.generate_video_async(
                prompt="needs url ref",
                resource_type="videos",
                resource_id="E1S03",
                start_image=None,
                reference_images=[ref1],
                reference_image_asset_uris=[None],
                duration_seconds=5,
            )
        assert ark_create_mock.call_count == 2

    async with db_factory() as session:
        acct = AssetLibraryAccount(
            site="cn",
            name="acct",
            region="cn-beijing",
            project_name="default",
            access_key_id="AK1",
            secret_access_key="SK1",
        )
        session.add(acct)
        await session.flush()
        session.add(
            ProviderAssetLink(
                account_id=acct.id,
                account_identity="volc:acct-1",
                project_name="adm_project",
                content_version_id="cv-ready",
                content_digest=PNG_SHA256,
                resource_type="characters",
                resource_id="char_1",
                version=1,
                locator_path="characters/char_1.png",
                origin="uploaded",
                site="cn",
                region="cn-beijing",
                provider_project_name="default",
                state="active",
                provider_asset_id="volc-ready-1",
                submit_name="submit-ready-1",
                selected=True,
            )
        )
        session.add(
            ProviderAssetLink(
                account_id=acct.id,
                account_identity="volc:acct-1",
                project_name="adm_project",
                content_version_id="cv-proc",
                content_digest=PNG_SHA256,
                resource_type="characters",
                resource_id="char_2",
                version=1,
                locator_path="characters/char_2.png",
                origin="uploaded",
                site="cn",
                region="cn-beijing",
                provider_project_name="default",
                state="processing",
                submit_name="submit-proc-1",
                selected=True,
            )
        )
        await session.commit()
        scope = AssetLibraryScope(
            account_id=acct.id,
            account_identity="volc:acct-1",
            site="cn",
            region="cn-beijing",
            project_name="default",
        )

    versions_dir = project_path / "versions"
    versions_dir.mkdir(parents=True, exist_ok=True)
    (versions_dir / "versions.json").write_text(
        json.dumps(
            {
                "characters": {
                    "char_1": {
                        "current_version": 1,
                        "versions": [
                            {
                                "version": 1,
                                "file": "versions/characters/char_1/v1.png",
                                "content_version_id": "cv-ready",
                                "content_digest": PNG_SHA256,
                            }
                        ],
                    },
                    "char_2": {
                        "current_version": 1,
                        "versions": [
                            {
                                "version": 1,
                                "file": "versions/characters/char_2/v1.png",
                                "content_version_id": "cv-proc",
                                "content_digest": PNG_SHA256,
                            }
                        ],
                    },
                }
            }
        ),
        encoding="utf-8",
    )

    ready_choices = await choose_in_scope(
        db_factory,
        scope=scope,
        project_name="adm_project",
        project_path=project_path,
        sources=[ReferenceImageSource(locator="characters/char_1.png", sha256=PNG_SHA256, name="char_1")],
    )
    assert len(ready_choices) == 1
    assert ready_choices[0] is not None
    assert ready_choices[0].asset_uri == "asset://volc-ready-1"

    with pytest.raises(ProviderAssetLinkUnavailableError):
        await choose_in_scope(
            db_factory,
            scope=scope,
            project_name="adm_project",
            project_path=project_path,
            sources=[ReferenceImageSource(locator="characters/char_2.png", sha256=PNG_SHA256, name="char_2")],
        )


async def test_per_slot_8mib_compression_skip_and_413_downshift_boundary(
    tmp_path: Path,
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    """混合槽位按槽位跳过 8 MiB 内联压缩；仅在仍含可压缩内联图且未受理时保留 413 降档重提，全 URL 不重试 413。"""
    data_root = tmp_path / "data_root"
    data_root.mkdir(parents=True, exist_ok=True)
    async with db_factory() as session:
        await set_public_base_url(session, PUBLIC_BASE_URL)
        await session.commit()

    project_path = tmp_path / "comp_project"
    project_path.mkdir(parents=True, exist_ok=True)
    (project_path / "project.json").write_text(json.dumps({"name": "comp_project"}), encoding="utf-8")

    big_url_img = project_path / "big_url.png"
    big_inline_img = project_path / "big_inline.png"
    big_bytes = _write_over_8mib_png(big_url_img)
    big_inline_img.write_bytes(big_bytes)
    orig_size = len(big_bytes)

    class _MixedSlotVideoBackend(UrlImageInputMixin):
        """测试替身：仅 start_image 走 URL，end_image 仍走内联。"""

        URL_IMAGE_SLOTS: ClassVar[frozenset[str]] = frozenset({"start_image"})

        def __init__(self, *, fail_first_with_413: bool = False) -> None:
            self.calls: list[tuple[int, int | None]] = []
            self._fail_first_with_413 = fail_first_with_413

        @property
        def name(self) -> str:
            return "test-mixed"

        @property
        def model(self) -> str:
            return "mixed-v1"

        @property
        def video_capabilities(self) -> VideoCapabilities:
            return VideoCapabilities(
                text_to_video=True,
                first_frame=True,
                last_frame=True,
                max_reference_images=0,
            )

        async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
            import asyncio

            def _measure() -> tuple[int, int | None]:
                s = request.start_image.stat().st_size if request.start_image else 0
                e = request.end_image.stat().st_size if request.end_image else None
                return s, e

            start_size, end_size = await asyncio.to_thread(_measure)
            self.calls.append((start_size, end_size))
            if self._fail_first_with_413 and len(self.calls) == 1:
                req = httpx.Request("POST", "https://mixed.test/submit")
                resp = httpx.Response(413, request=req)
                raise httpx.HTTPStatusError("Payload Too Large", request=req, response=resp)

            def _write() -> None:
                request.output_path.parent.mkdir(parents=True, exist_ok=True)
                request.output_path.write_bytes(b"mp4-mixed")

            await asyncio.to_thread(_write)
            return VideoGenerationResult(
                video_path=request.output_path,
                provider=self.name,
                model=self.model,
                duration_seconds=5,
            )

        async def resume_video(self, job_id: str, request: VideoGenerationRequest) -> VideoGenerationResult:
            raise NotImplementedError

    mixed = _MixedSlotVideoBackend(fail_first_with_413=True).with_prefer_image_url(True)
    gen = MediaGenerator(project_path=project_path, video_backend=mixed, video_provider_id="custom-99")
    gen.ledger = Ledger(session_factory=db_factory)
    with external_image_lease_context(
        holder_kind="task",
        holder_id="test-holder",
        session_factory=db_factory,
        data_root=data_root,
    ):
        out, *_ = await gen.generate_video_async(
            prompt="mixed compression",
            resource_type="videos",
            resource_id="E1S01",
            start_image=str(big_url_img),
            end_image=str(big_inline_img),
            duration_seconds=5,
        )
    assert out.is_file()
    assert len(mixed.calls) == 2
    assert mixed.calls[0][0] == orig_size
    assert mixed.calls[1][0] == orig_size
    assert mixed.calls[0][1] is not None
    assert mixed.calls[0][1] < orig_size
    assert mixed.calls[1][1] is not None
    assert mixed.calls[1][1] <= mixed.calls[0][1]

    all_url = _MixedSlotVideoBackend(fail_first_with_413=True).with_prefer_image_url(True)
    gen2 = MediaGenerator(project_path=project_path, video_backend=all_url, video_provider_id="custom-99")
    gen2.ledger = Ledger(session_factory=db_factory)
    with (
        external_image_lease_context(
            holder_kind="task",
            holder_id="test-holder",
            session_factory=db_factory,
            data_root=data_root,
        ),
        pytest.raises(httpx.HTTPStatusError),
    ):
        await gen2.generate_video_async(
            prompt="all url 413",
            resource_type="videos",
            resource_id="E1S02",
            start_image=str(big_url_img),
            end_image=None,
            duration_seconds=5,
        )
    assert len(all_url.calls) == 1
    assert all_url.calls[0][0] == orig_size


async def test_ambiguous_submit_and_resume_retains_lease_without_readmission(
    tmp_path: Path,
    db_factory: async_sessionmaker[AsyncSession],
) -> None:
    """超时耗尽单层提交重试后租约标记 ambiguous；已取任务号的 resume 删图且清空公网地址仍不重提、不重准入。"""
    data_root = tmp_path / "data_root"
    data_root.mkdir(parents=True, exist_ok=True)
    async with db_factory() as session:
        await set_public_base_url(session, PUBLIC_BASE_URL)
        await session.commit()

    project_path = tmp_path / "resume_project"
    project_path.mkdir(parents=True, exist_ok=True)
    (project_path / "project.json").write_text(json.dumps({"name": "resume_project"}), encoding="utf-8")
    frame = project_path / "frame.png"
    frame.write_bytes(PNG_BYTES)

    ambiguous_posts = 0

    def _ambiguous_create(**_kwargs: Any):
        nonlocal ambiguous_posts
        ambiguous_posts += 1
        raise httpx.ReadTimeout("timed out after send")

    mock_ark_amb = MagicMock()
    mock_ark_amb.content_generation.tasks.create = MagicMock(side_effect=_ambiguous_create)

    with (
        bounded_poll_clock(),
        captured_ark_clients("lib.backends.video_backends.ark", mock_ark_amb),
        external_image_lease_context(
            holder_kind="task",
            holder_id="task-amb-1",
            session_factory=db_factory,
            data_root=data_root,
        ),
    ):
        ark_amb = Seedance2VideoBackend(api_key="ark-key", model="doubao-seedance-2-0").with_prefer_image_url(True)
        with pytest.raises(httpx.ReadTimeout):
            await ark_amb.generate(
                VideoGenerationRequest(
                    prompt="ambiguous",
                    output_path=tmp_path / "amb.mp4",
                    start_image=frame,
                    task_id="task-amb-1",
                )
            )

    assert ambiguous_posts == 3
    async with db_factory() as session:
        lease = (
            await session.execute(select(ExternalImageLease).where(ExternalImageLease.holder_key == "task:task-amb-1"))
        ).scalar_one()
        assert lease.outcome == "ambiguous"

    resume_posts = 0
    captured_job_id: list[str] = []

    def _create_ok(**_kwargs: Any):
        nonlocal resume_posts
        resume_posts += 1
        return MagicMock(id="cgt-resume-99")

    def _poll_then_succeed(*, task_id: str):
        assert task_id == "cgt-resume-99"
        return MagicMock(
            status="succeeded",
            content=MagicMock(video_url="https://ark-cdn.example/resumed.mp4"),
            duration=5,
            ratio="16:9",
            resolution="720p",
            seed=None,
            usage=MagicMock(completion_tokens=80),
            error=None,
        )

    mock_ark_res = MagicMock()
    mock_ark_res.content_generation.tasks.create = MagicMock(side_effect=_create_ok)
    mock_ark_res.content_generation.tasks.get = MagicMock(side_effect=_poll_then_succeed)

    with (
        captured_ark_clients("lib.backends.video_backends.ark", mock_ark_res),
        external_image_lease_context(
            holder_kind="task",
            holder_id="test-holder",
            session_factory=db_factory,
            data_root=data_root,
        ),
    ):
        ark_res = Seedance2VideoBackend(api_key="ark-key", model="doubao-seedance-2-0").with_prefer_image_url(True)
        async with external_image_url_session(task_id="task-res-1") as url_session:
            url = await url_session.issue_url(frame)
            url_session.mark_submitting()
            created = mock_ark_res.content_generation.tasks.create(
                model=ark_res.model, content=[{"type": "image_url", "image_url": {"url": url}}]
            )
            url_session.mark_submitted()
            captured_job_id.append(created.id)

        assert resume_posts == 1

        frame.unlink()
        async with db_factory() as session:
            await set_public_base_url(session, None)
            await session.commit()

        gen_res = MediaGenerator(project_path=project_path, video_backend=ark_res, video_provider_id="ark")
        gen_res.ledger = Ledger(session_factory=db_factory)
        with capture_http() as router:
            router.get("https://ark-cdn.example/resumed.mp4").mock(
                return_value=httpx.Response(200, content=b"mp4-resumed")
            )
            out_path, version, *_ = await gen_res.resume_video_async(
                job_id=captured_job_id[0],
                prompt="resumed",
                resource_type="videos",
                resource_id="E1S05",
                duration=5,
                aspect_ratio="16:9",
            )

    assert out_path.is_file()
    assert out_path.read_bytes() == b"mp4-resumed"
    assert version >= 1
    assert resume_posts == 1


async def test_async_polling_failure_after_submit_marks_lease_ambiguous(
    tmp_path: Path,
    db_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """异步视频后端已提交成功后，若轮询或任务号持久化阶段抛异常，租约应记为 ambiguous 而非 settled。"""
    bind_session_factory(monkeypatch, db_factory)
    data_root = tmp_path / "data"
    async with db_factory() as session:
        await set_public_base_url(session, PUBLIC_BASE_URL)
        await session.commit()

    frame = tmp_path / "start.png"
    frame.write_bytes(PNG_BYTES)

    mock_ark = MagicMock()
    mock_ark.content_generation.tasks.create = MagicMock(return_value=MagicMock(id="cgt-poll-fail-1"))
    mock_ark.content_generation.tasks.get = MagicMock(side_effect=RuntimeError("poll network timeout"))

    with (
        bounded_poll_clock(),
        captured_ark_clients("lib.backends.video_backends.ark", mock_ark),
        external_image_lease_context(
            holder_kind="task",
            holder_id="task-poll-fail",
            session_factory=db_factory,
            data_root=data_root,
        ),
    ):
        ark_vid = Seedance2VideoBackend(api_key="ark-key", model="doubao-seedance-2-0").with_prefer_image_url(True)
        with pytest.raises((RuntimeError, TimeoutError)):
            await ark_vid.generate(
                VideoGenerationRequest(
                    prompt="poll fails",
                    output_path=tmp_path / "out.mp4",
                    start_image=frame,
                    task_id="task-poll-fail",
                    poll_timeout_seconds=10,
                )
            )

    async with db_factory() as session:
        leases = list((await session.execute(select(ExternalImageLease))).scalars())
        assert len(leases) == 1
        assert leases[0].outcome == "ambiguous"


@pytest.mark.parametrize("channel", ["minimax", "dashscope"])
async def test_unreadable_success_keeps_lease_ambiguous(tmp_path, db_factory, channel):
    async with db_factory() as session:
        await set_public_base_url(session, PUBLIC_BASE_URL)
        await session.commit()
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)
    backend = (MiniMaxH3ImageBackend if channel == "minimax" else DashScopeImageBackend)(
        api_key="fixture", base_url="https://image.test/api/v1"
    ).with_prefer_image_url(True)
    with (
        external_image_lease_context(
            holder_kind="task", holder_id="parse", session_factory=db_factory, data_root=tmp_path
        ),
        capture_http() as router,
    ):
        post = router.post().mock(return_value=httpx.Response(200, text="unreadable"))
        with pytest.raises(json.JSONDecodeError):
            await backend.generate(
                ImageGenerationRequest(
                    prompt="p", output_path=tmp_path / "out.png", reference_images=[ReferenceImage(path=str(ref))]
                )
            )
    assert post.call_count == 1
    async with db_factory() as session:
        assert (await session.scalars(select(ExternalImageLease.outcome))).one() == "ambiguous"


@pytest.mark.parametrize(
    ("phase", "expected"), [("preparing", "rejected"), ("submitting", "ambiguous"), ("settled", "settled")]
)
async def test_cancelled_image_lease_uses_submit_phase(tmp_path, db_factory, phase, expected):
    import asyncio

    async with db_factory() as session:
        await set_public_base_url(session, PUBLIC_BASE_URL)
        await session.commit()
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)

    async def cancel():
        async with external_image_url_session() as urls:
            await urls.issue_url(ref)
            if phase != "preparing":
                urls.mark_submitting()
            if phase == "settled":
                urls.mark_submitted()
                urls.mark_settled()
            raise asyncio.CancelledError()

    with (
        external_image_lease_context(
            holder_kind="task", holder_id="cancel", session_factory=db_factory, data_root=tmp_path
        ),
        pytest.raises(asyncio.CancelledError),
    ):
        await cancel()
    async with db_factory() as session:
        assert (await session.scalars(select(ExternalImageLease.outcome))).one() == expected


@pytest.mark.parametrize("error", [TimeoutError("timed out"), httpx.ReadTimeout("read timeout")])
async def test_ark_image_read_timeout_retries_single_layer_and_keeps_lease_ambiguous(tmp_path, db_factory, error):
    async with db_factory() as session:
        await set_public_base_url(session, PUBLIC_BASE_URL)
        await session.commit()
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)
    client = MagicMock()
    client.images.generate.side_effect = error
    with (
        bounded_poll_clock(),
        captured_ark_clients("lib.backends.image_backends.ark", client),
        external_image_lease_context(
            holder_kind="task", holder_id="timeout", session_factory=db_factory, data_root=tmp_path
        ),
    ):
        backend = ArkImageBackend(api_key="fixture").with_prefer_image_url(True)
        with pytest.raises(type(error)):
            await backend.generate(
                ImageGenerationRequest(
                    prompt="p", output_path=tmp_path / "out.png", reference_images=[ReferenceImage(path=str(ref))]
                )
            )
    assert client.images.generate.call_count == 3
    async with db_factory() as session:
        assert (await session.scalars(select(ExternalImageLease.outcome))).one() == "ambiguous"


async def test_kling_download_failure_preserves_terminal_lease(tmp_path, db_factory):
    from lib.backends.image_backends.kling import KlingImageBackend

    async with db_factory() as session:
        await set_public_base_url(session, PUBLIC_BASE_URL)
        await session.commit()
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)
    backend = KlingImageBackend(
        auth_mode="bearer", api_key="fixture", base_url="https://kling.test/v1"
    ).with_prefer_image_url(True)
    with (
        external_image_lease_context(
            holder_kind="task", holder_id="download", session_factory=db_factory, data_root=tmp_path
        ),
        capture_http() as router,
    ):
        submit = router.post("https://kling.test/v1/images/generations").mock(
            return_value=httpx.Response(200, json={"code": 0, "data": {"task_id": "job"}})
        )
        router.get("https://kling.test/v1/images/generations/job").mock(
            return_value=httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "task_status": "succeed",
                        "task_result": {"images": [{"url": "https://cdn.test/out.png"}]},
                    },
                },
            )
        )
        download = router.get("https://cdn.test/out.png").mock(return_value=httpx.Response(400))
        with pytest.raises(httpx.HTTPStatusError):
            await backend.generate(
                ImageGenerationRequest(
                    prompt="p", output_path=tmp_path / "out.png", reference_images=[ReferenceImage(path=str(ref))]
                )
            )
        assert submit.call_count == download.call_count == 1
    async with db_factory() as session:
        assert (await session.scalars(select(ExternalImageLease.outcome))).one() == "settled"


@pytest.mark.parametrize("channel", ["ark", "dashscope"])
@pytest.mark.parametrize(
    ("timed_out", "status", "expected"),
    [(True, 400, "ambiguous"), (True, 200, "ambiguous"), (False, 400, "rejected"), (False, 200, "settled")],
)
async def test_builtin_cross_attempt_lease(tmp_path, db_factory, channel, timed_out, status, expected):
    from volcenginesdkarkruntime._exceptions import ArkAPIStatusError

    async with db_factory() as session:
        await set_public_base_url(session, PUBLIC_BASE_URL)
        await session.commit()
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)
    cdn = "https://cdn.example/out.png"
    if channel == "ark":
        backend = ArkImageBackend(api_key="fixture", base_url="https://ark.test/api/v3")
        payload = {"data": [{"url": cdn}]}
    else:
        backend = DashScopeImageBackend(api_key="fixture", base_url="https://ds.test/api/v1")
        payload = {"output": {"choices": [{"message": {"content": [{"image": cdn}]}}]}}
    with (
        external_image_lease_context(
            holder_kind="task", holder_id="cross-attempt", session_factory=db_factory, data_root=tmp_path
        ),
        capture_http() as router,
        bounded_poll_clock(),
    ):
        replies = [httpx.ReadTimeout("timeout")] if timed_out else []
        post = router.post().mock(
            side_effect=[*replies, httpx.Response(status, json=payload if status == 200 else {"error": "rejected"})]
        )
        if status == 200:
            router.get(cdn).mock(return_value=httpx.Response(200, content=PNG_BYTES))
        call = backend.with_prefer_image_url(True).generate(
            ImageGenerationRequest(
                prompt="cat", output_path=tmp_path / "out.png", reference_images=[ReferenceImage(path=str(ref))]
            )
        )
        if status == 400:
            with pytest.raises((httpx.HTTPStatusError, ArkAPIStatusError)):
                await call
        else:
            assert (await call).image_path.is_file()
    assert post.call_count == 1 + int(timed_out)
    async with db_factory() as session:
        assert (await session.scalars(select(ExternalImageLease.outcome))).one() == expected


@pytest.mark.parametrize("channel", ["http_video", "sdk_video", "image"])
@pytest.mark.parametrize("mode", ["ambiguous", "downshift", "direct"])
async def test_413_after_submit_attempt(tmp_path, channel, mode):
    from openai import APIStatusError

    from lib.backends.video_backends.openai import OpenAIVideoBackend
    from lib.references.reference_compression import ReferenceSpec, RefRole

    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)
    base = "https://upstream.test/v1" if channel == "sdk_video" else "https://upstream.test/api/v1"
    unsafe = []
    levels = []
    with capture_http() as router, bounded_poll_clock():
        if channel == "image":
            backend = DashScopeImageBackend(api_key="fixture", base_url=base)
            payload = {"output": {"choices": [{"message": {"content": [{"image": "https://cdn.test/out.png"}]}}]}}
        elif channel == "http_video":
            backend = DashScopeVideoBackend(api_key="fixture", base_url=base)
            payload = {"output": {"task_id": "job"}}
        else:
            backend = OpenAIVideoBackend(api_key="fixture", base_url=base, model="sora-2")
            payload = {
                "id": "job",
                "status": "queued",
                "model": "sora-2",
                "seconds": "8",
                "size": "720x1280",
                "progress": 0,
                "object": "video",
                "created_at": 1,
            }

        def generate(path):
            if channel == "image":
                return backend.generate(
                    ImageGenerationRequest(
                        prompt="cat",
                        output_path=tmp_path / "out.png",
                        reference_images=[ReferenceImage(path=str(path))],
                    )
                )
            return backend.generate(
                VideoGenerationRequest(
                    prompt="cat",
                    output_path=tmp_path / "out.mp4",
                    start_image=path,
                    duration_seconds=8,
                    on_provider_resubmit_unsafe=lambda: unsafe.append(True),
                )
            )

        async def call(items):
            levels.append(items[0].path)
            return await generate(items[0].path)

        reject = httpx.Response(413, json={"error": {"message": "payload too large"}})
        if mode == "downshift":
            replies = [reject, httpx.Response(200, json=payload)]
            if channel == "image":
                router.get("https://cdn.test/out.png").mock(return_value=httpx.Response(200, content=PNG_BYTES))
            elif channel == "http_video":
                router.get(f"{base}/tasks/job").mock(
                    return_value=httpx.Response(
                        200, json={"output": {"task_status": "SUCCEEDED", "video_url": "https://cdn.test/out.mp4"}}
                    )
                )
                router.get("https://cdn.test/out.mp4").mock(return_value=httpx.Response(200, content=b"mp4"))
            else:
                router.get(f"{base}/videos/job").mock(
                    return_value=httpx.Response(200, json={**payload, "status": "completed"})
                )
                router.get(f"{base}/videos/job/content").mock(return_value=httpx.Response(200, content=b"mp4"))
        else:
            replies = [httpx.ReadTimeout("timeout"), reject]
        post = router.post().mock(side_effect=replies)
        if mode == "direct":
            with pytest.raises((httpx.HTTPStatusError, APIStatusError)):
                await generate(ref)
            if channel != "image":
                assert unsafe == [True]
        else:
            run = MediaGenerator(project_path=tmp_path)._run_with_reference_compression(
                specs=[ReferenceSpec(ref, RefRole.FRAME)], provider_id=None, build_and_call=call
            )
            if mode == "downshift":
                await run
                assert len(levels) == 2
                assert (tmp_path / ("out.png" if channel == "image" else "out.mp4")).is_file()
            else:
                with pytest.raises((httpx.HTTPStatusError, APIStatusError)):
                    await run
                assert len(levels) == 1
        assert post.call_count == 2
