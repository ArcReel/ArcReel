"""声明式调用端点 URL 传图运行时、远端正式对象零回源直签、asset:// 优先级、试跑租约与脱敏集成测试。"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends import backend_runtime
from lib.backends.image_backends.base import ImageGenerationRequest, ReferenceImage
from lib.billing.ledger import Ledger
from lib.custom_provider.backends import CustomImageBackend, CustomVideoBackend
from lib.custom_provider.declarative_backend import DeclarativeVideoBackend
from lib.custom_provider.declarative_image_backend import DeclarativeImageBackend
from lib.custom_provider.endpoint_test import (
    EndpointTestCredentials,
    EndpointTestParameters,
    TrialRunManager,
    TrialRunStatus,
    declarative_target,
)
from lib.db.base import utc_now
from lib.db.models.api_call import ApiCall
from lib.db.models.external_image_lease import ExternalImageLease
from lib.db.models.object_storage import FormalObject, FormalObjectRef
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.generation.media_generator import MediaGenerator
from lib.material.external_image_supply import (
    ExternalImageSupplyUnavailableError,
    set_public_base_url,
    sweep_external_image_leases,
    verify_and_read_public_relay,
)
from lib.material.storage import ObjectLocator
from tests.factories import custom_endpoint_definition, image_bytes, image_endpoint_definition
from tests.fakes import s3_client_error, use_object_storage_sdk
from tests.http_capture import capture_http

PNG_BYTES = image_bytes()

BUCKET = "decl-url-bucket"
S3_CONN = {
    "kind": "s3",
    "region": "cn-beijing",
    "endpoint": "https://tos-s3-cn-beijing.volces.com",
    "bucket": BUCKET,
    "addressing_style": "virtual",
    "access_key_id": "TEST-S3-AK-0001",
    "secret_access_key": "TEST-S3-SECRET-0001",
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
                return f"https://{b}.s3.example/{k}?X-Amz-Signature=secret-sig-{ExpiresIn}&X-Amz-Credential=ak"

            def delete_object(self, *, Bucket: str, Key: str):
                store.calls.append(("delete", Bucket, Key))
                store.objects.pop((Bucket, Key), None)
                return {}

        return _Client()


async def _configure_s3(session_factory: async_sessionmaker[AsyncSession]) -> int:
    async with session_factory() as session:
        conn = await ObjectStorageConnectionRepository(session).save(**S3_CONN)
        await session.commit()
        return conn.id


async def _seed_formal_project_image(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
    bucket: _MemoryBucket,
    *,
    conn_id: int,
    rel_path: str = "storyboards/scene_E1S01.png",
    object_key: str = "objects/formal/scene_E1S01.png",
    evict_local: bool = True,
) -> tuple[Path, Path]:
    project_path = tmp_path / "demo_project"
    project_path.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(PNG_BYTES).hexdigest()
    bucket.objects[(BUCKET, object_key)] = PNG_BYTES
    locator = ObjectLocator(conn_id, BUCKET, object_key)

    async with session_factory() as session:
        formal = FormalObject(
            connection_id=conn_id,
            endpoint=S3_CONN["endpoint"],
            bucket=BUCKET,
            object_key=object_key,
            content_digest=digest,
            size=len(PNG_BYTES),
            state="stored",
        )
        session.add(formal)
        await session.flush()
        session.add(
            FormalObjectRef(
                object_id=formal.id,
                project_name="demo_project",
                content_version_id="cv-e1s01-v1",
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
                                "content_version_id": "cv-e1s01-v1",
                                "content_digest": digest,
                                "storage": locator.to_record(),
                            }
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    formal_path = project_path / rel_path
    if not evict_local:
        formal_path.parent.mkdir(parents=True, exist_ok=True)
        formal_path.write_bytes(PNG_BYTES)
    return project_path, formal_path


@pytest.fixture
def bucket_store() -> _MemoryBucket:
    return _MemoryBucket()


class _NoopJobIdStore:
    async def persist_provider_job_id(
        self, task_id: str, job_id: str, *, endpoint: str | None = None, base_url: str | None = None
    ) -> None:
        del task_id, job_id, endpoint, base_url


@pytest.fixture(autouse=True)
def _bind_s3(monkeypatch: pytest.MonkeyPatch, bucket_store: _MemoryBucket):
    use_object_storage_sdk(monkeypatch, bucket_store.client)
    previous = backend_runtime.install_provider_job_id_store(_NoopJobIdStore)
    try:
        yield
    finally:
        backend_runtime.install_provider_job_id_store(previous)


def _url_video_definition() -> dict[str, Any]:
    definition = custom_endpoint_definition(
        inputs={
            "first_frame": {"source": "start_image", "encoding": "url"},
            "refs": {"source": "reference_images", "encoding": "url"},
        },
        capabilities={"first_frame": True, "max_reference_images": 4},
    )
    definition["submit"]["body"] = {
        "model": "{{ model }}",
        "prompt": "{{ prompt }}",
        "first_image_url": "{{ inputs.first_frame }}",
        "reference_urls": [{"$each": {"in": "inputs.refs", "as": "ref", "item": "{{ ref }}"}}],
    }
    return definition


def _url_image_definition() -> dict[str, Any]:
    definition = image_endpoint_definition(
        inputs={"refs": {"source": "reference_images", "encoding": "url"}},
        capabilities={"text_to_image": True, "image_to_image": True, "max_reference_images": 4},
    )
    definition["submit"]["body"] = {
        "model": "{{ model }}",
        "prompt": "{{ prompt }}",
        "images": [{"$each": {"in": "inputs.refs", "as": "ref", "item": "{{ ref }}"}}],
    }
    return definition


async def test_formal_object_direct_presign_video_and_image_zero_get_zero_put(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
    bucket_store: _MemoryBucket,
):
    conn_id = await _configure_s3(session_factory)
    _project_path, evicted_formal = await _seed_formal_project_image(
        tmp_path, session_factory, bucket_store, conn_id=conn_id, evict_local=True
    )
    assert not evicted_formal.exists()
    bucket_store.calls.clear()

    video_backend = DeclarativeVideoBackend(
        api_key="sk-test",
        base_url="https://api.example.com",
        model="vid-1",
        definition=_url_video_definition(),
        provider="custom-1",
        external_image_session_factory=session_factory,
    )
    captured_video_body: dict[str, Any] = {}
    with capture_http() as router:

        def _submit_video(request: httpx2.Request) -> httpx2.Response:
            captured_video_body.update(json.loads(request.content))
            return httpx2.Response(200, json={"task_id": "job-v1"})

        router.post("https://api.example.com/v1/video/create").mock(side_effect=_submit_video)
        router.get("https://api.example.com/v1/video/fetch/job-v1").mock(
            return_value=httpx2.Response(200, json={"status": "completed", "video_url": "https://cdn.example/out.mp4"})
        )
        router.get("https://cdn.example/out.mp4").mock(return_value=httpx2.Response(200, content=b"mp4-bytes"))

        await video_backend.generate(
            VideoGenerationRequest(
                prompt="sail away",
                output_path=tmp_path / "out.mp4",
                start_image=evicted_formal,
                task_id="task-v1",
            )
        )

    assert captured_video_body["first_image_url"].startswith(
        f"https://{BUCKET}.s3.example/objects/formal/scene_E1S01.png?"
    )
    assert [op for op, _, _ in bucket_store.calls if op in ("get", "put")] == []
    assert [op for op, _, _ in bucket_store.calls if op == "presign"] == ["presign"]

    async with session_factory() as session:
        leases = list((await session.execute(select(ExternalImageLease))).scalars())
        assert len(leases) == 1
        assert leases[0].holder_key == "task:task-v1"
        assert leases[0].mode == "formal_object"
        assert leases[0].outcome == "settled"
        refs = list((await session.execute(select(FormalObjectRef))).scalars())
        assert {ref.project_name for ref in refs} == {"demo_project", "task:task-v1"}

    stats = await sweep_external_image_leases(session_factory, now=utc_now() + timedelta(hours=2))
    assert stats.formal_refs_released == 1

    bucket_store.calls.clear()
    image_backend = DeclarativeImageBackend(
        api_key="sk-test",
        base_url="https://api.example.com",
        model="img-1",
        definition=_url_image_definition(),
        provider="custom-1",
        external_image_session_factory=session_factory,
    )
    captured_image_body: dict[str, Any] = {}
    with capture_http() as router:

        def _submit_image(request: httpx2.Request) -> httpx2.Response:
            captured_image_body.update(json.loads(request.content))
            return httpx2.Response(200, json={"data": [{"task_id": "job-i1"}]})

        router.post("https://api.example.com/v1/images/generations").mock(side_effect=_submit_image)
        router.get("https://api.example.com/v1/tasks/job-i1").mock(
            return_value=httpx2.Response(
                200,
                json={
                    "data": {"status": "completed", "result": {"images": [{"url": ["https://cdn.example/out.png"]}]}}
                },
            )
        )
        router.get("https://cdn.example/out.png").mock(return_value=httpx2.Response(200, content=PNG_BYTES))

        await image_backend.generate(
            ImageGenerationRequest(
                prompt="repaint",
                output_path=tmp_path / "out.png",
                reference_images=[ReferenceImage(path=str(evicted_formal))],
            )
        )

    assert captured_image_body["images"][0].startswith(f"https://{BUCKET}.s3.example/objects/formal/scene_E1S01.png?")
    assert [op for op, _, _ in bucket_store.calls if op in ("get", "put")] == []


async def test_prefer_image_url_overrides_data_uri_only_and_keeps_base64_inline(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
):
    await _configure_s3(session_factory)
    img_path = tmp_path / "local.png"
    img_path.write_bytes(PNG_BYTES)

    definition = custom_endpoint_definition(
        inputs={
            "first": {"source": "start_image", "encoding": "data_uri"},
            "tail": {"source": "end_image", "encoding": "base64"},
        },
        capabilities={"first_frame": True, "last_frame": True},
    )
    definition["submit"]["body"] = {
        "model": "{{ model }}",
        "prompt": "{{ prompt }}",
        "first": "{{ inputs.first }}",
        "tail": "{{ inputs.tail }}",
    }
    base_backend = DeclarativeVideoBackend(
        api_key="sk-test",
        base_url="https://api.example.com",
        model="vid-1",
        definition=definition,
        provider="custom-1",
        external_image_session_factory=session_factory,
    )
    wrapped = CustomVideoBackend(provider_id="custom-1", delegate=base_backend, model="vid-1")
    assert wrapped.image_input_uses_url("start_image") is False
    assert wrapped.image_input_uses_url("end_image") is False

    overridden = wrapped.with_prefer_image_url(True)
    assert overridden.image_input_uses_url("start_image") is True
    assert overridden.image_input_uses_url("end_image") is False

    captured: dict[str, Any] = {}
    with capture_http() as router:
        router.post("https://api.example.com/v1/video/create").mock(
            side_effect=lambda req: (
                captured.update(json.loads(req.content)),
                httpx2.Response(200, json={"task_id": "j1"}),
            )[1]
        )
        router.get("https://api.example.com/v1/video/fetch/j1").mock(
            return_value=httpx2.Response(200, json={"status": "completed", "video_url": "https://cdn.example/v.mp4"})
        )
        router.get("https://cdn.example/v.mp4").mock(return_value=httpx2.Response(200, content=b"mp4"))

        await overridden.generate(
            VideoGenerationRequest(
                prompt="hi",
                output_path=tmp_path / "v.mp4",
                start_image=img_path,
                end_image=img_path,
                task_id="task-override",
            )
        )

    assert captured["first"].startswith(f"https://{BUCKET}.s3.example/")
    assert base64.b64decode(captured["tail"], validate=True) == PNG_BYTES


async def test_asset_uri_priority_and_selective_supply_readiness(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
):
    img1 = tmp_path / "a.png"
    img2 = tmp_path / "b.png"
    img1.write_bytes(PNG_BYTES)
    img2.write_bytes(PNG_BYTES)

    backend = DeclarativeVideoBackend(
        api_key="sk-test",
        base_url="https://api.example.com",
        model="vid-1",
        definition=_url_video_definition(),
        provider="custom-1",
        external_image_session_factory=session_factory,
    )

    captured: list[dict[str, Any]] = []
    with capture_http() as router:
        router.post("https://api.example.com/v1/video/create").mock(
            side_effect=lambda req: (
                captured.append(json.loads(req.content)),
                httpx2.Response(200, json={"task_id": "j1"}),
            )[1]
        )
        router.get("https://api.example.com/v1/video/fetch/j1").mock(
            return_value=httpx2.Response(200, json={"status": "completed", "video_url": "https://cdn.example/v.mp4"})
        )
        router.get("https://cdn.example/v.mp4").mock(return_value=httpx2.Response(200, content=b"mp4"))

        await backend.generate(VideoGenerationRequest(prompt="t2v", output_path=tmp_path / "t2v.mp4"))
        await backend.generate(
            VideoGenerationRequest(
                prompt="all assets",
                output_path=tmp_path / "a.mp4",
                reference_images=[img1],
                reference_image_asset_uris=["asset://volc-123"],
            )
        )

    assert "first_image_url" not in captured[0]
    assert captured[1]["reference_urls"] == ["asset://volc-123"]

    with capture_http() as router:
        route = router.post("https://api.example.com/v1/video/create").mock(
            return_value=httpx2.Response(200, json={"task_id": "should-not-run"})
        )
        with pytest.raises(ExternalImageSupplyUnavailableError):
            await backend.generate(
                VideoGenerationRequest(prompt="needs url", output_path=tmp_path / "x.mp4", start_image=img1)
            )
        assert route.call_count == 0

    await _configure_s3(session_factory)
    mixed_body: dict[str, Any] = {}
    with capture_http() as router:
        router.post("https://api.example.com/v1/video/create").mock(
            side_effect=lambda req: (
                mixed_body.update(json.loads(req.content)),
                httpx2.Response(200, json={"task_id": "j2"}),
            )[1]
        )
        router.get("https://api.example.com/v1/video/fetch/j2").mock(
            return_value=httpx2.Response(200, json={"status": "completed", "video_url": "https://cdn.example/v.mp4"})
        )
        router.get("https://cdn.example/v.mp4").mock(return_value=httpx2.Response(200, content=b"mp4"))

        await backend.generate(
            VideoGenerationRequest(
                prompt="mixed",
                output_path=tmp_path / "m.mp4",
                reference_images=[img1, img2],
                reference_image_asset_uris=["asset://volc-123", None],
                task_id="task-mixed",
            )
        )

    assert mixed_body["reference_urls"][0] == "asset://volc-123"
    assert mixed_body["reference_urls"][1].startswith(f"https://{BUCKET}.s3.example/")


async def test_media_generator_skips_compression_for_url_slots_on_evicted_formal_object(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
    bucket_store: _MemoryBucket,
):
    conn_id = await _configure_s3(session_factory)
    project_path, evicted_formal = await _seed_formal_project_image(
        tmp_path, session_factory, bucket_store, conn_id=conn_id, evict_local=True
    )
    bucket_store.calls.clear()

    delegate = DeclarativeImageBackend(
        api_key="sk-test",
        base_url="https://api.example.com",
        model="img-1",
        definition=_url_image_definition(),
        provider="custom-1",
        external_image_session_factory=session_factory,
    )
    wrapped = CustomImageBackend(provider_id="custom-1", delegate=delegate, model="img-1")
    generator = MediaGenerator(
        project_path=project_path,
        image_backend=wrapped,
        image_provider_id="custom-1",
    )
    generator.ledger = Ledger(session_factory=session_factory)

    captured: dict[str, Any] = {}
    with capture_http() as router:
        router.post("https://api.example.com/v1/images/generations").mock(
            side_effect=lambda req: (
                captured.update(json.loads(req.content)),
                httpx2.Response(200, json={"data": [{"task_id": "img-j1"}]}),
            )[1]
        )
        router.get("https://api.example.com/v1/tasks/img-j1").mock(
            return_value=httpx2.Response(
                200,
                json={
                    "data": {"status": "completed", "result": {"images": [{"url": ["https://cdn.example/out.png"]}]}}
                },
            )
        )
        router.get("https://cdn.example/out.png").mock(return_value=httpx2.Response(200, content=PNG_BYTES))

        out_path, version = await generator.generate_image_async(
            prompt="edit from url",
            resource_type="storyboards",
            resource_id="E1S02",
            reference_images=[evicted_formal],
        )

    assert out_path.is_file()
    assert version >= 1
    assert captured["images"][0].startswith(f"https://{BUCKET}.s3.example/objects/formal/scene_E1S01.png?")
    assert [op for op, _, _ in bucket_store.calls if op in ("get", "put")] == []


async def test_trial_run_issues_lease_redacts_tokens_and_cleans_up_public_relay(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
):
    data_root = tmp_path / "data_root"
    async with session_factory() as session:
        await set_public_base_url(session, "https://public.arcreel.test")
        await session.commit()

    manager = TrialRunManager(
        root=tmp_path / "trial_runs",
        ledger=Ledger(session_factory=session_factory),
        read_poll_timeout=lambda: _fixed_timeout(),
        session_factory=session_factory,
        data_root=data_root,
    )
    definition = _url_video_definition()
    params = EndpointTestParameters(model="vid-url", prompt="trial", duration_seconds=5)
    creds = EndpointTestCredentials(base_url="https://relay.test", api_key="sk-secret-1234")
    target = declarative_target(definition, creds, params)

    staged_img = tmp_path / "upload.png"
    staged_img.write_bytes(PNG_BYTES)
    captured_url: list[str] = []

    with capture_http() as router:

        def _submit(request: httpx2.Request) -> httpx2.Response:
            body = json.loads(request.content)
            url = body["first_image_url"]
            captured_url.append(url)
            return httpx2.Response(200, json={"task_id": "trial-job-1", "echo_input_url": url})

        router.post("https://relay.test/v1/video/create").mock(side_effect=_submit)
        router.get("https://relay.test/v1/video/fetch/trial-job-1").mock(
            return_value=httpx2.Response(
                200,
                json={
                    "status": "completed",
                    "video_url": "https://relay.test/out.mp4",
                    "signed_url": "https://store.test/a?X-Amz-Signature=fixture-123",
                    "debug_url": "https://public.arcreel.test/api/v1/external-image-relay/abc.png?token=leaked-tok",
                },
            )
        )
        router.get("https://relay.test/out.mp4").mock(return_value=httpx2.Response(200, content=b"video-bytes"))

        run = await manager.start(target, params, assets={"start_image": staged_img})
        finished = await manager.wait(run.id)

    assert finished is not None
    assert finished.status is TrialRunStatus.SUCCEEDED
    assert len(captured_url) == 1
    sent_url = captured_url[0]
    parsed = urlsplit(sent_url)
    token = parse_qs(parsed.query)["token"][0]
    filename = parsed.path.rsplit("/", 1)[-1]

    serialized = json.dumps(finished.to_payload(), ensure_ascii=False)
    assert token not in serialized
    assert "leaked-tok" not in serialized

    staged_img.unlink()
    async with session_factory() as session:
        status, payload = await verify_and_read_public_relay(
            session, filename=filename, token=token, data_root=data_root
        )
        assert status == "ok"
        assert payload is not None
        assert payload.data == PNG_BYTES

        leases = list((await session.execute(select(ExternalImageLease))).scalars())
        assert len(leases) == 1
        ledger_body = json.dumps((await session.scalars(select(ApiCall.last_provider_response))).one())
        assert "debug_url" in ledger_body
        assert all(value not in ledger_body for value in (token, "leaked-tok", "fixture-123"))
        assert leases[0].holder_key == f"trial_run:{run.id}"
        assert leases[0].outcome == "settled"

    stats = await sweep_external_image_leases(session_factory, data_root=data_root, now=utc_now() + timedelta(hours=2))
    assert stats.public_relays_deleted == 1


async def test_trial_run_submit_rejection_redacts_error_and_marks_lease_rejected(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
):
    await _configure_s3(session_factory)
    manager = TrialRunManager(
        root=tmp_path / "trial_runs",
        ledger=Ledger(session_factory=session_factory),
        read_poll_timeout=lambda: _fixed_timeout(),
        session_factory=session_factory,
    )
    definition = _url_video_definition()
    params = EndpointTestParameters(model="vid-url", prompt="trial-reject", duration_seconds=5)
    creds = EndpointTestCredentials(base_url="https://relay.test", api_key="sk-secret-1234")
    target = declarative_target(definition, creds, params)

    staged_img = tmp_path / "upload.png"
    staged_img.write_bytes(PNG_BYTES)
    captured_url: list[str] = []

    with capture_http() as router:

        def _reject(request: httpx2.Request) -> httpx2.Response:
            url = json.loads(request.content)["first_image_url"]
            captured_url.append(url)
            return httpx2.Response(400, json={"error": {"message": f"failed to fetch {url}"}})

        router.post("https://relay.test/v1/video/create").mock(side_effect=_reject)

        run = await manager.start(target, params, assets={"start_image": staged_img})
        finished = await manager.wait(run.id)

    assert finished is not None
    assert finished.status is TrialRunStatus.FAILED
    assert captured_url
    assert "secret-sig-" not in (finished.error or "")
    assert "secret-sig-" not in json.dumps(finished.to_payload(), ensure_ascii=False)

    async with session_factory() as session:
        leases = list((await session.execute(select(ExternalImageLease))).scalars())
        assert len(leases) == 1
        assert leases[0].holder_key == f"trial_run:{run.id}"
        assert leases[0].outcome == "rejected"


async def _fixed_timeout() -> int:
    return 600


async def test_declarative_unreadable_2xx_submit_and_poll_failure_mark_lease_ambiguous(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
):
    """HTTP 200 响应缺少 task_id 与提交后轮询失败均不得误标为 rejected / settled，须保留为 ambiguous。"""
    await _configure_s3(session_factory)
    definition = _url_video_definition()
    frame = tmp_path / "start.png"
    frame.write_bytes(PNG_BYTES)

    backend = DeclarativeVideoBackend(
        definition=definition,
        base_url="https://relay.test",
        api_key="sk-test",
        model="vid-url",
        provider="custom-url",
        external_image_session_factory=session_factory,
    )

    from lib.custom_provider.declarative_backend import DeclarativeRuntimeError

    with capture_http() as router:
        router.post("https://relay.test/v1/video/create").mock(
            return_value=httpx2.Response(200, json={"unexpected": 1})
        )
        with pytest.raises(DeclarativeRuntimeError):
            await backend.generate(
                VideoGenerationRequest(
                    prompt="missing task id",
                    output_path=tmp_path / "out1.mp4",
                    start_image=frame,
                    task_id="task-bad-2xx",
                )
            )

    from tests.fakes import bounded_poll_clock

    with capture_http() as router, bounded_poll_clock():
        router.post("https://relay.test/v1/video/create").mock(
            return_value=httpx2.Response(200, json={"task_id": "job-poll-500"})
        )
        poll_route = router.get("https://relay.test/v1/video/fetch/job-poll-500").mock(
            return_value=httpx2.Response(500, json={"error": "transient"})
        )
        with pytest.raises((DeclarativeRuntimeError, httpx2.HTTPStatusError, TimeoutError)):
            await backend.generate(
                VideoGenerationRequest(
                    prompt="poll failure",
                    output_path=tmp_path / "out2.mp4",
                    start_image=frame,
                    task_id="task-poll-err",
                    poll_timeout_seconds=1,
                )
            )
        assert poll_route.called

    async with session_factory() as session:
        leases = list((await session.execute(select(ExternalImageLease).order_by(ExternalImageLease.id))).scalars())
        assert len(leases) == 2
        assert leases[0].holder_id == "task-bad-2xx"
        assert leases[0].outcome == "ambiguous"
        assert leases[1].holder_id == "task-poll-err"
        assert leases[1].outcome == "ambiguous"


def test_mixed_url_and_base64_on_same_slot_keeps_inline_compression_enabled():
    """同一槽位同时绑定 url 与 base64 时，仍需外部 URL 供给但不跳过 8 MiB 内联压缩。"""
    definition = {
        "schema_version": "1.2.0",
        "media_type": "image",
        "inputs": {
            "ref_urls": {"source": "reference_images", "encoding": "url"},
            "ref_b64": {"source": "reference_images", "encoding": "base64"},
        },
        "submit": {
            "method": "POST",
            "path": "/v1/images",
            "body": {"urls": "{{ inputs.ref_urls }}", "b64": "{{ inputs.ref_b64 }}"},
            "extract": {"task_id": "$.id"},
        },
        "poll": {
            "method": "GET",
            "path": "/v1/images/{{ job_id }}",
            "status_path": "$.status",
            "status_map": {"succeeded": ["ok"], "failed": ["err"]},
            "extract": {"image_url": "$.url"},
        },
    }
    backend = DeclarativeImageBackend(
        definition=definition,
        base_url="https://relay.test",
        api_key="sk-test",
        model="img-mix",
        provider="custom-mix",
    )
    assert backend.image_input_uses_url("reference_images") is True
    assert backend.image_input_skips_inline_compression("reference_images") is False


@pytest.mark.parametrize("media", ["image", "video"])
@pytest.mark.parametrize(
    ("timed_out", "status", "expected"),
    [(True, 400, "ambiguous"), (True, 200, "ambiguous"), (False, 400, "rejected"), (False, 200, "settled")],
)
async def test_cross_attempt_submit_lease(tmp_path, session_factory, media, timed_out, status, expected):
    from tests.fakes import bounded_poll_clock

    await _configure_s3(session_factory)
    ref = tmp_path / "ref.png"
    ref.write_bytes(PNG_BYTES)
    options = {
        "api_key": "fixture",
        "model": "model",
        "provider": "custom-url",
        "base_url": "https://relay.test",
        "external_image_session_factory": session_factory,
    }
    if media == "image":
        backend = DeclarativeImageBackend(definition=_url_image_definition(), **options)
        request = ImageGenerationRequest(
            prompt="cat", output_path=tmp_path / "out.png", reference_images=[ReferenceImage(path=str(ref))]
        )
        submit_body = {"data": [{"task_id": "job"}]}
        poll_url = "https://relay.test/v1/tasks/job"
        poll_body = {"data": {"status": "completed", "result": {"images": [{"url": ["https://cdn.test/out"]}]}}}
    else:
        backend = DeclarativeVideoBackend(definition=_url_video_definition(), **options)
        request = VideoGenerationRequest(prompt="cat", output_path=tmp_path / "out.mp4", start_image=ref)
        submit_body = {"task_id": "job"}
        poll_url = "https://relay.test/v1/video/fetch/job"
        poll_body = {"status": "completed", "video_url": "https://cdn.test/out"}
    with capture_http() as router, bounded_poll_clock():
        replies = [httpx2.ReadTimeout("timeout")] if timed_out else []
        post = router.post().mock(
            side_effect=[
                *replies,
                httpx2.Response(status, json=submit_body if status == 200 else {"error": "rejected"}),
            ]
        )
        if status == 200:
            router.get(poll_url).mock(return_value=httpx2.Response(200, json=poll_body))
            router.get("https://cdn.test/out").mock(
                return_value=httpx2.Response(200, content=PNG_BYTES if media == "image" else b"mp4")
            )
            await backend.generate(request)
            assert request.output_path.is_file()
        else:
            with pytest.raises(httpx2.HTTPStatusError):
                await backend.generate(request)
    assert post.call_count == 1 + int(timed_out)
    async with session_factory() as session:
        assert (await session.scalars(select(ExternalImageLease.outcome))).one() == expected
