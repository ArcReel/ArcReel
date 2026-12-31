from arcreel_catalog_core import BUILTIN_ENDPOINTS, endpoint_version_floor, provider_endpoint_options


def test_dashscope_z_image_is_optional_since_1_2_0():
    options = provider_endpoint_options("dashscope", "image")
    assert options is not None
    assert options.default == "dashscope-qwen-image"
    assert "dashscope-z-image" in options.endpoints
    assert BUILTIN_ENDPOINTS["dashscope-z-image"].media_type == "image"
    assert endpoint_version_floor("dashscope", "image", "dashscope-z-image") == "1.2.0"


def test_breezeblue_audio_endpoint():
    options = provider_endpoint_options("breezeblue", "audio")
    assert options is not None
    assert options.default == "breezeblue-tts"
    assert endpoint_version_floor("breezeblue", "audio", options.default) == "1.3.0"
