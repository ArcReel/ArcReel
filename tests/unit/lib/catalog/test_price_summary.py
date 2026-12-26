from arcreel_catalog_core import Meter, PriceRow, PriceTable
from lib.catalog.price_summary import PriceSummary, PriceSummaryItem, summarize_price


def test_decision_price_summary_prioritizes_input_meters() -> None:
    images = Meter(meter="input_images", dims=(), rows=(PriceRow(when={}, price=0.01),))
    audio = Meter(meter="audio_input_tokens", dims=(), rows=(PriceRow(when={}, price=2),))
    video = Meter(meter="video_tokens", dims=(), rows=(PriceRow(when={}, price=3),))
    tokens = Meter(meter="uncached_input_tokens", dims=(), rows=(PriceRow(when={}, price=1),))

    assert summarize_price(
        PriceTable(currency="USD", meters=(images, audio, video, tokens)), "decision"
    ) == PriceSummary(
        "USD",
        (PriceSummaryItem("uncached_input_tokens", 1, 1, 1_000_000), PriceSummaryItem("video_tokens", 3, 3, 1_000_000)),
    )
    assert summarize_price(PriceTable(currency="USD", meters=(images, audio)), "decision") == PriceSummary(
        "USD",
        (PriceSummaryItem("audio_input_tokens", 2, 2, 1_000_000), PriceSummaryItem("input_images", 0.01, 0.01, 1)),
    )
