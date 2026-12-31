import pytest

from arcreel_market_core.video_backend_contract import ReferenceAudioMode
from lib.backends.video_capabilities import video_endpoint
from lib.capabilities.kernel import IncompatibleInputsError, RequestConditions
from lib.custom_provider.capabilities import (
    custom_video_snapshot,
    synthesize_video_capabilities,
    video_capabilities_from_definition,
)
from lib.custom_provider.endpoints import comfyui_endpoint_spec, get_endpoint_spec
from lib.generation.video_request_facts import project_video_capabilities_with_facts
from tests.factories import comfyui_storyboard_voice_definition


def test_kling_multi_image_protocol_cannot_be_overridden_to_have_sound():
    caps = synthesize_video_capabilities(
        endpoint="kling-video-audio", model_id="kling-v3-omni", overrides={"reference_route_audio_track": "always_on"}
    )
    assert caps.audio_track_for_route("r2v") == "always_off"


def test_kling_keeps_tail_override_for_pro_and_applies_request_protocol():
    snapshot = custom_video_snapshot(
        endpoint="kling-video-pro-audio",
        model_id="relay",
        overrides={"last_frame": True, "audio_track": "controllable"},
    )
    assert snapshot.overrides == {"last_frame": True, "has_audio_track": True}
    for resolution, tier, available in [
        ("1080P", "std", True),
        ("720p", "PRO", True),
        ("720p", "std", False),
        ("4K", "pro", False),
    ]:
        actual = snapshot.for_request(RequestConditions("i2v", resolution, tier))
        assert actual.effective["last_frame"] is available
        assert actual.audio("i2v", requested=True).output is available
    with pytest.raises(ValueError, match="incompatible input combination"):
        snapshot.for_request(RequestConditions("r2v", inputs=frozenset({"first_frame", "reference_images"})))


def test_gemini_interactions_declares_frame_and_reference_mutual_exclusion():
    from lib.backends.video_backends.gemini_interactions import GeminiInteractionsVideoBackend
    from lib.capabilities.kernel import resolve

    endpoint = GeminiInteractionsVideoBackend.describe_video_endpoint("gemini-omni-1.2-flash")
    for inputs in (frozenset({"first_frame", "reference_images"}), frozenset({"last_frame", "reference_images"})):
        with pytest.raises(ValueError, match="incompatible input combination"):
            resolve(endpoint, request=RequestConditions("r2v", inputs=inputs))


def test_vidu_prompt_limit_is_hard_ceiling():
    endpoint = get_endpoint_spec("vidu-video-q3-turbo").video_description("viduq3-turbo")
    assert endpoint.validate({"max_prompt_chars": 3000}) == {"max_prompt_chars": 3000}
    for invalid in (5001, None):
        with pytest.raises(ValueError, match="max_prompt_chars"):
            endpoint.validate({"max_prompt_chars": invalid})
    snapshot = custom_video_snapshot(
        endpoint="vidu-video-q3-turbo", model_id="viduq3-turbo", overrides={"max_prompt_chars": 8000}
    )
    assert snapshot.effective["max_prompt_chars"] == 5000
    assert "max_prompt_chars" not in snapshot.overrides


@pytest.mark.parametrize(
    "endpoint",
    [
        "minimax-h3",
        "vidu-video-q3-drama",
        "vidu-video-q4",
        "ark-seedance-2",
        "ark-seedance-2-5",
        "dashscope-wan3-video",
        "dashscope-happywan-video",
        "dashscope-reference-voice-video",
    ],
)
def test_reference_audio_excludes_frames_but_allows_reference_images(endpoint: str):
    snapshot = custom_video_snapshot(
        endpoint=endpoint,
        model_id="relay",
        overrides={"reference_audio_mode": "direct", "max_reference_audio_count": 1, "durations": [4, 8]},
    )
    for frame in ("first_frame", "last_frame"):
        with pytest.raises(IncompatibleInputsError):
            snapshot.for_request(RequestConditions("i2v", inputs=frozenset({frame, "reference_audio"})))

    reference = snapshot.for_request(
        RequestConditions("r2v", inputs=frozenset({"reference_images", "reference_audio"}))
    )
    assert reference.effective["reference_audio_mode"] == "direct"
    assert reference.reference_images.accepts_input
    for bucket, route, tier in [("i2v", "storyboard", "soft"), ("r2v", "reference_video", "native")]:
        payload, _ = project_video_capabilities_with_facts(
            snapshot,
            {"generation_mode": route, "character_voice_binding": "reference_audio"},
            generation_type=bucket,
            requested_audio=True,
        )
        assert payload["voice_consistency"] == tier
        assert payload["supports_reference_audio"] is (tier == "native")


def test_storyboard_voice_capability_is_independent_of_binding_and_checks_end_frame():
    from dataclasses import replace

    from lib.capabilities.kernel import resolve

    spec = comfyui_endpoint_spec("ce-1", comfyui_storyboard_voice_definition())
    snapshot = custom_video_snapshot(endpoint="ce-1", model_id="talking", endpoint_spec=spec)
    for binding, tier in [("prompt", "soft"), ("reference_audio", "native")]:
        payload, _ = project_video_capabilities_with_facts(
            snapshot,
            {"generation_mode": "storyboard", "character_voice_binding": binding},
            generation_type="i2v",
            requested_audio=True,
        )
        assert payload["voice_consistency"] == tier
        assert payload["supports_reference_audio"] is True

    endpoint = replace(
        snapshot.endpoint,
        slots=snapshot.endpoint.slots | {"last_frame"},
        exclusive_inputs=(frozenset({"last_frame", "reference_audio"}),),
    )
    payload, _ = project_video_capabilities_with_facts(
        resolve(endpoint),
        {"generation_mode": "storyboard", "character_voice_binding": "reference_audio"},
        generation_type="i2v",
        requested_audio=True,
    )
    assert payload["last_frame"]
    assert payload["supports_reference_audio"]
    assert not payload["supports_reference_audio_with_end_frame"]


def test_reference_image_exclusion_only_affects_shots_that_send_images():
    from lib.capabilities.kernel import Endpoint, FixedDuration, resolve

    snapshot = resolve(
        Endpoint(
            "video",
            frozenset({"text_to_video", "reference_images", "reference_audio"}),
            duration=FixedDuration("no_frames"),
            binding_owned=True,
            exclusive_inputs=(frozenset({"reference_images", "reference_audio"}),),
        )
    )
    project = {"generation_mode": "reference_video", "character_voice_binding": "reference_audio"}
    for bucket, tier in [("i2v", "native"), ("r2v", "soft")]:
        payload, _ = project_video_capabilities_with_facts(
            snapshot, project, generation_type=bucket, requested_audio=True
        )
        assert payload["voice_consistency"] == tier
    storyboard, _ = project_video_capabilities_with_facts(
        snapshot, {**project, "generation_mode": "storyboard"}, generation_type="i2v", requested_audio=True
    )
    assert storyboard["voice_consistency"] == "soft"


def test_minimax_h3_exclusions_survive_channel_and_model_projection():
    definition = get_endpoint_spec("minimax-h3").definition
    assert definition is not None
    channel = video_capabilities_from_definition(definition)
    effective = synthesize_video_capabilities(endpoint="minimax-h3", model_id="MiniMax-H3", overrides=None)
    assert channel.reference_audio_mode is ReferenceAudioMode.DIRECT
    for caps in (channel, effective):
        assert frozenset({"first_frame", "reference_audio"}) in caps.exclusive_inputs
        assert frozenset({"last_frame", "reference_audio"}) in caps.exclusive_inputs
        assert video_endpoint(caps).exclusive_inputs == caps.exclusive_inputs
