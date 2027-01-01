"""OpenAIImageBackend 单元测试（capture_http() 真实 httpx2 传输层，无 SDK mock）。"""

import base64
from pathlib import Path

import httpx2
import pytest

from lib.backends.image_backends.base import (
    ImageGenerationRequest,
    ReferenceImage,
)
from lib.backends.image_backends.openai import OpenAIImageBackend
from lib.backends.image_capabilities import gate_image_request
from lib.custom_provider.backends import CustomImageBackend
from tests.factories import image_bytes
from tests.http_capture import capture_http, only_request, request_form_fields, request_form_files, request_json

_GENERATIONS_URL = "https://api.openai.com/v1/images/generations"
_EDITS_URL = "https://api.openai.com/v1/images/edits"


def _image_response_json(
    raw: bytes | None = b"image_data",
    *,
    url: str | None = None,
    usage: dict | None = None,
) -> dict:
    item: dict = {}
    if raw is not None:
        item["b64_json"] = base64.b64encode(raw).decode("ascii")
    if url is not None:
        item["url"] = url
    body: dict = {"created": 0, "data": [item]}
    if usage is not None:
        body["usage"] = usage
    return body


class TestOpenAIImageBackend:
    @pytest.mark.parametrize(
        ("aspect_ratio", "image_size", "expected_size", "expected_quality"),
        [
            ("9:16", None, "720x1280", None),
            ("16:9", "1K", "1792x1008", "medium"),
            ("1:1", "1K", "1024x1024", "medium"),
            ("9:16", "1K", "1008x1792", "medium"),
            ("9:16", "2K", "1440x2560", "high"),
            ("9:16", "2k ", "1440x2560", "high"),
        ],
    )
    async def test_resolution_and_quality_wire_mapping(
        self,
        tmp_path: Path,
        aspect_ratio: str,
        image_size: str | None,
        expected_size: str,
        expected_quality: str | None,
    ):
        """比例优先、清晰度其次：image_size=None 按 720P 短边发精确比例；非规范大小写档位不丢 quality。"""
        with capture_http() as router:
            route = router.post(_GENERATIONS_URL).respond(json=_image_response_json(b"img"))
            await OpenAIImageBackend(api_key="test-key", model="gpt-image-2").generate(
                ImageGenerationRequest(
                    prompt="hi",
                    output_path=tmp_path / "o.png",
                    aspect_ratio=aspect_ratio,
                    image_size=image_size,
                )
            )

        body = request_json(only_request(route))
        assert body["size"] == expected_size
        if expected_quality is None:
            assert "quality" not in body
        else:
            assert body["quality"] == expected_quality

    async def test_image_to_image_and_symmetric_size_quality(self, tmp_path: Path):
        """I2I 路径调用 POST /v1/images/edits，对称下传 size/quality 且不下发 response_format。"""
        ref_path = tmp_path / "ref.png"
        ref_path.write_bytes(image_bytes())
        output_path = tmp_path / "output.png"

        with capture_http() as router:
            gen_route = router.post(_GENERATIONS_URL).respond(json=_image_response_json(b"unused"))
            edit_route = router.post(_EDITS_URL).respond(json=_image_response_json(b"edited-image"))
            result = await OpenAIImageBackend(api_key="test-key").generate(
                ImageGenerationRequest(
                    prompt="Edit this image",
                    output_path=output_path,
                    aspect_ratio="9:16",
                    image_size="1K",
                    reference_images=[ReferenceImage(path=str(ref_path))],
                )
            )

        assert result.image_path == output_path
        assert output_path.read_bytes() == b"edited-image"
        assert gen_route.call_count == 0
        req = only_request(edit_route)
        fields = request_form_fields(req)
        assert fields["size"] == "1008x1792"
        assert fields["quality"] == "medium"
        assert "response_format" not in fields
        assert len(request_form_files(req)) == 1

    async def test_sends_every_reference_above_the_channel_limit(self, tmp_path: Path):
        """能力覆盖放行的参考图全部进入 multipart images/edits 请求。"""
        refs = []
        for index in range(20):
            ref_path = tmp_path / f"ref{index}.png"
            ref_path.write_bytes(image_bytes(index))
            refs.append(ReferenceImage(path=str(ref_path)))

        output_path = tmp_path / "output.png"
        with capture_http() as router:
            edit_route = router.post(_EDITS_URL).respond(json=_image_response_json(b"image_data"))
            base = OpenAIImageBackend(api_key="test-key")
            backend = CustomImageBackend(
                provider_id="custom-1",
                delegate=base,
                model=base.model,
                reference_limit_override=20,
            )
            await gate_image_request(backend, provider_id="custom-1", reference_count=20)
            result = await backend.generate(
                ImageGenerationRequest(
                    prompt="Edit these",
                    output_path=output_path,
                    reference_images=refs,
                )
            )

        assert result.image_path == output_path
        assert output_path.read_bytes() == b"image_data"
        assert request_form_files(only_request(edit_route)) == [
            ("image[]", f"ref{i}.png", "image/png", image_bytes(i)) for i in range(20)
        ]

    async def test_text_to_image_url_fallback_without_leaking_auth_header(self, tmp_path: Path):
        """网关只返回 url 时走下载分支，且不向外部 CDN 透传 OpenAI Authorization 头。"""
        downloaded = b"downloaded-from-gateway"
        output_path = tmp_path / "output.png"
        with capture_http() as router:
            router.post(_GENERATIONS_URL).respond(
                json=_image_response_json(raw=None, url="https://cdn.example.com/img.png")
            )
            download = router.get("https://cdn.example.com/img.png").mock(
                return_value=httpx2.Response(200, content=downloaded)
            )
            result = await OpenAIImageBackend(api_key="sk-secret-key").generate(
                ImageGenerationRequest(
                    prompt="A beautiful sunset",
                    output_path=output_path,
                    aspect_ratio="9:16",
                    image_size="1K",
                )
            )

        download_req = only_request(download)
        assert str(download_req.url) == "https://cdn.example.com/img.png"
        assert "authorization" not in {k.lower() for k in download_req.headers}
        assert result.image_path == output_path
        assert output_path.read_bytes() == downloaded

    @pytest.mark.parametrize("model", ["gpt-image-2", "gpt-image-2.6-sunburst", "gpt-image-2.6-flare"])
    async def test_text_to_image_captures_usage(self, tmp_path: Path, model: str):
        """SDK 返回 usage 时，结果携带实际 token 拆分字段，不用估算值替代。"""
        with capture_http() as router:
            route = router.post(_GENERATIONS_URL).respond(
                json=_image_response_json(
                    b"img",
                    usage={
                        "input_tokens": 500,
                        "output_tokens": 2200,
                        "total_tokens": 2700,
                        "input_tokens_details": {"text_tokens": 500, "image_tokens": 0},
                    },
                )
            )
            result = await OpenAIImageBackend(api_key="test-key", model=model).generate(
                ImageGenerationRequest(
                    prompt="usage capture",
                    output_path=tmp_path / "out.png",
                    aspect_ratio="9:16",
                    image_size="1K",
                )
            )

        assert request_json(only_request(route)) == {
            "model": model,
            "prompt": "usage capture",
            "n": 1,
            "size": "1008x1792",
            "quality": "medium",
        }
        assert result.text_input_tokens == 500
        assert result.image_input_tokens == 0
        assert result.image_output_tokens == 2200
        assert result.text_output_tokens is None
        assert result.usage is not None
        assert result.usage.quantities == {
            "uncached_input_tokens": 500,
            "uncached_image_input_tokens": 0,
            "image_output_tokens": 2200,
        }
        assert result.usage.dimensions == {"resolution": "1008x1792", "quality": "medium"}

    @pytest.mark.parametrize(
        "usage_payload",
        [
            pytest.param(None, id="no-usage"),
            pytest.param(
                {"input_tokens": 500, "output_tokens": 2200, "total_tokens": 2700},
                id="missing-input-details",
            ),
            pytest.param(
                {
                    "input_tokens": 500,
                    "output_tokens": 2200,
                    "total_tokens": 2700,
                    "input_tokens_details": {"image_tokens": None, "text_tokens": None},
                },
                id="empty-input-details",
            ),
            pytest.param(
                {
                    "input_tokens": 500,
                    "total_tokens": 500,
                    "input_tokens_details": {"text_tokens": 500, "image_tokens": 0},
                },
                id="missing-output-tokens",
            ),
        ],
    )
    async def test_incomplete_or_missing_usage_falls_back_to_per_image(
        self, tmp_path: Path, usage_payload: dict | None
    ):
        """响应无 usage 或缺 input/output 拆分时，4 个 token 字段全部撤回为 None，走按张静态 fallback。"""
        with capture_http() as router:
            router.post(_GENERATIONS_URL).respond(json=_image_response_json(b"img", usage=usage_payload))
            result = await OpenAIImageBackend(api_key="test-key").generate(
                ImageGenerationRequest(
                    prompt="partial usage",
                    output_path=tmp_path / "out.png",
                    aspect_ratio="9:16",
                    image_size="1K",
                )
            )

        assert result.image_input_tokens is None
        assert result.image_output_tokens is None
        assert result.text_input_tokens is None
        assert result.text_output_tokens is None
        assert result.usage is not None
        assert result.usage.quantities == {"output_images": 1}

    async def test_image_to_image_captures_image_input_tokens(self, tmp_path: Path):
        """I2I 路径应能解析 input_tokens_details.image_tokens 与 output_tokens_details。"""
        ref_path = tmp_path / "ref.png"
        ref_path.write_bytes(image_bytes())

        with capture_http() as router:
            router.post(_EDITS_URL).respond(
                json=_image_response_json(
                    b"edited",
                    usage={
                        "input_tokens": 12000,
                        "output_tokens": 2200,
                        "total_tokens": 14200,
                        "input_tokens_details": {"text_tokens": 200, "image_tokens": 11800},
                        "output_tokens_details": {"image_tokens": 2200, "text_tokens": 0},
                    },
                )
            )
            result = await OpenAIImageBackend(api_key="test-key").generate(
                ImageGenerationRequest(
                    prompt="edit",
                    output_path=tmp_path / "out.png",
                    reference_images=[ReferenceImage(path=str(ref_path))],
                )
            )

        assert result.image_input_tokens == 11800
        assert result.text_input_tokens == 200
        assert result.image_output_tokens == 2200
        assert result.text_output_tokens == 0
