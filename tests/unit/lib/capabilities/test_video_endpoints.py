import pytest

from lib.custom_provider.capabilities import synthesize_video_capabilities
from lib.custom_provider.endpoints import get_endpoint_spec


def test_kling_multi_image_protocol_cannot_be_overridden_to_have_sound():
    caps = synthesize_video_capabilities(
        endpoint="kling-video-audio", model_id="kling-v3-omni", overrides={"reference_route_audio_track": "always_on"}
    )
    assert caps.audio_track_for_route("r2v") == "always_off"


def test_kling_keeps_tail_override_for_pro_and_applies_request_protocol():
    from lib.capabilities.kernel import RequestConditions
    from lib.custom_provider.capabilities import custom_video_snapshot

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
    from lib.capabilities.kernel import RequestConditions, resolve

    endpoint = GeminiInteractionsVideoBackend.describe_video_endpoint("gemini-omni-1.2-flash")
    for inputs in (frozenset({"first_frame", "reference_images"}), frozenset({"last_frame", "reference_images"})):
        with pytest.raises(ValueError, match="incompatible input combination"):
            resolve(endpoint, request=RequestConditions("r2v", inputs=inputs))


def test_vidu_prompt_limit_is_hard_ceiling():
    from lib.custom_provider.capabilities import custom_video_snapshot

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
