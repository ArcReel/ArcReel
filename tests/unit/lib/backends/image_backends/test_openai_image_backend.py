"""OpenAIImageBackend 单元测试（capture_http() 真实 httpx2 传输层，无 SDK mock）。"""

import base64
from pathlib import Path

import httpx2
import pytest

from arcreel_catalog_core import CatalogEntry, ImageFacts, ScaledOutputTokenBase
from lib.backends.image_backends import ImageCapabilityError
from lib.backends.image_backends.base import (
    ImageCapability,
    ImageGenerationRequest,
    ImageRequestFacts,
    ReferenceImage,
)
from lib.backends.image_backends.openai import OpenAIImageBackend, estimate_output_tokens
from lib.backends.image_capabilities import gate_image_request
from lib.backends.providers import PROVIDER_OPENAI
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
        ("image_size", "expected_quality"),
        [("512px", "low"), ("1K", "medium"), ("2K", "high"), ("4K", "high"), ("UNKNOWN", None)],
    )
    async def test_quality_propagated_from_image_size_to_usage_dimensions(
        self, tmp_path: Path, image_size: str, expected_quality: str | None
    ):
        with capture_http() as router:
            route = router.post(_GENERATIONS_URL).respond(json=_image_response_json(b"img"))
            result = await OpenAIImageBackend(api_key="test-key").generate(
                ImageGenerationRequest(prompt="test", output_path=tmp_path / "out.png", image_size=image_size)
            )

        body = request_json(only_request(route))
        assert result.usage is not None
        if expected_quality is None:
            assert "quality" not in body
            assert "quality" not in result.usage.dimensions
        else:
            assert body["quality"] == expected_quality
            assert result.usage.dimensions["quality"] == expected_quality

    async def test_text_to_image(self, tmp_path: Path):
        """T2I 路径应调用 POST /v1/images/generations 并写入解码后的图片字节。"""
        output_path = tmp_path / "output.png"
        with capture_http() as router:
            route = router.post(_GENERATIONS_URL).respond(json=_image_response_json(b"fake-png-data"))
            result = await OpenAIImageBackend(api_key="test-key").generate(
                ImageGenerationRequest(
                    prompt="A beautiful sunset",
                    output_path=output_path,
                    aspect_ratio="9:16",
                    image_size="1K",
                )
            )

        assert result.provider == PROVIDER_OPENAI
        assert result.model == "gpt-image-2.6-flare"
        assert result.image_path == output_path
        assert output_path.read_bytes() == b"fake-png-data"
        body = request_json(only_request(route))
        assert body["model"] == "gpt-image-2.6-flare"
        assert body["size"] == "1008x1792"
        assert body["quality"] == "medium"
        assert "response_format" not in body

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

    async def test_custom_wh_strips_embedded_ratio(self, tmp_path: Path):
        """自定义 WxH 只贡献 min 当短边，比例仍由 aspect_ratio 决定。"""
        with capture_http() as router:
            route = router.post(_GENERATIONS_URL).respond(json=_image_response_json(b"img"))
            await OpenAIImageBackend(api_key="test-key", model="gpt-image-2").generate(
                ImageGenerationRequest(
                    prompt="hi",
                    output_path=tmp_path / "o.png",
                    aspect_ratio="9:16",
                    image_size="1920x1080",
                )
            )

        body = request_json(only_request(route))
        w, h = (int(x) for x in body["size"].split("x"))
        assert w * 16 == h * 9
        assert w < h
        assert "quality" not in body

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
            ref_path.write_bytes(image_bytes())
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
        assert len(request_form_files(only_request(edit_route))) == 20

    async def test_empty_data_raises(self, tmp_path: Path):
        """OpenAI 返回空 data 数组时，应抛出清晰的 RuntimeError 而非 IndexError。"""
        with capture_http() as router:
            router.post(_GENERATIONS_URL).respond(json={"created": 0, "data": []})
            with pytest.raises(RuntimeError, match="data 为空"):
                await OpenAIImageBackend(api_key="test-key").generate(
                    ImageGenerationRequest(
                        prompt="A beautiful sunset",
                        output_path=tmp_path / "output.png",
                        aspect_ratio="9:16",
                        image_size="1K",
                    )
                )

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


class TestModeCapabilitiesAndGating:
    @pytest.mark.parametrize(
        ("mode", "expected"),
        [
            (None, {ImageCapability.TEXT_TO_IMAGE, ImageCapability.IMAGE_TO_IMAGE}),
            ("generations_only", {ImageCapability.TEXT_TO_IMAGE}),
            ("edits_only", {ImageCapability.IMAGE_TO_IMAGE}),
        ],
    )
    def test_mode_capabilities(self, mode: str | None, expected: set[ImageCapability]):
        kwargs = {"mode": mode} if mode is not None else {}
        backend = OpenAIImageBackend(api_key="x", model="m", **kwargs)
        assert backend.capabilities == expected

    async def test_generations_only_with_refs_raises(self, tmp_path: Path):
        ref = tmp_path / "r.png"
        ref.write_bytes(image_bytes())
        backend = OpenAIImageBackend(api_key="x", model="m", mode="generations_only")
        req = ImageGenerationRequest(
            prompt="p",
            output_path=tmp_path / "o.png",
            reference_images=[ReferenceImage(path=str(ref))],
        )
        with capture_http() as router, pytest.raises(ImageCapabilityError) as excinfo:
            await backend.generate(req)
        assert excinfo.value.code == "image_endpoint_mismatch_no_i2i"
        assert excinfo.value.params == {"model": "m"}
        assert not router.calls

    async def test_edits_only_without_refs_raises(self, tmp_path: Path):
        backend = OpenAIImageBackend(api_key="x", model="m", mode="edits_only")
        req = ImageGenerationRequest(prompt="p", output_path=tmp_path / "o.png")
        with capture_http() as router, pytest.raises(ImageCapabilityError) as excinfo:
            await backend.generate(req)
        assert excinfo.value.code == "image_endpoint_mismatch_no_t2i"
        assert not router.calls

    async def test_all_refs_failed_to_open_raises(self, tmp_path: Path):
        """所有 ref 图都打不开时，应抛 ImageCapabilityError 而非回退到 T2I。"""
        backend = OpenAIImageBackend(api_key="x", model="m")
        req = ImageGenerationRequest(
            prompt="p",
            output_path=tmp_path / "o.png",
            reference_images=[ReferenceImage(path="/nonexistent/ref.png")],
        )
        with capture_http() as router, pytest.raises(ImageCapabilityError) as excinfo:
            await backend.generate(req)
        assert excinfo.value.code == "image_reference_images_unreadable"
        assert excinfo.value.params == {"model": "m", "names": "ref.png"}
        assert not router.calls


def _image_entry(
    name: str,
    output_token_bases: dict[str, int] | None = None,
    output_token_scaled_bases: dict | None = None,
) -> CatalogEntry:
    """测试用图片条目：只带输出 token 估算规则（质量档 → 基数或带系数基数），不依赖出厂快照。"""
    return CatalogEntry(
        maker="openai",
        name=name,
        media_type="image",
        display_name=name,
        facts=ImageFacts(
            text_to_image=True,
            image_to_image=True,
            output_token_bases=output_token_bases or {},
            output_token_scaled_bases=output_token_scaled_bases or {},
        ),
    )


_GPT_IMAGE_2_BASES = {"low": 16, "medium": 48, "high": 96}
_GPT_IMAGE_2_5_BASES = {"low": 16, "medium": 24, "high": 48, "xhigh": 64, "max": 96}
_GPT_IMAGE_2_6_BASES = {"high": 48, "xhigh": 64, "max": 96}
_GPT_IMAGE_2_6_SCALED_BASES = {
    "low": ScaledOutputTokenBase(base=16, multiplier=4.2),
    "medium": ScaledOutputTokenBase(base=24, multiplier=3.3),
}


class TestOutputTokenEstimate:
    """输出 token 估算按条目上的质量档基数套官方计算器公式；条目没收录请求所用质量档时不估算。"""

    @pytest.mark.parametrize(
        ("size", "quality", "tokens", "official_price"),
        [
            ("1024x1024", "low", 196, 0.006),
            ("1024x1536", "low", 158, 0.005),
            ("1024x1024", "medium", 1756, 0.053),
            ("1536x1024", "medium", 1372, 0.041),
            ("1024x1024", "high", 7024, 0.211),
            ("1024x1536", "high", 5488, 0.165),
        ],
    )
    def test_matches_official_table(self, size: str, quality: str, tokens: int, official_price: float) -> None:
        assert estimate_output_tokens(size, quality, _GPT_IMAGE_2_BASES) == tokens
        assert round(tokens * 30 / 1_000_000, 3) == official_price

    def test_quality_missing_from_bases_or_unparsable_size_has_no_estimate(self) -> None:
        assert estimate_output_tokens("1024x1024", "auto", _GPT_IMAGE_2_BASES) is None
        assert estimate_output_tokens("1024x1024", "medium", {}) is None
        assert estimate_output_tokens("1K", "medium", _GPT_IMAGE_2_BASES) is None

    def test_estimate_usage_uses_request_size_and_quality(self) -> None:
        usage = OpenAIImageBackend.estimate_usage(
            ImageRequestFacts(
                model="gpt-image-2",
                aspect_ratio="9:16",
                image_size="1K",
                reference_count=0,
                entry=_image_entry("gpt-image-2", _GPT_IMAGE_2_BASES),
            )
        )
        assert usage.dimensions == {"resolution": "1008x1792", "quality": "medium"}
        assert usage.quantities["image_output_tokens"] == 1234
        assert usage.quantities["uncached_input_tokens"] == 0
        assert usage.quantities["uncached_image_input_tokens"] == 0

    @pytest.mark.parametrize(
        ("image_size", "aspect_ratio", "tokens"),
        [
            ("1K", "1:1", 439),
            ("2K", "1:1", 2_347),
        ],
    )
    def test_gpt_image_2_5_is_estimated_from_its_entry(self, image_size: str, aspect_ratio: str, tokens: int) -> None:
        usage = OpenAIImageBackend.estimate_usage(
            ImageRequestFacts(
                model="gpt-image-2.5",
                aspect_ratio=aspect_ratio,
                image_size=image_size,
                entry=_image_entry("gpt-image-2.5", _GPT_IMAGE_2_5_BASES),
            )
        )
        assert usage.quantities["image_output_tokens"] == tokens

    def test_model_name_does_not_decide_whether_tokens_are_estimated(self) -> None:
        """估算只看条目：不透明的 API 模型名绑到收录了基数的条目也能估；未收录基数的条目不估。"""

        def output(model: str, entry) -> object:
            facts = ImageRequestFacts(model=model, aspect_ratio="1:1", image_size="1K", entry=entry)
            return OpenAIImageBackend.estimate_usage(facts).quantities.get("image_output_tokens")

        assert output("relay-image-xyz", _image_entry("gpt-image-2", _GPT_IMAGE_2_BASES)) == 1756
        assert output("gpt-image-2", _image_entry("gpt-image-2")) is None
        assert output("gpt-image-2", None) is None
        assert output("gpt-image-2", _image_entry("gpt-image-2", {"low": 16})) is None

    def test_estimate_without_quality_or_with_references_leaves_tokens_unknown(self) -> None:
        entry = _image_entry("gpt-image-2", _GPT_IMAGE_2_BASES)
        no_quality = OpenAIImageBackend.estimate_usage(
            ImageRequestFacts(model="gpt-image-2", aspect_ratio="9:16", image_size=None, entry=entry)
        )
        assert "image_output_tokens" not in no_quality.quantities
        with_refs = OpenAIImageBackend.estimate_usage(
            ImageRequestFacts(
                model="gpt-image-2", aspect_ratio="9:16", image_size="1K", reference_count=None, entry=entry
            )
        )
        assert "uncached_image_input_tokens" not in with_refs.quantities


class TestScaledOutputTokenEstimate:
    """带系数的质量档：先按基数走官方公式并向上取整，再乘系数，四舍五入（恰好 .5 进位）。"""

    @pytest.mark.parametrize(
        ("size", "quality", "tokens"),
        [
            pytest.param("1024x1024", "low", 823, id="方图-low"),
            pytest.param("1024x1024", "medium", 1449, id="方图-medium"),
            pytest.param("1536x1024", "low", 664, id="横图-low"),
            pytest.param("1792x1008", "medium", 1056, id="横图-medium"),
            pytest.param("1024x1536", "low", 664, id="竖图-low"),
            pytest.param("1008x1792", "medium", 1056, id="竖图-medium"),
            pytest.param("1024x1024", "high", 1756, id="系数为1的high"),
            pytest.param("1024x1024", "xhigh", 3122, id="系数为1的xhigh"),
            pytest.param("1024x1024", "max", 7024, id="系数为1的max"),
            pytest.param("672x1024", "low", 454, id="公式内部取偶-low"),
            pytest.param("560x1280", "medium", 541, id="公式内部取偶-medium"),
            pytest.param("544x1360", "medium", 545, id="结果恰好点五进位"),
            pytest.param("496x1360", "medium", 479, id="结果恰好点五进位-奇数"),
            pytest.param("480x1376", "low", 269, id="先取整后乘系数"),
        ],
    )
    def test_matches_official_calculator(self, size: str, quality: str, tokens: int) -> None:
        assert estimate_output_tokens(size, quality, _GPT_IMAGE_2_6_BASES, _GPT_IMAGE_2_6_SCALED_BASES) == tokens

    @pytest.mark.parametrize("folded_base", [67, 33])
    def test_multiplier_cannot_be_folded_into_an_integer_base(self, folded_base: int) -> None:
        assert estimate_output_tokens("1024x1024", "low", {"low": folded_base}) != 823

    def test_unknown_stays_unknown(self) -> None:
        assert estimate_output_tokens("1024x1024", "auto", _GPT_IMAGE_2_6_BASES, _GPT_IMAGE_2_6_SCALED_BASES) is None
        assert estimate_output_tokens("1K", "low", _GPT_IMAGE_2_6_BASES, _GPT_IMAGE_2_6_SCALED_BASES) is None
        assert estimate_output_tokens("0x1024", "low", _GPT_IMAGE_2_6_BASES, _GPT_IMAGE_2_6_SCALED_BASES) is None

    def test_old_consumer_view_of_the_published_entry_keeps_low_and_medium_unknown(self) -> None:
        assert estimate_output_tokens("1024x1024", "low", _GPT_IMAGE_2_6_BASES) is None
        assert estimate_output_tokens("1024x1024", "medium", _GPT_IMAGE_2_6_BASES) is None
        assert estimate_output_tokens("1024x1024", "high", _GPT_IMAGE_2_6_BASES) == 1756

    @pytest.mark.parametrize(
        ("image_size", "aspect_ratio", "size", "quality", "tokens"),
        [
            pytest.param("512px", "1:1", "512x512", "low", 609, id="512px方图"),
            pytest.param("512px", "16:9", "1024x576", "low", 395, id="512px横图"),
            pytest.param("512px", "9:16", "576x1024", "low", 395, id="512px竖图"),
            pytest.param("1K", "1:1", "1024x1024", "medium", 1449, id="1K方图"),
            pytest.param("1K", "16:9", "1792x1008", "medium", 1056, id="1K横图"),
            pytest.param("1K", "9:16", "1008x1792", "medium", 1056, id="1K竖图"),
            pytest.param("2K", "1:1", "1440x1440", "high", 2347, id="2K方图不乘系数"),
        ],
    )
    @pytest.mark.parametrize("model", ["gpt-image-2.6-sunburst", "gpt-image-2.6-flare", "relay-image-xyz"])
    def test_estimate_usage_reads_rules_from_the_entry_for_any_model_name(
        self, model: str, image_size: str, aspect_ratio: str, size: str, quality: str, tokens: int
    ) -> None:
        usage = OpenAIImageBackend.estimate_usage(
            ImageRequestFacts(
                model=model,
                aspect_ratio=aspect_ratio,
                image_size=image_size,
                reference_count=0,
                entry=_image_entry("gpt-image-2.6-sunburst", _GPT_IMAGE_2_6_BASES, _GPT_IMAGE_2_6_SCALED_BASES),
            )
        )
        assert usage.dimensions == {"resolution": size, "quality": quality}
        assert usage.quantities["image_output_tokens"] == tokens
