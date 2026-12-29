"""ArkImageBackend 单元测试。"""

import base64
from pathlib import Path

import httpx2
import pytest

from lib.backends.ark_shared import ARK_BASE_URL
from lib.backends.image_backends.ark import ArkImageBackend, ArkSeedream3ImageBackend
from lib.backends.image_backends.base import (
    ImageGenerationRequest,
    ImageRequestFacts,
    ReferenceImage,
)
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

    async def test_explicit_image_size_overrides_aspect_ratio(self, backend, generate_route, tmp_path: Path):
        """caller 显式传入 image_size（如 grid 路径的 '2K'）必须保留，不被 aspect_ratio 推导覆盖。"""
        request = ImageGenerationRequest(
            prompt="x", output_path=tmp_path / "g.png", aspect_ratio="9:16", image_size="2K"
        )
        await backend.generate(request)
        assert request_json(generate_route.calls.last.request)["size"] == "2K"

    @pytest.mark.parametrize("backend_cls", [ArkImageBackend, ArkSeedream3ImageBackend])
    async def test_t2i_disables_watermark(self, backend_cls, generate_route, tmp_path: Path):
        backend = backend_cls(api_key="test-key")
        await backend.generate(ImageGenerationRequest(prompt="a cat", output_path=tmp_path / "out.png"))

        assert request_json(only_request(generate_route))["watermark"] is False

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
        assert call_kwargs["watermark"] is False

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
