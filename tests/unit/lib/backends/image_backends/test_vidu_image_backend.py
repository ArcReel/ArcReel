"""ViduImageBackend 单元测试 — 通过 public generate() + capture_http() 校验白名单、截断、错误映射与分辨率透传。"""

from pathlib import Path

import httpx2
import pytest

from lib.backends.http_status_errors import ProviderRejectedError
from lib.backends.image_backends.base import (
    ImageCapability,
    ImageGenerationRequest,
    ImageRequestFacts,
    ReferenceImage,
)
from lib.backends.image_backends.vidu import DEFAULT_MODEL, ViduImageBackend
from lib.backends.image_capabilities import gate_image_request
from lib.backends.image_errors import ImageCapabilityError
from lib.backends.providers import PROVIDER_VIDU
from lib.custom_provider.backends import CustomImageBackend
from tests.factories import image_bytes
from tests.http_capture import capture_http, only_request, request_json

_BASE_URL = "https://api.vidu.com/ent/v2"
_CREATE_URL = f"{_BASE_URL}/reference2image"
_POLL_URL = f"{_BASE_URL}/tasks/task-1/creations"
_DOWNLOAD_URL = "https://cdn.vidu.test/out.png"


def _mount_happy_path(router, *, content: bytes = b"vidu-png"):
    create = router.post(_CREATE_URL).respond(json={"task_id": "task-1", "credits": 4})
    router.get(_POLL_URL).respond(json={"state": "success", "creations": [{"url": _DOWNLOAD_URL}], "credits": 4})
    router.get(_DOWNLOAD_URL).mock(return_value=httpx2.Response(200, content=content))
    return create


class TestViduImageBackendBasics:
    async def test_defaults_capabilities_and_reference_limit(self):
        default_backend = ViduImageBackend(api_key="test-key")
        assert default_backend.name == PROVIDER_VIDU
        assert default_backend.model == DEFAULT_MODEL == "viduq2"
        assert default_backend.capabilities == {ImageCapability.TEXT_TO_IMAGE, ImageCapability.IMAGE_TO_IMAGE}
        assert await default_backend.reference_image_limit() == 7
        assert ViduImageBackend(api_key="test-key", model="viduq1").model == "viduq1"

    def test_estimate_usage_reports_resolution_only_when_requested(self):
        with_res = ViduImageBackend.estimate_usage(
            ImageRequestFacts(model="viduq2", aspect_ratio="9:16", image_size="2K", reference_count=3)
        )
        assert with_res.dimensions == {"resolution": "2K"}
        assert with_res.quantities == {"output_images": 1, "input_images": 3}

        without_res = ViduImageBackend.estimate_usage(ImageRequestFacts(model="viduq1", aspect_ratio="9:16"))
        assert without_res.dimensions == {}


class TestViduImageWireContract:
    @pytest.mark.parametrize(
        ("model", "aspect_ratio", "expected_sent"),
        [
            ("viduq1", "2:3", None),
            ("viduq1", "3:2", None),
            ("viduq1", "9:16", "9:16"),
            ("viduq2", "auto", "auto"),
        ],
    )
    async def test_aspect_ratio_whitelist_and_prompt_truncation(
        self, tmp_path: Path, model: str, aspect_ratio: str, expected_sent: str | None
    ):
        output = tmp_path / "out.png"
        long_prompt = "a" * 2500
        with capture_http() as router:
            create = _mount_happy_path(router)
            result = await ViduImageBackend(api_key="k", model=model, base_url=_BASE_URL).generate(
                ImageGenerationRequest(prompt=long_prompt, output_path=output, aspect_ratio=aspect_ratio)
            )

        body = request_json(only_request(create))
        assert len(body["prompt"]) == 2000
        assert body.get("aspect_ratio") == expected_sent
        assert result.image_path == output
        assert output.read_bytes() == b"vidu-png"

    async def test_q2_i2i_sends_data_uri_and_completes(self, tmp_path: Path):
        ref_file = tmp_path / "ref.png"
        ref_file.write_bytes(image_bytes())
        output = tmp_path / "out.png"
        with capture_http() as router:
            create = _mount_happy_path(router)
            result = await ViduImageBackend(api_key="k", model="viduq2", base_url=_BASE_URL).generate(
                ImageGenerationRequest(
                    prompt="hello",
                    output_path=output,
                    reference_images=[ReferenceImage(path=str(ref_file))],
                )
            )

        body = request_json(only_request(create))
        assert len(body["images"]) == 1
        assert body["images"][0].startswith("data:image/png;base64,")
        assert result.usage is not None
        assert result.usage.quantities == {"output_images": 1, "input_images": 1}

    async def test_sends_every_reference_above_the_channel_limit(self, tmp_path: Path):
        """覆盖放行的参考图全部进入建任务请求。"""
        refs = []
        for index in range(9):
            ref_path = tmp_path / f"r{index}.png"
            ref_path.write_bytes(image_bytes())
            refs.append(ReferenceImage(path=str(ref_path)))

        with capture_http() as router:
            route = router.post(_CREATE_URL).mock(
                return_value=httpx2.Response(400, json={"code": 1013, "message": "nope"})
            )
            base = ViduImageBackend(api_key="k", model="viduq2", base_url=_BASE_URL)
            backend = CustomImageBackend(
                provider_id="custom-1",
                delegate=base,
                model=base.model,
                reference_limit_override=9,
            )
            await gate_image_request(backend, provider_id="custom-1", reference_count=9)
            with pytest.raises(ProviderRejectedError):
                await backend.generate(
                    ImageGenerationRequest(prompt="x", output_path=tmp_path / "out.png", reference_images=refs)
                )

        assert len(request_json(only_request(route))["images"]) == 9

    @pytest.mark.parametrize(("model", "resolution"), [("viduq1", "2K"), ("viduq2", "8K")])
    async def test_resolution_is_sent_as_requested_and_upstream_rejection_is_readable(
        self, tmp_path: Path, model: str, resolution: str
    ):
        """档位以模型目录条目为准：越界值照发，由上游拒绝并以拒因摘要返回。"""
        with capture_http() as router:
            route = router.post(_CREATE_URL).mock(
                return_value=httpx2.Response(400, json={"code": 1013, "message": "resolution not supported"})
            )
            backend = ViduImageBackend(api_key="k", model=model, base_url=_BASE_URL)
            with pytest.raises(ProviderRejectedError) as ei:
                await backend.generate(
                    ImageGenerationRequest(prompt="x", output_path=tmp_path / "out.png", image_size=resolution)
                )

        assert request_json(only_request(route))["resolution"] == resolution
        assert ei.value.provider_reason == "1013: resolution not supported"


class TestViduImageCreateTaskHttpErrors:
    @pytest.mark.parametrize("status", [502, 504])
    async def test_gateway_error_retries_up_to_three_attempts(self, tmp_path: Path, poll_clock, status: int):
        backend = ViduImageBackend(api_key="k", base_url=_BASE_URL)
        with capture_http() as router:
            route = router.post(_CREATE_URL).respond(status)
            with pytest.raises(httpx2.HTTPStatusError) as caught:
                await backend.generate(ImageGenerationRequest(prompt="x", output_path=tmp_path / "out.png"))

        assert caught.value.response.status_code == status
        assert route.call_count == 3

    async def test_create_task_413_surfaces_httpstatuserror_no_retry(self, tmp_path: Path):
        backend = ViduImageBackend(api_key="k", model="viduq2", base_url=_BASE_URL)
        with capture_http() as router:
            route = router.post(_CREATE_URL).mock(return_value=httpx2.Response(413, text="Request Entity Too Large"))
            with pytest.raises(httpx2.HTTPStatusError) as ei:
                await backend.generate(ImageGenerationRequest(prompt="x", output_path=tmp_path / "out.png"))

        assert ei.value.response.status_code == 413
        assert route.call_count == 1

    async def test_rejection_body_becomes_a_redacted_provider_reason(self, tmp_path: Path):
        """4xx 与视频侧同路：消息去掉查询串，拒因摘要单独挂在异常上。"""
        with capture_http() as router:
            submit = router.post(_CREATE_URL).respond(
                400,
                json={
                    "code": 1013,
                    "message": "reference image is not readable: https://cdn.example/ref.png?sig=private-signature",
                },
            )
            backend = ViduImageBackend(api_key="k", model="viduq2", base_url=_BASE_URL)
            with pytest.raises(ProviderRejectedError) as ei:
                await backend.generate(ImageGenerationRequest(prompt="x", output_path=tmp_path / "out.png"))

        assert ei.value.response.status_code == 400
        assert submit.call_count == 1
        assert ei.value.provider_reason == "1013: reference image is not readable: https://cdn.example/ref.png"
        assert "private-signature" not in str(ei.value)

    async def test_corrupt_and_missing_references_are_reported_before_submission(self, tmp_path: Path):
        backend = ViduImageBackend(api_key="test", model="viduq2", base_url=_BASE_URL)
        corrupt = tmp_path / "broken.png"
        corrupt.write_bytes(b"bad")
        refs = [ReferenceImage(path=str(path)) for path in (corrupt, tmp_path / "gone.png")]
        with capture_http() as router, pytest.raises(ImageCapabilityError) as caught:
            await backend.generate(
                ImageGenerationRequest(prompt="p", reference_images=refs, output_path=tmp_path / "out.png")
            )
        assert caught.value.code == "image_reference_images_unreadable"
        assert caught.value.params["names"] == "broken.png, gone.png"
        assert not router.calls
