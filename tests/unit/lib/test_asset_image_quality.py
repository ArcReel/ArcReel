from unittest.mock import Mock

from lib.config.resolver import reference_limits_from_config
from lib.prompts.prompt_builders import (
    build_asset_view_prompt,
    build_character_derivative_prompt,
    build_character_prompt,
    build_character_view_pack_prompt,
)
from lib.video_runtime.image_resolution import image_output_resolution


def test_asset_resolution_respects_overrides_and_capabilities():
    snapshot = Mock(provider_id="p", model_id="m", effective={"resolutions": ("1K", "2K")}, default_resolution=None)
    assert image_output_resolution({}, snapshot, asset=True) == "2K"
    assert image_output_resolution({}, snapshot, asset=False) is None
    assert image_output_resolution({"model_settings": {"p/m": {"resolution": "1K"}}}, snapshot, asset=True) == "1K"
    assert image_output_resolution({"_target_image_resolution": "4K"}, snapshot, asset=True) == "4K"
    snapshot.effective = {"resolutions": ["1K"]}
    assert image_output_resolution({}, snapshot, asset=True) is None


def test_inline_provider_limits():
    mb = 1024 * 1024
    assert reference_limits_from_config({}, "other") == (8 * mb, 4 * mb)
    assert reference_limits_from_config({}, "gemini-aistudio") == (16 * mb, 6 * mb)
    assert reference_limits_from_config({"reference_single_max_bytes": "1234"}, "gemini-vertex") == (16 * mb, 1234)


def test_portrait_and_angles():
    assert "正面全身" in build_character_prompt("甲", "蓝衣")
    assert "三视图" not in build_character_derivative_prompt("红衣")
    pack = build_character_view_pack_prompt("甲", "蓝衣")
    assert "2×2" in pack
    for slot, label, position in [("closeup", "正脸特写", "右上"), ("side", "90°", "左下"), ("back", "正背面", "右下")]:
        assert label in build_asset_view_prompt("character", slot, "甲", "蓝衣")
        assert position + "：" + label in pack
