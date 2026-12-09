"""万相 / happyhorse 家族判定的组合矩阵回归测试（公开路由、公开能力与时长档三处一致性）。"""

import itertools

import pytest

from lib.backends.video_backends.dashscope import DashScopeVideoBackend
from lib.custom_provider.duration_presets import infer_supported_durations
from lib.custom_provider.endpoints import infer_endpoint

_PREFIX_SEPS = ["-", "_", ""]
_MODALITY_SEPS = ["-", "_"]
_CASE_FNS = [str.lower, str.upper, str.title]


def _build(prefix_sep: str, version: str, modality_sep: str, modality: str) -> str:
    return f"wan{prefix_sep}{version}{modality_sep}{modality}"


def _wan27_ids_with_modality() -> list[tuple[str, str]]:
    return [
        (case_fn(_build(prefix_sep, "2.7", modality_sep, modality)), modality)
        for prefix_sep, modality_sep, modality, case_fn in itertools.product(
            _PREFIX_SEPS, _MODALITY_SEPS, ["t2v", "i2v", "r2v"], _CASE_FNS
        )
    ]


def _wan3_ids() -> list[str]:
    return [
        case_fn(_build(prefix_sep, "3", modality_sep, modality))
        for prefix_sep, modality_sep, modality, case_fn in itertools.product(
            _PREFIX_SEPS, _MODALITY_SEPS, ["turbo", "video"], _CASE_FNS
        )
    ]


@pytest.mark.parametrize(("model_id", "modality"), _wan27_ids_with_modality())
def test_wan27_alias_routes_capabilities_and_durations_consistently(model_id: str, modality: str) -> None:
    assert infer_endpoint(model_id, "openai") == (
        "dashscope-reference-voice-video" if modality == "r2v" else "dashscope-always-on-video"
    )
    assert DashScopeVideoBackend.video_capabilities_for_model(model_id).max_prompt_chars == 5000
    assert infer_supported_durations(model_id) == list(range(2, 16))


@pytest.mark.parametrize("modality_word", ["image-to-video", "image2video", "image_to_video"])
@pytest.mark.parametrize("prefix_sep", _PREFIX_SEPS)
@pytest.mark.parametrize("case_fn", _CASE_FNS)
def test_wan27_image_to_video_alias_normalizes_to_i2v(prefix_sep: str, modality_word: str, case_fn: type[str]) -> None:
    model_id = case_fn(f"wan{prefix_sep}2.7-{modality_word}")
    assert infer_endpoint(model_id, "openai") == "dashscope-always-on-video"
    assert DashScopeVideoBackend.video_capabilities_for_model(model_id).max_prompt_chars == 5000


@pytest.mark.parametrize("prefix_sep", _PREFIX_SEPS)
@pytest.mark.parametrize("case_fn", _CASE_FNS)
def test_wan27_pure_image_variant_routes_to_image(prefix_sep: str, case_fn: type[str]) -> None:
    model_id = case_fn(f"wan{prefix_sep}2.7-image")
    assert infer_endpoint(model_id, "openai") == "openai-images"


@pytest.mark.parametrize("model_id", _wan3_ids())
def test_wan3_alias_routes_capabilities_and_durations_consistently(model_id: str) -> None:
    assert infer_endpoint(model_id, "openai") == "dashscope-wan3-video"
    assert DashScopeVideoBackend.video_capabilities_for_model(model_id).max_prompt_chars == 20000
    assert infer_supported_durations(model_id) == list(range(2, 31))


@pytest.mark.parametrize("version", ["2.1", "2.2"])
@pytest.mark.parametrize("modality", ["t2v", "i2v", "r2v"])
@pytest.mark.parametrize("prefix_sep", _PREFIX_SEPS)
@pytest.mark.parametrize("case_fn", _CASE_FNS)
def test_wan2x_non_27_dash_form_stays_generic_dot_form_stays_native(
    prefix_sep: str, modality: str, version: str, case_fn: type[str]
) -> None:
    model_id = case_fn(_build(prefix_sep, version, "-", modality))
    expected_endpoint = "dashscope-video" if prefix_sep == "" else "openai-video"
    assert infer_endpoint(model_id, "openai") == expected_endpoint
    assert DashScopeVideoBackend.video_capabilities_for_model(model_id).max_prompt_chars is None
    assert infer_supported_durations(model_id) == [4, 5]


@pytest.mark.parametrize(
    ("model_id", "expected_endpoint", "expected_prompt_limit"),
    [
        # Decorated wan2.7 and happyhorse
        ("proxy/wan-2.7-r2v", "dashscope-reference-voice-video", 5000),
        ("proxy/wan_2.7_t2v", "dashscope-always-on-video", 5000),
        ("vendor-wan2.7-i2v-0715", "dashscope-always-on-video", 5000),
        ("image-proxy/wan-2.7-i2v", "dashscope-always-on-video", 5000),
        ("proxy-image/wan_2.7-r2v", "dashscope-reference-voice-video", 5000),
        ("vendorwan2.7-videoedit-proxy/wan2.7-r2v", "dashscope-reference-voice-video", 5000),
        ("wan2.7s2v-proxy/wan2.7-i2v", "dashscope-always-on-video", 5000),
        ("proxy-videoeditor/wan2.7-i2v", "dashscope-always-on-video", 5000),
        ("proxy-videoedit-service/wan_2.7-r2v", "dashscope-reference-voice-video", 5000),
        ("proxy/happyhorse-1.0-r2v", "dashscope-reference-video", None),
        ("happyhorse-1.0-r2v-0715", "dashscope-reference-video", None),
        # Wan3 with videoedit decoration still stays wan3
        ("proxy-videoedit/wan3-turbo", "dashscope-wan3-video", 20000),
        ("wan-3-turbo-videoedit", "dashscope-wan3-video", 20000),
        # Boundary false positives rejected
        ("swan2.7-r2v", "openai-video", None),
        ("vendorwan2.7-t2v", "openai-video", None),
        ("wan20-i2v", "openai-video", None),
        ("wan27-r2v", "openai-video", None),
        ("swan2.1-kf2v", "openai-video", None),
        ("wan2.7-i2vfoo", "openai-video", None),
        ("wan2.7foo-r2v", "openai-video", None),
        ("swan3", "openai-video", None),
        ("vendorwan3", "openai-video", None),
        ("wan30", "openai-video", None),
        ("myhappyhorse-1.0-r2v", "openai-chat", None),
        ("happyhorsefoo-t2v", "openai-chat", None),
        # Image variants stay openai-images
        ("wan-2.7-fooimage-to-video", "openai-images", None),
        ("wan-2.7-image-to-videofoo", "openai-images", None),
        ("swan2.7-image", "openai-images", None),
        ("vendorwan2.7-image", "openai-images", None),
        ("wan3.0-image-edit", "openai-images", ...),
        ("wan-3-turbo-image-preview", "openai-images", ...),
        ("s2v-proxy/wan2.7-image", "openai-images", None),
        ("v2v-service/wan-2.7-image", "openai-images", None),
        ("image-to-video-proxy/swan2.7-image", "openai-images", None),
        ("image-to-video-proxy/vendorwan2.7-image", "openai-images", None),
        ("image-to-video-proxy/wan2.7-image", "openai-images", None),
        ("video-continuation-proxy/wan-2.7-image", "openai-images", None),
        # Unsupported video modalities stay openai-video
        ("image-proxy/wan-2.7-s2v", "openai-video", None),
        ("image-proxy/wan-2.7-v2v", "openai-video", None),
        ("wan2.7-videoedit", "openai-video", None),
        ("wan2.7-i2v-s2v", "openai-video", None),
        ("wan-2.7-r2v-v2v", "openai-video", None),
        ("wan2.7-i2v-videoedit", "openai-video", None),
        ("wan2.7-r2v-videoedit", "openai-video", None),
        ("wan_2.7-videoedit-0715", "openai-video", None),
        ("wan-2.7-v2v", "openai-video", None),
        ("wan_2.7-foo", "openai-video", None),
        ("wan-2.7-s2v-0715", "openai-video", None),
        ("wan2.6-image-to-video", "openai-video", None),
        ("wan2.1-image-to-video", "openai-video", None),
        ("wan-2.2-image-to-video", "openai-video", None),
        ("wan_2.6-image2video", "openai-video", None),
        ("minimax-s2v-swan", "openai-video", None),
        ("minimax-s2v-swan2", "openai-video", None),
        ("wan2-s2v", "openai-video", None),
        ("wan-2-s2v", "openai-video", None),
        ("wan_2-s2v", "openai-video", None),
        ("wan-2.2-s2v", "openai-video", None),
        ("wan_2.6-s2v", "openai-video", None),
        ("vendorwan2.7-s2v", "openai-video", None),
    ],
)
def test_classification_boundary_and_decoration_matrix(
    model_id: str, expected_endpoint: str, expected_prompt_limit: object
) -> None:
    assert infer_endpoint(model_id, "openai") == expected_endpoint
    if expected_prompt_limit is not ...:
        assert DashScopeVideoBackend.video_capabilities_for_model(model_id).max_prompt_chars == expected_prompt_limit


@pytest.mark.parametrize(
    "model_id",
    [
        "wan2.7-videoedit",
        "wan2.7-i2v-videoedit",
        "wan2.7-i2v-s2v",
        "wan-2.7-r2v-v2v",
        "wan-2.7-v2v",
        "wan_2.7-foo",
        "wan-2.7-s2v-0715",
    ],
)
def test_excluded_wan27_modalities_do_not_inherit_family_duration_preset(model_id: str) -> None:
    assert infer_supported_durations(model_id) != list(range(2, 16))
