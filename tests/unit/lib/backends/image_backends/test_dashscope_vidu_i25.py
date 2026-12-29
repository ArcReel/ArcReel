"""百炼 Vidu 图片端点的预填、通道上限与预估用量。"""

import pytest

from arcreel_catalog_core import Meter, PriceRow, PriceTable
from lib.backends.endpoint_prefill import infer_builtin_endpoint, infer_endpoint
from lib.backends.image_backends.base import ImageRequestFacts
from lib.backends.image_backends.registry import channel_required_url_image_slots, describe_image_endpoint
from lib.backends.image_usage import estimate_builtin_image_usage
from lib.billing.metering import Unpriced, UnpricedReason, Usage, price_usage
from lib.catalog import query as catalog
from lib.custom_provider.endpoints import get_endpoint_spec
from lib.custom_provider.metering import custom_image_estimate

_I25 = "dashscope-vidu-i25-image"


@pytest.mark.parametrize(
    ("model", "endpoint", "limit"),
    [
        ("vidu-i2.5-fos_reference2image", _I25, 16),
        ("vidu-i2.5-solis_reference2image", _I25, 16),
        ("viduq3.1-fast_reference2image", "dashscope-vidu-image", 14),
    ],
)
def test_vidu_images_prefill_the_matching_contract(model, endpoint, limit):
    assert infer_builtin_endpoint("dashscope", "image", model) == endpoint
    assert infer_builtin_endpoint("dashscope", "image", f"vidu/{model}") == endpoint
    assert infer_endpoint(f"vidu/{model}", "openai", "image") == endpoint
    assert infer_endpoint(model, "openai", "image") != endpoint
    assert describe_image_endpoint(endpoint).limits["max_reference_images"] == limit
    assert channel_required_url_image_slots(endpoint) == frozenset({"reference_images"})


def test_unknown_estimate_stays_empty_for_builtin_and_custom_providers(monkeypatch: pytest.MonkeyPatch):
    facts = ImageRequestFacts(
        model="vidu/vidu-i2.5-solis_reference2image", aspect_ratio="16:9", image_size="4K", reference_count=16
    )
    monkeypatch.setattr(catalog, "provider_model_endpoint", lambda *args: _I25)
    builtin = estimate_builtin_image_usage("dashscope", facts)
    custom = custom_image_estimate(get_endpoint_spec(_I25).metering_backend, facts)
    assert builtin == custom == Usage()
    meter = Meter(meter="output_images", dims=(), rows=(PriceRow(when={}, price=1),))
    table = PriceTable(currency="USD", meters=(meter,))
    assert price_usage(table, builtin, multiplier=1, estimate=True) == Unpriced(UnpricedReason.NO_USAGE_ESTIMATE)
