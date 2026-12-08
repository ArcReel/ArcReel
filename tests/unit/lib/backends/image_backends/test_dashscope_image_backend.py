"""DashScopeImageBackend 单元测试（capture_http() 捕获出站请求，同步端点）。"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx2
import pytest

from lib.backends.http_status_errors import ProviderRejectedError
from lib.backends.image_backends.base import (
    ImageCapability,
    ImageCapabilityError,
    ImageGenerationRequest,
    ReferenceImage,
)
from lib.backends.providers import PROVIDER_DASHSCOPE
from tests.factories import image_bytes
from tests.fakes import bounded_poll_clock
from tests.http_capture import HttpMockRoute, capture_http, only_request, request_json

_DEFAULT_HOST = "https://dashscope.aliyuncs.com"
_IMAGE_PATH = "/api/v1/services/aigc/multimodal-generation/generation"


def _img_response(url: str = "https://x/out.png") -> httpx2.Response:
    return httpx2.Response(200, json={"output": {"choices": [{"message": {"content": [{"image": url}]}}]}})


@contextmanager
def _generate_route(
    response: httpx2.Response,
    download: AsyncMock,
    *,
    host: str = _DEFAULT_HOST,
) -> Generator[HttpMockRoute]:
    """拦截建图 POST 并挡住产物下载，产出该路由供断言真实请求。"""
    with (
        capture_http() as router,
        patch("lib.backends.image_backends.dashscope.download_image_to_path", download),
    ):
        yield router.post(f"{host}{_IMAGE_PATH}").mock(return_value=response)


def _make_ref(tmp_path: Path, name: str) -> ReferenceImage:
    p = tmp_path / name
    p.write_bytes(image_bytes())
    return ReferenceImage(path=str(p))


def _sent_size(route: HttpMockRoute) -> str:
    return request_json(only_request(route))["parameters"]["size"]


class TestCapabilities:
    def test_qwen_image_20_t2i_and_i2i(self):
        from lib.backends.image_backends.dashscope import DashScopeImageBackend

        b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
        assert b.name == PROVIDER_DASHSCOPE
        assert b.capabilities == {ImageCapability.TEXT_TO_IMAGE, ImageCapability.IMAGE_TO_IMAGE}

    def test_wan_image_t2i_and_i2i(self):
        from lib.backends.image_backends.dashscope import DashScopeWanImageBackend

        b = DashScopeWanImageBackend(api_key="sk", model="wan2.7-image-pro")
        assert b.capabilities == {ImageCapability.TEXT_TO_IMAGE, ImageCapability.IMAGE_TO_IMAGE}


class TestTextToImage:
    async def test_t2i_content_text_only(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeImageBackend

            b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0", base_url=_DEFAULT_HOST)
            result = await b.generate(ImageGenerationRequest(prompt="a fox", output_path=tmp_path / "o.png"))

        request = only_request(route)
        body = request_json(request)
        content = body["input"]["messages"][0]["content"]
        assert content == [{"text": "a fox"}]
        assert body["parameters"]["size"] == "1440*2560"
        assert body["parameters"]["n"] == 1
        assert body["parameters"]["watermark"] is False
        assert body["parameters"]["prompt_extend"] is False
        assert request.url.path == _IMAGE_PATH
        assert request.headers["Authorization"] == "Bearer sk"
        assert "X-DashScope-Async" not in request.headers
        assert result.provider == PROVIDER_DASHSCOPE
        assert result.image_uri == "https://x/out.png"
        download.assert_called_once()

    async def test_wan_default_size_follows_aspect(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeWanImageBackend

            b = DashScopeWanImageBackend(api_key="sk", model="wan2.7-image")
            await b.generate(ImageGenerationRequest(prompt="x", output_path=tmp_path / "o.png"))

        assert _sent_size(route) == "1440*2560"

    async def test_explicit_tier_translated_to_aspect_pixels(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeWanImageBackend

            b = DashScopeWanImageBackend(api_key="sk", model="wan2.7-image")
            await b.generate(
                ImageGenerationRequest(prompt="x", output_path=tmp_path / "o.png", aspect_ratio="9:16", image_size="2K")
            )

        assert _sent_size(route) == "1440*2560"

    async def test_custom_pixel_size_strips_embedded_ratio(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeWanImageBackend

            b = DashScopeWanImageBackend(api_key="sk", model="wan2.7-image")
            await b.generate(
                ImageGenerationRequest(
                    prompt="x", output_path=tmp_path / "o.png", aspect_ratio="9:16", image_size="1920*1080"
                )
            )

        size = _sent_size(route)
        w, h = (int(x) for x in size.split("*"))
        assert w * 16 == h * 9
        assert w < h
        assert size == "1152*2048"

    async def test_low_tier_translated_to_aspect_pixels(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeWanImageBackend

            b = DashScopeWanImageBackend(api_key="sk", model="wan2.7-image")
            await b.generate(
                ImageGenerationRequest(prompt="x", output_path=tmp_path / "o.png", aspect_ratio="16:9", image_size="1K")
            )

        assert _sent_size(route) == "1792*1008"

    async def test_landscape_aspect_picks_wide_size(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeImageBackend

            b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
            await b.generate(ImageGenerationRequest(prompt="x", output_path=tmp_path / "o.png", aspect_ratio="16:9"))

        assert _sent_size(route) == "2560*1440"

    async def test_qwen_fusion_custom_pixel_strips_embedded_ratio(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeImageBackend

            b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
            await b.generate(
                ImageGenerationRequest(
                    prompt="x", output_path=tmp_path / "o.png", aspect_ratio="9:16", image_size="2688*1536"
                )
            )

        size = _sent_size(route)
        w, h = (int(x) for x in size.split("*"))
        assert w * 16 == h * 9
        assert w < h
        assert size == "1440*2560"


class TestEditSeriesSize:
    async def test_edit_plus_precise_size_within_per_dim_limit(self, tmp_path: Path):
        download = AsyncMock()
        ref = _make_ref(tmp_path, "ref.png")
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeQwenEditImageBackend

            b = DashScopeQwenEditImageBackend(api_key="sk", model="qwen-image-edit-plus")
            await b.generate(
                ImageGenerationRequest(
                    prompt="edit", output_path=tmp_path / "o.png", aspect_ratio="9:16", reference_images=[ref]
                )
            )

        size = _sent_size(route)
        w, h = (int(x) for x in size.split("*"))
        assert w * 16 == h * 9
        assert max(w, h) <= 2048
        assert size == "1152*2048"


class TestImageToImage:
    async def test_i2i_content_with_images(self, tmp_path: Path):
        download = AsyncMock()
        ref = _make_ref(tmp_path, "ref.png")
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeImageBackend

            b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
            await b.generate(
                ImageGenerationRequest(prompt="edit it", output_path=tmp_path / "o.png", reference_images=[ref])
            )

        content = request_json(only_request(route))["input"]["messages"][0]["content"]
        assert content[0]["image"].startswith("data:image/png;base64,")
        assert content[-1] == {"text": "edit it"}

    @pytest.mark.parametrize("model", ["qwen-image-2.0", "wan2.7-image-pro"])
    async def test_channel_sends_every_reference_whatever_the_model_name(self, tmp_path: Path, model: str):
        download = AsyncMock()
        refs = [_make_ref(tmp_path, f"r{i}.png") for i in range(11)]
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeImageBackend

            b = DashScopeImageBackend(api_key="sk", model=model)
            await b.generate(ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", reference_images=refs))

        content = request_json(only_request(route))["input"]["messages"][0]["content"]
        assert len([c for c in content if "image" in c]) == 11
        assert await b.reference_image_limit() is None


class TestCapabilityGating:
    async def test_wan_pro_4k_i2i_raises(self, tmp_path: Path):
        from lib.backends.image_backends.dashscope import DashScopeWanImageBackend

        ref = _make_ref(tmp_path, "ref.png")
        b = DashScopeWanImageBackend(api_key="sk", model="wan2.7-image-pro")
        with pytest.raises(ImageCapabilityError) as ei:
            await b.generate(
                ImageGenerationRequest(
                    prompt="p", output_path=tmp_path / "o.png", image_size="4K", reference_images=[ref]
                )
            )
        assert ei.value.code == "image_dashscope_4k_t2i_only"

    async def test_wan_pro_4k_t2i_allowed(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeWanImageBackend

            b = DashScopeWanImageBackend(api_key="sk", model="wan2.7-image-pro")
            await b.generate(
                ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", aspect_ratio="16:9", image_size="4K")
            )
        assert _sent_size(route) == "3840*2160"

    async def test_all_refs_missing_raises(self, tmp_path: Path):
        from lib.backends.image_backends.dashscope import DashScopeImageBackend

        b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
        with pytest.raises(ImageCapabilityError) as ei:
            await b.generate(
                ImageGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "o.png",
                    reference_images=[ReferenceImage(path=str(tmp_path / "nope.png"))],
                )
            )
        assert ei.value.code == "image_reference_images_unreadable"
        assert ei.value.params["model"] == "qwen-image-2.0"

    async def test_empty_ref_path_treated_as_missing(self, tmp_path: Path):
        from lib.backends.image_backends.dashscope import DashScopeImageBackend

        b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
        with pytest.raises(ImageCapabilityError) as ei:
            await b.generate(
                ImageGenerationRequest(
                    prompt="p", output_path=tmp_path / "o.png", reference_images=[ReferenceImage(path="")]
                )
            )
        assert ei.value.code == "image_reference_images_unreadable"
        assert ei.value.params["names"] == "#1"
        assert "空路径" not in ei.value.params["names"]

    async def test_narrow_size_within_budget_not_gated(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(_img_response(), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeWanImageBackend

            b = DashScopeWanImageBackend(api_key="sk", model="wan2.7-image")
            await b.generate(ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", image_size="4096*512"))
        assert _sent_size(route) == "576*1024"

    async def test_all_refs_unreadable_oserror_raises(self, tmp_path: Path):
        from lib.backends.image_backends.dashscope import DashScopeImageBackend

        ref = _make_ref(tmp_path, "ref.png")
        b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
        with (
            patch("pathlib.Path.read_bytes", autospec=True, side_effect=OSError("permission denied")),
            pytest.raises(ImageCapabilityError) as ei,
        ):
            await b.generate(ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", reference_images=[ref]))
        assert ei.value.code == "image_reference_images_unreadable"

    async def test_partial_unreadable_refs_fail_loud(self, tmp_path: Path):
        download = AsyncMock()
        r1, r2 = _make_ref(tmp_path, "a.png"), _make_ref(tmp_path, "b.png")

        def fake_uri(p: Path) -> bytes:
            if p.name == "a.png":
                raise OSError("io error")
            return image_bytes()

        with (
            _generate_route(_img_response(), download) as route,
            patch("pathlib.Path.read_bytes", autospec=True, side_effect=fake_uri),
        ):
            from lib.backends.image_backends.dashscope import DashScopeImageBackend

            b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
            with pytest.raises(ImageCapabilityError) as ei:
                await b.generate(
                    ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", reference_images=[r1, r2])
                )
        assert ei.value.code == "image_reference_images_unreadable"
        assert "a.png" in ei.value.params["names"]
        assert route.call_count == 0

    async def test_unreadable_names_locale_neutral_separator(self, tmp_path: Path):
        from lib.backends.image_backends.dashscope import DashScopeImageBackend

        b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
        missing = [ReferenceImage(path=str(tmp_path / "a.png")), ReferenceImage(path=str(tmp_path / "b.png"))]
        with pytest.raises(ImageCapabilityError) as ei:
            await b.generate(
                ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", reference_images=missing)
            )
        names = ei.value.params["names"]
        assert names == "a.png, b.png"
        assert "、" not in names


class TestErrorResponse:
    async def test_http_error_surfaces_httpstatuserror(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(httpx2.Response(400, text="bad request"), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeImageBackend

            b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
            with pytest.raises(httpx2.HTTPStatusError) as ei:
                await b.generate(ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png"))
        assert ei.value.response.status_code == 400
        assert route.call_count == 1
        download.assert_not_called()

    async def test_submit_4xx_with_transient_substring_no_retry(self, tmp_path: Path):
        download = AsyncMock()
        host = "https://dashscope-503.example.com"
        with (
            bounded_poll_clock(),
            _generate_route(httpx2.Response(400, text="bad request"), download, host=host) as route,
        ):
            from lib.backends.image_backends.dashscope import DashScopeImageBackend

            b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0", base_url=host)
            with pytest.raises(httpx2.HTTPStatusError) as ei:
                await b.generate(ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png"))
        assert "503" in str(ei.value)
        assert ei.value.response.status_code == 400
        assert route.call_count == 1
        download.assert_not_called()

    async def test_413_surfaces_httpstatuserror_no_retry(self, tmp_path: Path):
        download = AsyncMock()
        with _generate_route(httpx2.Response(413, text="Request Entity Too Large"), download) as route:
            from lib.backends.image_backends.dashscope import DashScopeImageBackend

            b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
            with pytest.raises(httpx2.HTTPStatusError) as ei:
                await b.generate(ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png"))
        assert ei.value.response.status_code == 413
        assert route.call_count == 1
        download.assert_not_called()

    async def test_rejection_body_becomes_a_redacted_provider_reason(self, tmp_path: Path):
        """图像后端 4xx 与视频侧同路：拒因摘要脱敏截断后挂在异常上。"""
        download = AsyncMock()
        rejection = httpx2.Response(
            400, json={"code": "DataInspectionFailed", "message": "input data may contain inappropriate content"}
        )
        with _generate_route(rejection, download):
            from lib.backends.image_backends.dashscope import DashScopeImageBackend

            b = DashScopeImageBackend(api_key="sk", model="qwen-image-2.0")
            with pytest.raises(ProviderRejectedError) as ei:
                await b.generate(ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png"))

        assert ei.value.provider_reason == "DataInspectionFailed: input data may contain inappropriate content"
        download.assert_not_called()
