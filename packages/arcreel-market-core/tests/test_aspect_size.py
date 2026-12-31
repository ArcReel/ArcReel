"""测试统一尺寸机制 arcreel_market_core/aspect_size.py：

核心不变量——比例零偏差 + 长宽被 round_to 整除 + 夹取保持比例（t≥1 floor）。
"""

import logging

import pytest

from arcreel_market_core.aspect_size import (
    IMAGE_TIER_SHORT_EDGE,
    VIDEO_TIER_SHORT_EDGE,
    aspect_size,
    parse_aspect_ratio,
    parse_pixel_size,
    resolution_to_short_edge,
)


@pytest.mark.parametrize("separator", ["x", "X", "×", "*"])
def test_parse_pixel_size_preserves_orientation(separator):
    assert parse_pixel_size(f" 1280 {separator} 704 ") == (1280, 704)


@pytest.mark.parametrize("invalid", ["", "720p", "720", "16:9", "0x720", "1280x0", "-1x2", "1x2x3"])
def test_parse_pixel_size_rejects_non_sizes(invalid):
    assert parse_pixel_size(invalid) is None


def test_aspect_size_round_down_never_exceeds_target_short_edge():
    assert aspect_size("5:4", 1080, round_to=8, round_down=True) == (1320, 1056)
    assert aspect_size("16:9", 480, round_to=8, round_down=True) == (768, 432)
    assert aspect_size("16:9", 1080, round_to=8, round_down=True) == (1920, 1080)


@pytest.mark.parametrize("bad", ["", "abc", "9:0", "0:16", "-9:16", "9", "9:16:1"])
def test_parse_aspect_ratio_invalid_falls_back(bad, caplog):
    with caplog.at_level(logging.WARNING):
        assert parse_aspect_ratio(bad) == (9, 16)
    assert any("aspect_ratio" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    ("aspect", "short", "expected"),
    [
        ("9:16", 720, (720, 1280)),
        ("9:16", 1024, (1008, 1792)),
        ("9:16", 1440, (1440, 2560)),
        ("9:16", 2160, (2160, 3840)),
        ("3:4", 768, (768, 1024)),
        ("16:9", 720, (1280, 720)),
        ("1:1", 720, (720, 720)),
    ],
)
def test_aspect_size_known_samples(aspect, short, expected):
    assert aspect_size(aspect, short, round_to=16) == expected


def test_aspect_size_t_floor_never_zero():
    w, h = aspect_size("9:16", 10, round_to=16)
    assert (w, h) == (144, 256)


def test_aspect_size_max_long_edge_floor_keeps_min_legal():
    w, h = aspect_size("9:16", 720, round_to=16, max_long_edge=100)
    assert (w, h) == (144, 256)


@pytest.mark.parametrize(
    ("max_pixels", "expected"),
    [(4096**2, (1008, 1792)), (1024**2, (720, 1280))],
)
def test_aspect_size_takes_stricter_of_two_clamps(max_pixels, expected):
    assert aspect_size("9:16", 2160, round_to=16, max_long_edge=2000, max_total_pixels=max_pixels) == expected


def test_aspect_size_extreme_ratio_warns(caplog):
    with caplog.at_level(logging.WARNING):
        aspect_size("21:9", 720, round_to=16, max_ratio=3.0)
    assert not any("超出后端支持上限" in r.message for r in caplog.records)
    with caplog.at_level(logging.WARNING):
        aspect_size("32:9", 720, round_to=16, max_ratio=3.0)
    assert any("超出后端支持上限" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    ("tier", "expected"),
    [("512px", 512), ("1K", 1024), ("2K", 1440), ("4K", 2160), ("2k", 1440), ("4K ", 2160)],
)
def test_resolution_tier_word(tier, expected):
    assert resolution_to_short_edge(tier, tier_map=IMAGE_TIER_SHORT_EDGE) == expected


@pytest.mark.parametrize(
    ("tier", "expected"),
    [("480p", 480), ("720p", 720), ("1080p", 1080), ("4K", 2160), ("1080P", 1080)],
)
def test_resolution_video_tier_word(tier, expected):
    assert resolution_to_short_edge(tier, tier_map=VIDEO_TIER_SHORT_EDGE) == expected


@pytest.mark.parametrize("value", ["garbage", "²"])
def test_resolution_unparseable_falls_back_with_warning(value, caplog):
    with caplog.at_level(logging.WARNING):
        assert resolution_to_short_edge(value, tier_map=IMAGE_TIER_SHORT_EDGE) == 720
    assert any("无法解析 resolution" in r.message for r in caplog.records)


@pytest.mark.parametrize(("ratio", "expected"), [("16:9", (1280, 720)), ("1:1", (816, 816)), ("5:2", (1280, 512))])
def test_minimum_pixels_rounds_up_to_first_exact_multiple(ratio, expected):
    assert aspect_size(ratio, 1, min_total_pixels=655_360, strict=True) == expected


@pytest.mark.parametrize("ratio", ["0:1", "auto", "301:100", "241:240", "201:200"])
def test_strict_size_rejects_invalid_or_infeasible_ratios(ratio):
    with pytest.raises(ValueError, match=ratio):
        aspect_size(ratio, 1024, max_ratio=3, max_long_edge=3840, max_total_pixels=8_294_400, strict=True)
