"""KlingImageBackend 单元测试（capture_http() 在 transport 层拦截，不打真实 HTTP）。

覆盖：JWT / Bearer 双模式鉴权注入、请求体构建（文生图 / 图生图 image 数组 / api_model_name 别名）、
参考图完整传输与单图超量拒绝、缺失参考图 fail-loud、日志脱敏、submit→轮询→取 image_url→下载端到端、
失败终态、多图取首张。
"""

import base64
import json
import re
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import httpx2
import jwt
import pytest

from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.backend_assembly.specs import get_provider_spec
from lib.backends.image_backends import create_backend, get_registered_backends
from lib.backends.image_backends.base import (
    ImageCapability,
    ImageCapabilityError,
    ImageGenerationRequest,
    ImageRequestFacts,
    ReferenceImage,
)
from lib.backends.image_backends.kling import KlingImageBackend, KlingSingleImageBackend
from lib.backends.image_capabilities import gate_image_request
from lib.backends.providers import PROVIDER_KLING
from lib.config.registry import PROVIDER_REGISTRY
from lib.custom_provider.backends import CustomImageBackend
from lib.custom_provider.endpoints import endpoint_reference_image_limit, get_endpoint_spec
from lib.video_runtime.builtin import build_builtin_backend
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock
from tests.http_capture import HttpMockRoute, capture_http, only_request, request_json

_SECRET = "s" * 40
_GENERATIONS_URL = "https://api-beijing.klingai.com/v1/images/generations"


class _KlingImageRoutes(NamedTuple):
    """Kling 图像的三条出站流量：建任务、任务轮询、成图下载。"""

    submit: HttpMockRoute
    poll: HttpMockRoute
    download: HttpMockRoute


@contextmanager
def _kling_image_api() -> Generator[_KlingImageRoutes]:
    with capture_http() as router:
        yield _KlingImageRoutes(
            submit=router.post(_GENERATIONS_URL),
            poll=router.get(url__regex=rf"^{re.escape(_GENERATIONS_URL)}/[^/]+$"),
            download=router.get(url__regex=r"^https://x/"),
        )


def _resp(json_body: dict, status_code: int = 200) -> httpx2.Response:
    return httpx2.Response(status_code, json=json_body)


def _submit(task_id: str = "t-1") -> dict:
    return {"code": 0, "message": "SUCCEED", "data": {"task_id": task_id, "task_status": "submitted"}}


def _query(status: str, urls: list[str] | None = None, status_msg: str = "") -> dict:
    data: dict = {"task_id": "t-1", "task_status": status, "task_status_msg": status_msg}
    if urls:
        data["task_result"] = {"images": [{"index": i, "url": u} for i, u in enumerate(urls)]}
    return {"code": 0, "message": "SUCCEED", "data": data}


def _mount_succeed(routes: _KlingImageRoutes, *, task_id: str = "t-1", content: bytes = b"png-bytes") -> None:
    routes.submit.mock(return_value=_resp(_submit(task_id)))
    routes.poll.mock(return_value=_resp(_query("succeed", urls=["https://x/final.png"])))
    routes.download.mock(return_value=httpx2.Response(200, content=content))


def _jwt_backend(model: str | None = None, api_model_name: str | None = None) -> KlingImageBackend:
    return KlingImageBackend(
        auth_mode="jwt", access_key="ak-1", secret_key=_SECRET, model=model, api_model_name=api_model_name
    )


def _bearer_backend(model: str | None = None) -> KlingImageBackend:
    return KlingImageBackend(auth_mode="bearer", api_key="static-key", model=model)


def _request(tmp_path: Path, **overrides) -> ImageGenerationRequest:
    kwargs: dict = {
        "prompt": "a hero portrait",
        "output_path": tmp_path / "out.png",
        "aspect_ratio": "9:16",
    }
    kwargs.update(overrides)
    return ImageGenerationRequest(**kwargs)


def _ref(tmp_path: Path, name: str) -> ReferenceImage:
    p = tmp_path / name
    p.write_bytes(image_bytes(sum(name.encode())))
    return ReferenceImage(path=str(p))


class TestConstructionAndCapabilities:
    def test_name_default_model_and_capabilities(self):
        b = _jwt_backend()
        assert b.name == PROVIDER_KLING
        assert b.model == "kling-image-o1"
        assert b.capabilities == {ImageCapability.TEXT_TO_IMAGE, ImageCapability.IMAGE_TO_IMAGE}
        assert _jwt_backend("kling-v3-omni-image", api_model_name="kling-v3-omni").model == "kling-v3-omni-image"

    @pytest.mark.parametrize(
        ("kwargs", "pattern"),
        [
            ({"auth_mode": "jwt", "access_key": "ak", "secret_key": None}, r"Access Key 与 Secret Key"),
            ({"auth_mode": "bearer", "api_key": None}, r"请填写可灵 Kling 的 API Key"),
            ({"auth_mode": "oauth", "api_key": "k"}, r"未知 Kling auth_mode"),
        ],
    )
    def test_invalid_auth_config_raises(self, kwargs: dict, pattern: str):
        with pytest.raises(ValueError, match=pattern):
            KlingImageBackend(**kwargs)

    def test_kling_image_backend_registered(self):
        assert PROVIDER_KLING in get_registered_backends()
        backend = create_backend(PROVIDER_KLING, auth_mode="jwt", access_key="ak", secret_key=_SECRET)
        assert isinstance(backend, KlingImageBackend)


class TestGenerateWireAndLifecycle:
    @pytest.mark.parametrize(
        ("model", "api_model_name", "expected_wire_model"),
        [
            ("kling-v3-omni-image", "kling-v3-omni", "kling-v3-omni"),
            ("kling-image-o1", None, "kling-image-o1"),
            (None, None, "kling-image-o1"),
        ],
    )
    async def test_api_model_name_and_t2i_payload(
        self, tmp_path: Path, model: str | None, api_model_name: str | None, expected_wire_model: str
    ):
        with _kling_image_api() as routes:
            _mount_succeed(routes)
            await _jwt_backend(model, api_model_name=api_model_name).generate(_request(tmp_path))
            payload = request_json(only_request(routes.submit))

        assert payload["model_name"] == expected_wire_model
        assert payload["aspect_ratio"] == "9:16"
        assert payload["n"] == 1
        assert "image" not in payload

    async def test_i2i_sends_all_raw_base64_references_and_redacts_logs(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ):
        refs = [_ref(tmp_path, f"r{i}.png") for i in range(12)]
        first_b64 = base64.b64encode((tmp_path / "r0.png").read_bytes()).decode()
        secret_prompt = "secret-hero-prompt-never-log"
        backend = _jwt_backend()
        assert await backend.reference_image_limit() is None

        with _kling_image_api() as routes, caplog.at_level("INFO"):
            _mount_succeed(routes)
            await backend.generate(_request(tmp_path, prompt=secret_prompt, reference_images=refs))
            payload = request_json(only_request(routes.submit))

        assert isinstance(payload["image"], list)
        assert len(payload["image"]) == 12
        assert all(isinstance(u, str) and u and not u.startswith("data:") for u in payload["image"])
        assert first_b64 not in caplog.text
        assert secret_prompt not in caplog.text
        assert "'reference_count': 12" in caplog.text
        assert f"'prompt_len': {len(secret_prompt)}" in caplog.text

    @pytest.mark.parametrize(
        ("bad_path", "expected_names"),
        [("nope.png", "nope.png"), (".", "#1")],
    )
    async def test_unreadable_reference_fails_before_submit(self, tmp_path: Path, bad_path: str, expected_names: str):
        path_str = "." if bad_path == "." else str(tmp_path / bad_path)
        with _kling_image_api() as routes, pytest.raises(ImageCapabilityError) as exc:
            await _jwt_backend().generate(_request(tmp_path, reference_images=[ReferenceImage(path=path_str)]))
        assert exc.value.code == "image_reference_images_unreadable"
        assert exc.value.params["names"] == expected_names
        assert routes.submit.call_count == 0

    async def test_submit_poll_download(self, tmp_path: Path):
        with _kling_image_api() as routes, bounded_poll_clock():
            routes.submit.mock(return_value=_resp(_submit("task-9")))
            routes.poll.mock(
                side_effect=[
                    _resp(_query("processing")),
                    _resp(_query("succeed", urls=["https://x/final.png"])),
                ]
            )
            routes.download.mock(return_value=httpx2.Response(200, content=b"png-bytes"))

            result = await _jwt_backend().generate(_request(tmp_path))

            assert only_request(routes.submit).url.path == "/v1/images/generations"
            assert routes.poll.calls.last.request.url.path == "/v1/images/generations/task-9"

        assert result.provider == PROVIDER_KLING
        assert result.image_uri == "https://x/final.png"
        assert result.image_path.read_bytes() == b"png-bytes"
        assert result.usage is not None
        assert result.usage.dimensions == {}
        assert result.usage.quantities == {"output_images": 1, "input_images": 0}

    async def test_multiple_images_takes_first(self, tmp_path: Path):
        with _kling_image_api() as routes:
            routes.submit.mock(return_value=_resp(_submit()))
            routes.poll.mock(return_value=_resp(_query("succeed", urls=["https://x/1.png", "https://x/2.png"])))
            routes.download.mock(return_value=httpx2.Response(200, content=b""))

            result = await _jwt_backend().generate(_request(tmp_path))

            assert str(only_request(routes.download).url) == "https://x/1.png"

        assert result.image_uri == "https://x/1.png"

    async def test_jwt_and_bearer_auth_headers_on_submit(self, tmp_path: Path):
        with _kling_image_api() as routes:
            _mount_succeed(routes)
            await _jwt_backend().generate(_request(tmp_path))
            submit_req = only_request(routes.submit)
            assert submit_req.headers["Content-Type"] == "application/json"
            token = submit_req.headers["Authorization"].removeprefix("Bearer ")
            assert "authorization" not in {k.lower() for k in only_request(routes.download).headers}

        claims = jwt.decode(token, _SECRET, algorithms=["HS256"], options={"verify_exp": False})
        assert claims["iss"] == "ak-1"

        with _kling_image_api() as routes:
            _mount_succeed(routes)
            await _bearer_backend().generate(_request(tmp_path))
            assert only_request(routes.submit).headers["Authorization"] == "Bearer static-key"

    async def test_failed_status_raises(self, tmp_path: Path):
        with _kling_image_api() as routes:
            routes.submit.mock(return_value=_resp(_submit()))
            routes.poll.mock(return_value=_resp(_query("failed", status_msg="content rejected")))

            with pytest.raises(RuntimeError, match="content rejected"):
                await _jwt_backend().generate(_request(tmp_path))

            assert routes.download.call_count == 0

    async def test_http_error_raises_and_no_retry_on_4xx(self, tmp_path: Path):
        with _kling_image_api() as routes, bounded_poll_clock():
            routes.submit.mock(return_value=httpx2.Response(400, text="Bad Request"))

            with pytest.raises(httpx2.HTTPStatusError):
                await _jwt_backend().generate(_request(tmp_path))

            assert routes.submit.call_count == 1


@pytest.mark.parametrize("endpoint", ["kling-image", "kling-image-single"])
@pytest.mark.parametrize("auth", ["jwt", "bearer", "custom"])
@pytest.mark.parametrize("with_reference", [False, True])
@pytest.mark.parametrize(
    ("model", "image_size", "resolution"),
    [
        ("kling-v3", "1K", "1k"),
        ("kling-v3", "2K", "2k"),
        ("kling-v3-omni", "1K", "1k"),
        ("kling-v3-omni", "2K", "2k"),
        ("kling-v3-omni", "4K", "4k"),
        ("kling-image-o1", "1K", "1k"),
        ("kling-image-o1", "2K", "2k"),
        ("kling-image-o1", "2k", "2k"),
        ("kling-image-o1", None, None),
    ],
)
async def test_endpoint_request_shape_and_input_metering(
    tmp_path: Path, endpoint: str, auth: str, with_reference: bool, model: str, image_size: str | None, resolution
):
    if auth == "custom":
        provider = SimpleNamespace(
            provider_id="custom-test", api_key="static-key", base_url="https://api-beijing.klingai.com"
        )
        backend = get_endpoint_spec(endpoint).build_backend(provider, model)
    else:
        credentials = {"access_key": "ak-1", "secret_key": _SECRET} if auth == "jwt" else {"api_key": "static-key"}
        backend = build_builtin_backend(
            get_provider_spec("kling", "image", endpoint),
            LoadedConfig(credentials=credentials, provider_meta=PROVIDER_REGISTRY["kling"], rate_limiter=None),
            model,
        )
    refs = [_ref(tmp_path, "a.png")] if with_reference else []
    with _kling_image_api() as routes:
        _mount_succeed(routes)
        result = await backend.generate(_request(tmp_path, reference_images=refs, image_size=image_size))
        payload = json.loads(only_request(routes.submit).content)

    assert payload["model_name"] == model
    if resolution is None:
        assert "resolution" not in payload
    else:
        assert payload["resolution"] == resolution
    dimensions = {"resolution": resolution.upper()} if resolution else {}
    assert result.usage is not None
    assert result.usage.dimensions == dimensions
    estimate = KlingImageBackend.estimate_usage(
        ImageRequestFacts(model=model, aspect_ratio="9:16", image_size=image_size, reference_count=int(with_reference))
    )
    assert estimate == result.usage
    if with_reference:
        encoded = base64.b64encode((tmp_path / "a.png").read_bytes()).decode()
        assert payload["image"] == (encoded if endpoint == "kling-image-single" else [encoded])
    else:
        assert "image" not in payload
    assert result.image_path.read_bytes() == b"png-bytes"
    assert result.usage.quantities == {"output_images": 1, "input_images": int(with_reference)}
    expected_limit = 1 if endpoint == "kling-image-single" else None
    assert await backend.reference_image_limit() == expected_limit
    assert endpoint_reference_image_limit(get_endpoint_spec(endpoint)) == expected_limit


async def test_single_image_rejects_multiple_references_before_submit(tmp_path: Path):
    base = KlingSingleImageBackend(auth_mode="bearer", api_key="test-bearer")
    refs = [_ref(tmp_path, "a.png"), _ref(tmp_path, "b.png")]
    backend = CustomImageBackend(
        provider_id="custom-1",
        delegate=base,
        model=base.model,
        reference_limit_override=2,
    )
    await gate_image_request(backend, provider_id="custom-1", reference_count=2)
    with capture_http() as router, pytest.raises(ImageCapabilityError) as exc:
        await backend.generate(_request(tmp_path, reference_images=refs))

    assert exc.value.code == "image_reference_images_exceeded"
    assert exc.value.params["limit"] == 1
    assert exc.value.params["count"] == 2
    assert not router.calls
