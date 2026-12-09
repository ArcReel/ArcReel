"""DashScope 跨层契约测试：目录计价、自定义 endpoint 派发、能力 fallthrough 与路由推断。"""

import pytest

from lib.backends.providers import PROVIDER_DASHSCOPE
from lib.custom_provider.backends import CustomVideoBackend
from lib.custom_provider.capabilities import two_sided_video_capabilities
from lib.custom_provider.endpoints import get_endpoint_spec, infer_endpoint
from lib.db.models.custom_provider import CustomProvider
from tests.catalog_support import builtin_price
from tests.custom_backend_support import create_custom_backend


class TestCatalogPricing:
    def test_text_and_image_cny(self):
        text_amount, text_cur = builtin_price(
            PROVIDER_DASHSCOPE,
            "qwen-plus",
            "text",
            {"uncached_input_tokens": 100_000, "output_tokens": 100_000},
        )
        assert (text_cur, text_amount) == ("CNY", pytest.approx(0.28))

        img_amount, img_cur = builtin_price(PROVIDER_DASHSCOPE, "qwen-image-2.0", "image", {"output_images": 1})
        assert (img_cur, img_amount) == ("CNY", pytest.approx(0.2))

    @pytest.mark.parametrize(
        ("model", "seconds", "resolution", "expected"),
        [
            ("happyhorse-1.0-i2v", 5, "720p", 4.5),
            ("happyhorse-1.0-i2v", 5, "1080p", 8.0),
            *(
                (model, 10, resolution, expected)
                for model in ("happyhorse-1.1-t2v", "happyhorse-1.1-i2v", "happyhorse-1.1-r2v")
                for resolution, expected in (("480p", 4.5), ("720p", 9.0), ("1080p", 12.0))
            ),
            ("wan2.7-r2v", 10, "1080p", 10.0),
        ],
    )
    def test_video_resolution_pricing(self, model: str, seconds: int, resolution: str, expected: float):
        amount, cur = builtin_price(
            PROVIDER_DASHSCOPE, model, "video", {"output_seconds": seconds}, {"resolution": resolution}
        )
        assert cur == "CNY"
        assert amount == pytest.approx(expected)


def test_custom_endpoint_dispatch_and_fallthrough():
    provider = CustomProvider(
        id=9,
        display_name="DashScope Custom",
        discovery_format="openai",
        base_url="https://dashscope.aliyuncs.com",
        api_key="sk-test",
    )
    result = create_custom_backend(
        provider=provider, model_id="happyhorse-1.0-r2v", endpoint="dashscope-reference-video"
    )
    assert isinstance(result, CustomVideoBackend)
    assert result.model == "happyhorse-1.0-r2v"
    assert get_endpoint_spec("dashscope-video").video_max_reference_images is None
    assert (
        two_sided_video_capabilities(endpoint="dashscope-video", model_id="happyhorse-1.0-r2v").max_reference_images
        == 9
    )
    assert two_sided_video_capabilities(endpoint="dashscope-video", model_id="wan2.7-r2v").max_reference_images == 5


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("happyhorse-1.0-r2v", "dashscope-reference-video"),
        ("wan2.7-i2v", "dashscope-always-on-video"),
        ("wan2.7-image", "openai-images"),
        ("qwen-image-2.0", "openai-images"),
        ("doubao-seedance-1.5-pro", "ark-seedance-1"),
        ("sora-2", "openai-video"),
        ("gpt-5.4", "openai-chat"),
    ],
)
def test_infer_endpoint_routing(model: str, expected: str):
    assert infer_endpoint(model, "openai") == expected
