"""MiniMaxH3ImageBackend 单元测试（capture_http() 拦截全部出站 HTTP，不调用真实供应商）。

请求与响应形状取自官方文档：
https://platform.minimax.cn/docs/api-reference/image-generation-h3-generations
https://platform.minimax.cn/docs/api-reference/image-generation-h3-edits
"""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import httpx2
import pytest

from lib.backends.image_backends.base import (
    ImageCapabilityError,
    ImageGenerationRequest,
    ReferenceImage,
)
from lib.backends.image_backends.minimax import MiniMaxH3ImageBackend
from tests.factories import image_bytes
from tests.http_capture import (
    HttpMockRoute,
    capture_http,
    only_request,
    request_form_fields,
    request_form_files,
    request_json,
)

_BASE_URL = "https://203.0.113.10"
_GENERATIONS = r"https://[^/]+/v1/images/generations"
_EDITS = r"https://[^/]+/v1/images/edits"
_MODELS = ("MiniMax-H3-Image", "MiniMax-H3-Image-Highspeed")
_RESULT_URL = "https://203.0.113.7/out.png"
_DOWNLOADED_BYTES = b"\x89PNG\r\n\x1a\nh3-image"

_USAGE = {
    "generated_images": 1,
    "total_tokens": 4300,
    "input_tokens": 300,
    "output_tokens": 4000,
    "input_tokens_details": {"text_tokens": 120, "image_tokens": 180},
    "output_tokens_details": {"image_tokens": 4000},
}


def _image_response(*, item: dict | None = None, usage: dict | None = None) -> httpx2.Response:
    body: dict = {
        "created": 1763000000,
        "data": [item if item is not None else {"url": _RESULT_URL, "size": "1536x2720", "revised_prompt": "p"}],
        "output_format": "png",
        "request_id": "req-1",
    }
    if usage is not None:
        body["usage"] = usage
    return httpx2.Response(200, json=body)


def _refs(tmp_path: Path, count: int, suffix: str = ".png") -> list[ReferenceImage]:
    refs = []
    for index in range(count):
        path = tmp_path / f"ref-{index}{suffix}"
        path.write_bytes(image_bytes(index))
        refs.append(ReferenceImage(path=str(path)))
    return refs


@contextmanager
def _routes(
    response: httpx2.Response | list[httpx2.Response],
) -> Generator[tuple[HttpMockRoute, HttpMockRoute, HttpMockRoute]]:
    """文生图、参考图编辑与结果 URL 下载三条真实 httpx2 路由。"""
    with capture_http() as router:
        mock = {"side_effect": response} if isinstance(response, list) else {"return_value": response}
        generations = router.post(url__regex=_GENERATIONS).mock(**mock)
        edits = router.post(url__regex=_EDITS).mock(**mock)
        download = router.get(_RESULT_URL).mock(return_value=httpx2.Response(200, content=_DOWNLOADED_BYTES))
        yield generations, edits, download


def _backend(model: str = "MiniMax-H3-Image", **kwargs) -> MiniMaxH3ImageBackend:
    return MiniMaxH3ImageBackend(api_key="sk", model=model, base_url=_BASE_URL, **kwargs)


class TestTextToImage:
    @pytest.mark.parametrize("model", _MODELS)
    async def test_posts_json_to_generations_and_saves_the_result(self, tmp_path: Path, model: str):
        output = tmp_path / "o.png"
        with _routes(_image_response(usage=_USAGE)) as (generations, edits, download):
            result = await _backend(model).generate(ImageGenerationRequest(prompt="一只狐狸", output_path=output))

        request = only_request(generations)
        assert not edits.called
        assert str(request.url) == f"{_BASE_URL}/v1/images/generations"
        assert request.headers["Authorization"] == "Bearer sk"
        assert request_json(request) == {
            "model": model,
            "prompt": "一只狐狸",
            "n": 1,
            "response_format": "url",
            "output_format": "png",
            "aspect_ratio": "9:16",
            "area": "2K",
            "disable_prompt_enhanced": True,
        }
        assert download.call_count == 1
        assert output.read_bytes() == _DOWNLOADED_BYTES
        assert result.model == model
        assert result.image_uri == _RESULT_URL


class TestReferenceEdit:
    @pytest.mark.parametrize("model", _MODELS)
    async def test_posts_multipart_to_edits_with_references_in_order(self, tmp_path: Path, model: str):
        refs = _refs(tmp_path, 3)
        jpeg = tmp_path / "late.jpg"
        jpeg.write_bytes(image_bytes(fmt="JPEG"))
        refs.append(ReferenceImage(path=str(jpeg)))
        output = tmp_path / "o.png"
        with _routes(_image_response(usage=_USAGE)) as (generations, edits, download):
            await _backend(model).generate(
                ImageGenerationRequest(prompt="图1 的人站在图4 的街口", output_path=output, reference_images=refs)
            )

        request = only_request(edits)
        assert not generations.called
        assert str(request.url) == f"{_BASE_URL}/v1/images/edits"
        assert request.headers["Authorization"] == "Bearer sk"
        assert request.headers["content-type"].startswith("multipart/form-data")
        assert request_form_fields(request) == {
            "model": model,
            "prompt": "图1 的人站在图4 的街口",
            "n": "1",
            "response_format": "url",
            "output_format": "png",
            "aspect_ratio": "9:16",
            "area": "2K",
        }
        assert request_form_files(request) == [
            ("image[]", "ref-0.png", "image/png", image_bytes(0)),
            ("image[]", "ref-1.png", "image/png", image_bytes(1)),
            ("image[]", "ref-2.png", "image/png", image_bytes(2)),
            ("image[]", "late.jpg", "image/jpeg", image_bytes(fmt="JPEG")),
        ]
        assert download.call_count == 1
        assert output.read_bytes() == _DOWNLOADED_BYTES

    async def test_seventeen_references_are_rejected_before_submission(self, tmp_path: Path):
        with _routes(_image_response()) as (generations, edits, _download), pytest.raises(ImageCapabilityError) as exc:
            await _backend().generate(
                ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", reference_images=_refs(tmp_path, 17))
            )

        assert exc.value.code == "image_reference_images_exceeded"
        assert exc.value.params == {"names": "ref-16.png", "model": "MiniMax-H3-Image", "limit": 16, "count": 17}
        assert not generations.called
        assert not edits.called

    async def test_missing_reference_is_rejected_instead_of_skipped(self, tmp_path: Path):
        refs = [*_refs(tmp_path, 1), ReferenceImage(path=str(tmp_path / "gone.png"))]
        with _routes(_image_response()) as (generations, edits, _download), pytest.raises(ImageCapabilityError) as exc:
            await _backend().generate(
                ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png", reference_images=refs)
            )

        assert exc.value.code == "image_reference_images_unreadable"
        assert exc.value.params["names"] == "gone.png"
        assert not generations.called
        assert not edits.called


class TestSizeMapping:
    @pytest.mark.parametrize(
        ("image_size", "aspect_ratio", "expected"),
        [
            (None, "9:16", {"aspect_ratio": "9:16", "area": "2K"}),
            ("1K", "1:1", {"aspect_ratio": "1:1", "area": "1K"}),
            ("4k", "16:9", {"aspect_ratio": "16:9", "area": "4K"}),
            ("2K", "1080:1920", {"aspect_ratio": "9:16", "area": "2K"}),
            ("2K", "3:1", {"aspect_ratio": "3:1", "area": "2K"}),
            ("1920x1080", "16:9", {"size": "1920x1080"}),
            ("2560*1440", "9:16", {"size": "1440x2560"}),
        ],
    )
    async def test_size_fields(self, tmp_path: Path, image_size, aspect_ratio, expected):
        with _routes(_image_response()) as (generations, _, _download):
            await _backend().generate(
                ImageGenerationRequest(
                    prompt="p", output_path=tmp_path / "o.png", image_size=image_size, aspect_ratio=aspect_ratio
                )
            )

        body = request_json(only_request(generations))
        assert {key: body[key] for key in ("size", "aspect_ratio", "area") if key in body} == expected

    @pytest.mark.parametrize(
        ("image_size", "aspect_ratio", "code"),
        [
            ("2K", "4:1", "image_aspect_ratio_not_supported"),
            ("2K", "1:5", "image_aspect_ratio_not_supported"),
            ("512px", "1:1", "image_resolution_not_supported"),
            ("600x600", "1:1", "image_resolution_not_supported"),
            ("5000x5000", "1:1", "image_resolution_not_supported"),
            ("huge", "1:1", "image_resolution_not_supported"),
        ],
    )
    async def test_unsupported_input_fails_before_submission(self, tmp_path: Path, image_size, aspect_ratio, code):
        with _routes(_image_response()) as (generations, edits, _download), pytest.raises(ImageCapabilityError) as exc:
            await _backend().generate(
                ImageGenerationRequest(
                    prompt="p",
                    output_path=tmp_path / "o.png",
                    image_size=image_size,
                    aspect_ratio=aspect_ratio,
                    reference_images=_refs(tmp_path, 1),
                )
            )

        assert exc.value.code == code
        assert not generations.called
        assert not edits.called


class TestUsage:
    async def test_token_usage_is_settled_from_the_response(self, tmp_path: Path):
        with _routes(_image_response(usage=_USAGE)) as _:
            result = await _backend().generate(
                ImageGenerationRequest(
                    prompt="p", output_path=tmp_path / "o.png", reference_images=_refs(tmp_path, 1), image_size="4K"
                )
            )

        assert result.usage is not None
        assert dict(result.usage.quantities) == {
            "uncached_input_tokens": 120,
            "uncached_image_input_tokens": 180,
            "image_output_tokens": 4000,
        }
        assert dict(result.usage.dimensions) == {"resolution": "4K"}
        assert (result.text_input_tokens, result.image_input_tokens, result.image_output_tokens) == (120, 180, 4000)

    async def test_missing_usage_reports_only_the_image_count(self, tmp_path: Path):
        with _routes(_image_response()) as _:
            result = await _backend().generate(ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png"))

        assert result.usage is not None
        assert dict(result.usage.quantities) == {"output_images": 1}
        assert result.image_output_tokens is None


class TestSubmissionRetryBoundary:
    async def test_download_failure_is_retried_without_resubmitting(self, tmp_path: Path, poll_clock):
        from lib.backends.backend_runtime import VIDEO_POLL_MAX_CONSECUTIVE_FAILURES

        with _routes(_image_response()) as (generations, _, download):
            download.mock(side_effect=httpx2.ConnectError("conn reset"))
            with pytest.raises(RuntimeError, match="conn reset"):
                await _backend().generate(ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png"))

        assert generations.call_count == 1
        assert download.call_count == VIDEO_POLL_MAX_CONSECUTIVE_FAILURES


class TestCustomProviderEndpoint:
    async def test_generate_and_edit_paths_can_be_overridden_separately(self, tmp_path: Path):
        from types import SimpleNamespace

        from lib.custom_provider.endpoints import ENDPOINT_REGISTRY

        provider = SimpleNamespace(
            id=7, provider_id="custom-7", api_key="sk", base_url="https://203.0.113.11/v1", discovery_format="openai"
        )
        backend = ENDPOINT_REGISTRY["minimax-h3-image"].build_backend(
            provider, "MiniMax-H3-Image", {"edit": "/h3/edits"}
        )
        with capture_http() as router:
            edits = router.post("https://203.0.113.11/v1/h3/edits").mock(return_value=_image_response())
            generations = router.post("https://203.0.113.11/v1/images/generations").mock(return_value=_image_response())
            download = router.get(_RESULT_URL).mock(return_value=httpx2.Response(200, content=_DOWNLOADED_BYTES))
            await backend.generate(
                ImageGenerationRequest(prompt="p", output_path=tmp_path / "a.png", reference_images=_refs(tmp_path, 1))
            )
            await backend.generate(ImageGenerationRequest(prompt="p", output_path=tmp_path / "b.png"))

        assert edits.call_count == 1
        assert generations.call_count == 1
        assert download.call_count == 2
