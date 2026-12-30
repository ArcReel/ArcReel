"""Tests for VideoDraftFacts and video_stage pricing dimension in arcreel-catalog-core."""

from arcreel_catalog_core import (
    DIMENSIONS,
    VIDEO_STAGES,
    CatalogEntry,
    Meter,
    PriceRow,
    PriceTable,
    VideoDraftFacts,
    VideoFacts,
    check_entry,
    dump_entry,
    is_valid_dimension_value,
    parse_entry,
)


def _video_entry_payload(
    *,
    draft: dict[str, object] | None = None,
    price: dict[str, object] | None = None,
) -> dict[str, object]:
    facts: dict[str, object] = {
        "durations": [5, 10],
        "resolutions": ["480p", "1080p"],
        "text_to_video": True,
        "first_frame": True,
    }
    if draft is not None:
        facts["draft"] = draft
    payload: dict[str, object] = {
        "maker": "kuaishou",
        "name": "kling-4.5-preview",
        "media_type": "video",
        "display_name": "Kling 4.5 Preview",
        "facts": facts,
    }
    if price is not None:
        payload["price"] = price
    return payload


def test_video_stage_dimension_closed_vocabulary() -> None:
    assert DIMENSIONS["video_stage"] == "video_stage"
    assert VIDEO_STAGES == ("direct", "draft", "draft_upgrade")
    for stage in VIDEO_STAGES:
        assert is_valid_dimension_value("video_stage", stage)
    assert not is_valid_dimension_value("video_stage", "preview")
    assert not is_valid_dimension_value("video_stage", True)


def test_video_draft_facts_roundtrip_and_strict_check() -> None:
    raw = _video_entry_payload(
        draft={"resolutions": ["480p"], "upgrade_resolutions": ["1080p"], "ttl_hours": 336},
        price={
            "currency": "CNY",
            "meters": [
                {
                    "meter": "output_seconds",
                    "dims": ["resolution", "video_stage"],
                    "rows": [
                        {"when": {"resolution": "480p", "video_stage": "draft"}, "price": 0.3},
                        {"when": {"resolution": "1080p", "video_stage": "draft_upgrade"}, "price": 1.2},
                        {"when": {"resolution": "1080p", "video_stage": "direct"}, "price": 1.5},
                    ],
                }
            ],
        },
    )
    assert check_entry(raw) == []
    parsed = parse_entry(raw)
    assert isinstance(parsed.facts, VideoFacts)
    assert parsed.facts.draft == VideoDraftFacts(
        resolutions=("480p",),
        upgrade_resolutions=("1080p",),
        ttl_hours=336,
    )
    assert parsed.price is not None
    assert parsed.price.is_priceable

    dumped = dump_entry(parsed)
    assert check_entry(dumped) == []
    assert parse_entry(dumped) == parsed


def test_video_draft_facts_rejects_empty_resolutions_and_stage_default() -> None:
    bad_draft = _video_entry_payload(
        draft={"resolutions": [], "upgrade_resolutions": [], "ttl_hours": 0},
    )
    codes = {issue.code for issue in check_entry(bad_draft)}
    assert {"empty_draft_resolutions", "empty_upgrade_resolutions", "invalid_positive_int"} <= codes

    bad_default = _video_entry_payload(
        draft={"resolutions": ["480p"], "upgrade_resolutions": ["1080p"]},
        price={
            "currency": "CNY",
            "meters": [
                {
                    "meter": "output_seconds",
                    "dims": ["resolution", "video_stage"],
                    "rows": [{"when": {"resolution": "1080p", "video_stage": "direct"}, "price": 1.5}],
                    "defaults": {"video_stage": "direct"},
                }
            ],
        },
    )
    assert any(issue.code == "video_stage_default_forbidden" for issue in check_entry(bad_default))


def test_legacy_entry_without_draft_parses_cleanly() -> None:
    raw = _video_entry_payload()
    assert check_entry(raw) == []
    parsed = parse_entry(raw)
    assert isinstance(parsed, CatalogEntry)
    assert isinstance(parsed.facts, VideoFacts)
    assert parsed.facts.draft is None
    dumped_facts = dump_entry(parsed)["facts"]
    assert isinstance(dumped_facts, dict)
    assert "draft" not in dumped_facts


def test_price_table_with_only_resolution_remains_priceable() -> None:
    table = PriceTable(
        currency="CNY",
        meters=(
            Meter(
                meter="output_seconds",
                dims=("resolution",),
                rows=(PriceRow({"resolution": "480p"}, 0.4), PriceRow({"resolution": "1080p"}, 1.5)),
            ),
        ),
    )
    assert table.is_priceable
