"""ArkImageBackend 单元测试。"""

from __future__ import annotations

import base64
from pathlib import Path

import httpx2
import pytest

from lib.backends.ark_shared import ARK_BASE_URL
from lib.backends.image_backends.ark import ArkImageBackend, ArkSeedream3ImageBackend
from lib.backends.image_backends.base import (
    ImageCapability,
    ImageGenerationRequest,
    ImageGenerationResult,
    ImageRequestFacts,
    ReferenceImage,
)
from lib.backends.providers import PROVIDER_ARK
from tests.factories import image_bytes
from tests.http_capture import capture_http, only_request, request_json

FAKE_B64 = base64.b64encode(b"fake-png-data").decode()


_GENERATIONS_URL = f"{ARK_BASE_URL}/images/generations"


@pytest.fixture
def generate_route():
    with capture_http() as router:
        yield router.post(_GENERATIONS_URL).respond(200, json={"data": [{"b64_json": FAKE_B64}]})


class TestArkImageBackendInit:
    """构造函数测试。"""

    def test_missing_api_key_raises(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("ARK_API_KEY", raising=False)

        with pytest.raises(ValueError, match="Ark API Key"):
            ArkImageBackend(api_key=None)

    def test_api_key_from_env_no_longer_supported(self, monkeypatch: pytest.MonkeyPatch):
        """spec §5.4：env fallback 已删除——即使 ARK_API_KEY 在环境中，缺失 api_key 仍 raise。"""
        monkeypatch.setenv("ARK_API_KEY", "env-key")

        with pytest.raises(ValueError, match="Ark API Key"):
            ArkImageBackend(api_key=None)

    @pytest.mark.parametrize("base", [None, "https://relay.example/api/plan/v3/"])
    async def test_posts_to_configured_base_with_api_key(self, tmp_path, base):
        with capture_http() as router:
            route = router.post((base or ARK_BASE_URL).rstrip("/") + "/images/generations").respond(
                200, json={"data": [{"b64_json": FAKE_B64}]}
            )
            await ArkImageBackend(api_key=" my-key ", base_url=base).generate(
                ImageGenerationRequest(prompt="p", output_path=tmp_path / "out.png")
            )
        assert only_request(route).headers["Authorization"] == "Bearer my-key"


class TestArkImageBackendProperties:
    """属性测试。"""

    @pytest.fixture
    def backend(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("ARK_API_KEY", raising=False)
        return ArkImageBackend(api_key="test-key")

    def test_name(self, backend):
        assert backend.name == PROVIDER_ARK

    def test_default_model(self, backend):
        assert backend.model == "doubao-seedream-5-5-261028"

    def test_custom_model(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("ARK_API_KEY", raising=False)
        b = ArkImageBackend(api_key="k", model="custom-model")
        assert b.model == "custom-model"

    def test_capabilities(self, backend):
        assert backend.capabilities == {
            ImageCapability.TEXT_TO_IMAGE,
            ImageCapability.IMAGE_TO_IMAGE,
        }


class TestArkImageBackendReferenceLimitIsAModelFact:
    """Seedream 各代的参考图上限记在条目上：通道不按型号名声明、不截断，计量按实发张数。"""

    @pytest.mark.parametrize("model", ["doubao-seedream-5-0-pro-260628", "doubao-seedream-4-5-251128"])
    async def test_channel_sends_every_reference_whatever_the_model_name(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, model: str
    ):

        monkeypatch.delenv("ARK_API_KEY", raising=False)
        backend = ArkImageBackend(api_key="k", model=model)
        refs = []
        for index in range(16):
            ref_file = tmp_path / f"ref{index}.png"
            ref_file.write_bytes(image_bytes(index))
            refs.append(ReferenceImage(path=str(ref_file)))

        with capture_http() as router:
            route = router.post(f"{ARK_BASE_URL}/images/generations").mock(
                return_value=httpx2.Response(200, json={"model": model, "created": 1, "data": [{"b64_json": FAKE_B64}]})
            )
            result = await backend.generate(
                ImageGenerationRequest(prompt="merge", output_path=tmp_path / "out.png", reference_images=refs)
            )

        assert await backend.reference_image_limit() is None
        assert len(request_json(only_request(route))["image"]) == 16
        assert result.usage.quantities["input_images"] == 16

    def test_estimate_reports_the_references_that_will_be_sent(self):

        facts = ImageRequestFacts(model="doubao-seedream-5-0-pro-260628", aspect_ratio="16:9", reference_count=12)
        assert ArkImageBackend.estimate_usage(facts).quantities["input_images"] == 12


class TestArkImageBackendGenerate:
    """generate() 方法测试。"""

    @pytest.fixture
    def backend(self):
        return ArkImageBackend(api_key="test-key")

    async def test_t2i_generate(self, backend, generate_route, tmp_path: Path):
        output = tmp_path / "out.png"
        request = ImageGenerationRequest(prompt="a cat", output_path=output)

        result = await backend.generate(request)

        call_kwargs = request_json(generate_route.calls.last.request)
        assert call_kwargs["model"] == "doubao-seedream-5-5-261028"
        assert call_kwargs["prompt"] == "a cat"
        assert "response_format" not in call_kwargs
        assert "image" not in call_kwargs

        assert isinstance(result, ImageGenerationResult)
        assert result.provider == PROVIDER_ARK
        assert result.image_path == output
        assert output.exists()
        assert output.read_bytes() == base64.b64decode(FAKE_B64)
        assert result.usage is not None
        assert result.usage.quantities == {"output_images": 1, "input_images": 0}
        assert result.usage.dimensions == {"resolution": call_kwargs["size"]}

    async def test_t2i_with_seed(self, backend, generate_route, tmp_path: Path):
        output = tmp_path / "out.png"
        request = ImageGenerationRequest(prompt="a dog", output_path=output, seed=42)

        await backend.generate(request)

        call_kwargs = request_json(generate_route.calls.last.request)
        assert call_kwargs["seed"] == 42

    async def test_size_from_aspect_ratio(self, backend, generate_route, tmp_path: Path):
        """aspect_ratio 必须映射成显式 size 发给方舟，否则 Seedream 默认 2048x2048（1:1），
        导致项目设置失效。尺寸值按 Ark 官方推荐宽高像素表（2K 档，4.x/5.x 系列）。"""

        cases = [
            ("9:16", "1600x2848"),
            ("16:9", "2848x1600"),
            ("1:1", "2048x2048"),
            ("4:3", "2304x1728"),
            ("3:4", "1728x2304"),
        ]
        for i, (ar, expected) in enumerate(cases):
            request = ImageGenerationRequest(prompt="x", output_path=tmp_path / f"{i}.png", aspect_ratio=ar)
            await backend.generate(request)
            assert request_json(generate_route.calls.last.request)["size"] == expected, (
                f"aspect_ratio={ar} 应映射到 {expected}"
            )

    async def test_size_fallback_unknown_aspect_ratio(self, backend, generate_route, tmp_path: Path):
        """未识别比例回退到 '2K' keyword（方式 1），由模型按 prompt 自适应，
        避免传错宽高被 API 拒（4.x/5.x 方式 2 总像素须 ≥ 3_686_400）。"""
        request = ImageGenerationRequest(prompt="x", output_path=tmp_path / "u.png", aspect_ratio="weird")
        await backend.generate(request)
        assert request_json(generate_route.calls.last.request)["size"] == "2K"

    async def test_size_for_seedream_3_uses_1k_table(
        self, generate_route, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        """3.0-t2i 模型族单边像素 ∈ [512, 2048]，必须用 1K 表而非 2K 表。"""
        monkeypatch.delenv("ARK_API_KEY", raising=False)
        backend = ArkSeedream3ImageBackend(api_key="test-key", model="doubao-seedream-3-0-t2i-250415")

        request = ImageGenerationRequest(prompt="x", output_path=tmp_path / "v.png", aspect_ratio="9:16")
        await backend.generate(request)
        assert request_json(generate_route.calls.last.request)["size"] == "720x1280"

    async def test_size_fallback_unknown_aspect_ratio_seedream_3(
        self, generate_route, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        """3.0-t2i 未识别比例必须回退到 '1K' 而非 '2K'（单边像素上限 2048）。"""
        monkeypatch.delenv("ARK_API_KEY", raising=False)
        backend = ArkSeedream3ImageBackend(api_key="test-key", model="doubao-seedream-3-0-t2i-250415")

        request = ImageGenerationRequest(prompt="x", output_path=tmp_path / "u3.png", aspect_ratio="weird")
        await backend.generate(request)
        assert request_json(generate_route.calls.last.request)["size"] == "1K"

    async def test_explicit_image_size_overrides_aspect_ratio(self, backend, generate_route, tmp_path: Path):
        """caller 显式传入 image_size（如 grid 路径的 '2K'）必须保留，不被 aspect_ratio 推导覆盖。"""
        request = ImageGenerationRequest(
            prompt="x", output_path=tmp_path / "g.png", aspect_ratio="9:16", image_size="2K"
        )
        await backend.generate(request)
        assert request_json(generate_route.calls.last.request)["size"] == "2K"

    async def test_i2i_single_ref(self, backend, generate_route, tmp_path: Path):

        ref_file = tmp_path / "ref.png"
        ref_file.write_bytes(image_bytes())
        expected_data_uri = "data:image/png;base64," + base64.b64encode(image_bytes()).decode()

        output = tmp_path / "out.png"
        request = ImageGenerationRequest(
            prompt="enhance this",
            output_path=output,
            reference_images=[ReferenceImage(path=str(ref_file))],
        )

        await backend.generate(request)

        call_kwargs = request_json(generate_route.calls.last.request)
        assert call_kwargs["image"] == expected_data_uri

    async def test_i2i_multiple_refs(self, backend, generate_route, tmp_path: Path):

        ref1 = tmp_path / "a.png"
        ref2 = tmp_path / "b.png"
        ref1.write_bytes(image_bytes())
        ref2.write_bytes(image_bytes(1))

        output = tmp_path / "out.png"
        request = ImageGenerationRequest(
            prompt="merge",
            output_path=output,
            reference_images=[
                ReferenceImage(path=str(ref1)),
                ReferenceImage(path=str(ref2)),
            ],
        )

        await backend.generate(request)

        call_kwargs = request_json(generate_route.calls.last.request)
        assert call_kwargs["image"] == [
            "data:image/png;base64," + base64.b64encode(image_bytes()).decode(),
            "data:image/png;base64," + base64.b64encode(image_bytes(1)).decode(),
        ]

    async def test_output_dir_created(self, backend, generate_route, tmp_path: Path):
        output = tmp_path / "sub" / "dir" / "out.png"
        request = ImageGenerationRequest(prompt="test", output_path=output)

        await backend.generate(request)

        assert output.exists()

    async def test_empty_data_raises(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        """Ark 返回空 data 数组时，应抛出清晰的 RuntimeError 而非 IndexError。"""
        monkeypatch.delenv("ARK_API_KEY", raising=False)
        with capture_http() as router:
            router.post(_GENERATIONS_URL).respond(200, json={"data": []})

            backend = ArkImageBackend(api_key="test-key")
            output = tmp_path / "out.png"
            request = ImageGenerationRequest(prompt="a cat", output_path=output)

            with pytest.raises(RuntimeError, match="data 为空"):
                await backend.generate(request)

    async def test_t2i_url_fallback(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        """网关只返回 url 时，应走 httpx2 下载分支。"""
        monkeypatch.delenv("ARK_API_KEY", raising=False)
        response = {"data": [{"url": "https://gateway/img.png"}]}
        downloaded = b"downloaded-from-gateway"

        backend = ArkImageBackend(api_key="test-key")
        output = tmp_path / "out.png"
        request = ImageGenerationRequest(prompt="a cat", output_path=output)

        with capture_http() as router:
            router.post(_GENERATIONS_URL).respond(200, json=response)
            download = router.get("https://gateway/img.png").mock(return_value=httpx2.Response(200, content=downloaded))
            result = await backend.generate(request)

        assert only_request(download).url.host == "gateway"

        assert result.image_path == output
        assert output.read_bytes() == downloaded

    async def test_t2i_url_download_retries_without_resubmitting_post(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        """产物 URL 下载遇到短暂读超时时只重试 GET，绝不重发付费 images.generate。"""
        from tests.fakes import bounded_poll_clock

        monkeypatch.delenv("ARK_API_KEY", raising=False)
        response = {"data": [{"url": "https://gateway/retry.png"}]}
        downloaded = b"downloaded-after-retry"

        backend = ArkImageBackend(api_key="test-key")
        output = tmp_path / "retry.png"
        request = ImageGenerationRequest(prompt="a cat", output_path=output)

        with capture_http() as router, bounded_poll_clock():
            submit = router.post(_GENERATIONS_URL).respond(200, json=response)
            download = router.get("https://gateway/retry.png").mock(
                side_effect=[
                    httpx2.ReadTimeout("transient download timeout"),
                    httpx2.Response(200, content=downloaded),
                ]
            )
            result = await backend.generate(request)

        assert submit.call_count == 1
        assert download.call_count == 2

        assert result.image_path == output
        assert output.read_bytes() == downloaded


async def test_corrupt_and_missing_references_are_reported_before_submission(tmp_path):
    from lib.backends.image_errors import ImageCapabilityError
    from tests.http_capture import capture_http

    backend = ArkImageBackend(api_key="test")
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


@pytest.mark.parametrize(
    ("response", "exc_match"),
    [
        (httpx2.Response(200, text="<html>not json</html>"), r"Expecting value"),
        (httpx2.Response(200, json=["not", "a", "dict"]), r"不是 JSON 对象"),
    ],
)
async def test_non_json_or_non_dict_200_keeps_external_image_lease_ambiguous(
    tmp_path: Path, response: httpx2.Response, exc_match: str
) -> None:
    """2xx 响应解析失败属于提交后歧义态，外部取图租约必须保留为 ambiguous 而非提前按 settled 回收。"""
    from lib.backends.external_image_inputs import (
        external_image_lease_context,
        get_external_image_supply_adapter,
        install_external_image_supply_adapter,
    )

    outcomes: list[tuple[tuple[str, ...], str]] = []

    class _Adapter:
        async def ensure_ready(self, session_factory) -> None:
            return None

        async def issue_url_for_path(self, session_factory, *, path, holder_kind, holder_id, data_root):
            return f"https://signed.example.invalid/{path.name}", "ark-lease-1"

        async def mark_outcome(self, session_factory, *, lease_ids, outcome) -> None:
            outcomes.append((tuple(lease_ids), outcome))

    ref = tmp_path / "ref.png"
    ref.write_bytes(image_bytes())
    backend = ArkImageBackend(api_key="test-key").with_prefer_image_url(True)
    request = ImageGenerationRequest(
        prompt="p",
        output_path=tmp_path / "out.png",
        reference_images=[ReferenceImage(path=str(ref))],
    )

    previous = get_external_image_supply_adapter()
    install_external_image_supply_adapter(_Adapter())
    try:
        with (
            capture_http() as router,
            external_image_lease_context(session_factory=object(), holder_kind="task", holder_id="t-1"),
        ):
            router.post(_GENERATIONS_URL).mock(return_value=response)
            with pytest.raises(ValueError, match=exc_match):
                await backend.generate(request)
    finally:
        install_external_image_supply_adapter(previous)

    assert outcomes == [(("ark-lease-1",), "ambiguous")]
