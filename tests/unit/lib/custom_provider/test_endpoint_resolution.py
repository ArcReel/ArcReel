"""Pure unit tests for endpoint definition -> EndpointSpec projection (declarative + ComfyUI)."""

import json

import pytest

from arcreel_market_core.video_backend_contract import ReferenceAudioMode, VideoAudioMode
from lib.backends.image_backends.base import ImageCapability
from lib.custom_provider import is_custom_endpoint
from lib.custom_provider.backends import CustomImageBackend, CustomVideoBackend
from lib.custom_provider.comfyui.failures import ComfyuiError
from lib.custom_provider.endpoint_resolution import derive_mirror_columns, endpoint_spec_from_row
from lib.custom_provider.endpoints import ENDPOINT_REGISTRY, ProviderConnectionSnapshot, get_endpoint_spec
from lib.db.models.custom_endpoint import CustomEndpoint
from lib.generation.task_failure import FAILURE_CODE_KEYS
from tests.factories import comfyui_endpoint_definition, custom_endpoint_definition, image_endpoint_definition


def _row(definition: dict, *, endpoint_id: int = 7) -> CustomEndpoint:
    return CustomEndpoint(
        id=endpoint_id,
        definition=definition,
        kind=str(definition.get("kind", "declarative")),
        schema_version=str(definition.get("schema_version", "1.0.0")),
        media_type=str(definition.get("media_type", "video")),
        display_name=str(definition.get("meta", {}).get("name", "test")),
    )


def _provider(base_url: str = "https://relay.test") -> ProviderConnectionSnapshot:
    return ProviderConnectionSnapshot(id=None, provider_id="custom-1", base_url=base_url, api_key="sk")


def test_builtin_registry_keys_never_collide_with_custom_prefix():
    assert not [key for key in ENDPOINT_REGISTRY if is_custom_endpoint(key)]


def test_declarative_image_projection_and_backend_dispatch():
    t2i_def = image_endpoint_definition()
    assert derive_mirror_columns(t2i_def).media_type == "image"
    t2i_spec = endpoint_spec_from_row(_row(t2i_def))
    assert t2i_spec.media_type == "image"
    assert t2i_spec.image_capabilities == frozenset({ImageCapability.TEXT_TO_IMAGE})
    assert t2i_spec.video_caps_for_model is None

    backend = t2i_spec.build_backend(_provider(), "gpt-image-2")
    assert isinstance(backend, CustomImageBackend)
    assert (backend.name, backend.model) == ("custom-1", "gpt-image-2")
    assert backend.capabilities == {ImageCapability.TEXT_TO_IMAGE}

    i2i_def = image_endpoint_definition(
        capabilities={"text_to_image": True, "image_to_image": True, "max_reference_images": 4}
    )
    assert endpoint_spec_from_row(_row(i2i_def)).image_capabilities == frozenset(
        {ImageCapability.TEXT_TO_IMAGE, ImageCapability.IMAGE_TO_IMAGE}
    )


def test_comfyui_capability_and_audio_derivation():
    assert derive_mirror_columns(comfyui_endpoint_definition(media_type="image")).kind == "comfyui"
    base_spec = endpoint_spec_from_row(_row(comfyui_endpoint_definition()))
    assert (base_spec.key, base_spec.kind, base_spec.media_type, base_spec.source) == (
        "ce-7",
        "comfyui",
        "video",
        "custom",
    )
    assert base_spec.video_caps_for_model is not None
    caps = base_spec.video_caps_for_model("wan-t2v", None)
    assert (caps.text_to_video, caps.first_frame, caps.max_reference_images) == (True, False, 0)
    assert (caps.reference_audio_mode, caps.max_reference_audio_count, caps.max_prompt_chars) == (
        ReferenceAudioMode.NONE,
        0,
        None,
    )
    assert (base_spec.end_image_capable, base_spec.reference_audio_capable) == (False, False)

    # Binding start/end images ignores model name and reaches transport bits
    framed = comfyui_endpoint_definition()
    framed["bindings"]["start_image"] = [{"node": "11", "input": "image", "class_type": "LoadImage"}]
    framed["bindings"]["end_image"] = [{"node": "12", "input": "image", "class_type": "LoadImage"}]
    framed_spec = endpoint_spec_from_row(_row(framed))
    assert framed_spec.video_caps_for_model is not None
    assert framed_spec.video_caps_for_model("wan", None) == framed_spec.video_caps_for_model("other", None)
    assert framed_spec.video_caps_for_model("wan", None).first_frame is True
    assert framed_spec.end_image_capable is True

    # Audio chain detected on VHS_VideoCombine is always-on
    with_audio = comfyui_endpoint_definition()
    with_audio["workflow"]["20"] = {"class_type": "VHS_VideoCombine", "inputs": {"audio": ["21", 0]}}
    with_audio["bindings"]["output"] = [{"node": "20", "class_type": "VHS_VideoCombine"}]
    audio_spec = endpoint_spec_from_row(_row(with_audio))
    assert audio_spec.video_caps_for_model is not None
    audio_caps = audio_spec.video_caps_for_model("m", None)
    assert audio_caps.audio_track is VideoAudioMode.ALWAYS_ON
    assert audio_caps.audio_track_for_route("r2v") is VideoAudioMode.ALWAYS_ON


def test_comfyui_duration_and_resolution_fixed_vs_drivable_semantics():
    def bits_of(defn: dict) -> tuple[bool, bool, bool]:
        s = endpoint_spec_from_row(_row(defn))
        return (s.duration_tier_empty, s.duration_fixed, s.duration_frame_rate_missing)

    unbound = comfyui_endpoint_definition()
    no_fps = comfyui_endpoint_definition()
    no_fps["workflow"]["5"]["inputs"]["length"] = 81
    no_fps["bindings"].pop("fps")
    no_fps["bindings"]["frames"] = [{"node": "5", "input": "length", "class_type": "EmptyLatentImage"}]
    non_roundtrip = comfyui_endpoint_definition()
    non_roundtrip["workflow"]["5"]["inputs"]["length"] = 81
    non_roundtrip["workflow"]["9"]["inputs"]["fps"] = 24
    non_roundtrip["bindings"]["frames"] = [{"node": "5", "input": "length", "class_type": "EmptyLatentImage"}]
    exact = json.loads(json.dumps(non_roundtrip))
    exact["workflow"]["9"]["inputs"]["fps"] = 16

    assert bits_of(unbound) == (True, True, False)
    assert bits_of(no_fps) == (True, False, True)
    assert bits_of(non_roundtrip) == (True, False, False)
    assert bits_of(exact) == (False, False, False)
    assert endpoint_spec_from_row(_row(exact)).endpoint_durations == [5]
    assert endpoint_spec_from_row(_row(unbound)).duration_tier_optional is True

    openai_spec = get_endpoint_spec("openai-video")
    assert (openai_spec.size_fixed, openai_spec.duration_fixed, openai_spec.duration_tier_optional) == (
        False,
        False,
        False,
    )

    # Native resolution tier matching vs pixel fallback vs fixed/unreadable
    assert endpoint_spec_from_row(_row(unbound)).native_resolution == "480p"
    off_tier = comfyui_endpoint_definition()
    off_tier["workflow"]["5"]["inputs"]["width"] = 848
    off_tier["workflow"]["5"]["inputs"]["height"] = 1504
    assert endpoint_spec_from_row(_row(off_tier)).native_resolution == "848px"

    one_sided = comfyui_endpoint_definition()
    one_sided["bindings"].pop("height")
    one_sided_spec = endpoint_spec_from_row(_row(one_sided))
    assert (one_sided_spec.size_fixed, one_sided_spec.native_resolution) == (True, None)

    non_int = comfyui_endpoint_definition()
    non_int["workflow"]["5"]["inputs"]["width"] = "832"
    assert endpoint_spec_from_row(_row(non_int)).native_resolution is None


def test_comfyui_backend_dispatch_and_error_guards():
    vid_spec = endpoint_spec_from_row(_row(comfyui_endpoint_definition()))
    vid_backend = vid_spec.build_backend(_provider("https://comfy.test"), "wan-t2v")
    assert isinstance(vid_backend, CustomVideoBackend)
    assert (vid_backend.name, vid_backend.model) == ("custom-1", "wan-t2v")

    with pytest.raises(ValueError, match="base_url"):
        vid_spec.build_backend(_provider(""), "wan-t2v")

    img_spec = endpoint_spec_from_row(_row(comfyui_endpoint_definition(media_type="image")))
    assert img_spec.image_capabilities == frozenset({ImageCapability.TEXT_TO_IMAGE})
    assert isinstance(img_spec.build_backend(_provider("https://comfy.test"), "flux"), CustomImageBackend)

    bad_media = comfyui_endpoint_definition(media_type="image")
    bad_media["media_type"] = "audio"
    with pytest.raises(ComfyuiError) as caught:
        endpoint_spec_from_row(_row(bad_media)).build_backend(_provider("https://comfy.test"), "flux")
    assert caught.value.code == "provider_unsupported_media"
    assert caught.value.code in FAILURE_CODE_KEYS

    with pytest.raises(ValueError, match="unsupported endpoint definition kind"):
        endpoint_spec_from_row(_row(custom_endpoint_definition(kind="unregistered")))
