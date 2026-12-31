"""方舟 Agent Plan 语音合成的装配与声明；线路协议见 tests/integration/lib/backends/audio_backends/test_ark_agent_plan_tts_protocol.py。"""

import base64
import json
import traceback
from pathlib import Path

import httpx2
import pytest

from arcreel_catalog_core import endpoint_version_floor
from lib.backends.audio_backends import AudioCapability, AudioSynthesisRequest
from lib.backends.audio_backends.ark_agent_plan import ArkAgentPlanAudioBackend
from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.backend_assembly.specs import builtin_model_spec
from lib.backends.builtin_endpoints import PROVIDER_ONLY_ENDPOINTS
from lib.backends.endpoint_prefill import infer_builtin_endpoint
from lib.backends.voice_sources import PresetVoice
from lib.billing.call_failure import classify_call_failure
from lib.config.registry import PROVIDER_REGISTRY
from lib.i18n import SUPPORTED_LOCALES
from lib.i18n import _ as translate
from lib.infra.api_errors import BadGatewayError
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json


def _backend(credentials: dict[str, str]):
    from lib.video_runtime.builtin import build_builtin_backend

    spec = builtin_model_spec("ark-agent-plan", "audio", "seed-tts-2.0")
    return build_builtin_backend(
        spec,
        LoadedConfig(credentials=credentials, provider_meta=PROVIDER_REGISTRY["ark-agent-plan"], rate_limiter=None),
        "seed-tts-2.0",
    )


def test_reuses_the_plan_api_key_and_ignores_the_plan_base_url():
    backend = _backend({"api_key": " plan-key ", "base_url": "https://ark.example/api/plan/v3"})
    assert isinstance(backend, ArkAgentPlanAudioBackend)
    assert (backend.name, backend.model) == ("ark-agent-plan", "seed-tts-2.0")


async def test_assembled_backend_posts_to_the_plan_tts_url_with_the_plan_key(tmp_path: Path):
    body = (
        json.dumps({"code": 0, "message": "", "data": base64.b64encode(b"\x00\x00").decode()})
        + "\n"
        + json.dumps({"code": 20000000, "message": "ok", "data": None, "usage": {"text_words": 2}})
    )
    with capture_http() as router:
        route = router.post("https://openspeech.bytedance.com/api/v3/plan/tts/unidirectional").mock(
            return_value=httpx2.Response(200, text=body, headers={"Content-Type": "application/json"})
        )
        result = await _backend({"api_key": "plan-key"}).synthesize(
            AudioSynthesisRequest(
                text="你好", output_path=tmp_path / "o.wav", voice_source=PresetVoice("zh_female_vv_uranus_bigtts")
            )
        )
    submitted = only_request(route)
    assert (submitted.headers["X-Api-Key"], submitted.headers["X-Api-Resource-Id"]) == ("plan-key", "seed-tts-2.0")
    assert request_json(submitted)["req_params"]["speaker"] == "zh_female_vv_uranus_bigtts"
    assert result.billed_characters == 2


def test_missing_api_key_fails_at_construction():
    with pytest.raises(ValueError, match="Agent Plan API Key"):
        _backend({})


@pytest.mark.parametrize("key", ["plan-key\nsecret", "plan-key\rsecret", "plan-key\x00secret", "plan-key秘密"])
def test_invalid_header_key_fails_without_echoing_credentials(key):
    with pytest.raises(ValueError, match="有效") as caught:
        _backend({"api_key": key})
    assert "plan-key" not in str(caught.value)
    assert "plan-key" not in "".join(traceback.format_exception(caught.value))


async def test_read_timeout_retries_three_times_and_retains_classification_without_upstream_text(tmp_path: Path):
    backend = _backend({"api_key": "plan-key"})
    with capture_http() as router, bounded_poll_clock():
        route = router.post("https://openspeech.bytedance.com/api/v3/plan/tts/unidirectional").mock(
            side_effect=httpx2.ReadTimeout("upstream-private-message plan-key")
        )
        with pytest.raises(BadGatewayError) as caught:
            await backend.synthesize(
                AudioSynthesisRequest(text="你好", output_path=tmp_path / "o.wav", voice_source=PresetVoice("v"))
            )
    assert route.call_count == 3
    assert classify_call_failure(caught.value).error_code == "timeout"
    diagnostics = "".join(traceback.format_exception(caught.value))
    assert "upstream-private-message" not in diagnostics
    assert "plan-key" not in diagnostics
    assert not (tmp_path / "o.wav").exists()


async def test_declares_speed_and_a_voice_list_with_translated_labels():
    backend = _backend({"api_key": "plan-key"})
    assert backend.capabilities == {AudioCapability.TEXT_TO_SPEECH, AudioCapability.SPEECH_SPEED}
    voices = await backend.list_voices()
    assert voices[0].id == "zh_female_vv_uranus_bigtts"
    assert all(voice.id.endswith("_uranus_bigtts") for voice in voices)
    for locale in SUPPORTED_LOCALES:
        labels = [translate(voice.label, locale=locale) for voice in voices]
        assert all(label != voice.label for label, voice in zip(labels, voices, strict=True)), locale


def test_endpoint_is_builtin_only_and_user_added_models_default_to_it():
    assert PROVIDER_ONLY_ENDPOINTS["ark-agent-plan-tts"] == "audio"
    assert infer_builtin_endpoint("ark-agent-plan", "audio", "any-future-name") == "ark-agent-plan-tts"


def test_models_on_the_endpoint_require_the_first_version_that_ships_it():
    assert endpoint_version_floor("ark-agent-plan", "audio", "ark-agent-plan-tts") == "0.36.1"
