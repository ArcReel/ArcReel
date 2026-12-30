"""Typed synthesis sources and capability boundaries."""

from pathlib import Path

import pytest

from lib.backends.audio_backends import (
    AudioCapabilities,
    AudioReferenceClip,
    AudioSynthesisRequest,
    DesignedVoice,
    PresetVoice,
    PromptDrivenAudio,
    ReferenceVoice,
    VoiceOption,
    VoiceSourceKind,
)
from lib.infra.api_errors import UnprocessableError
from lib.speech.narration_config import require_project_tts_generation, tts_group_fields


def test_voice_source_invariants():
    with pytest.raises(ValueError, match="non-empty"):
        PresetVoice("  ")
    with pytest.raises(ValueError, match="non-empty"):
        DesignedVoice("\t")
    with pytest.raises(ValueError, match="non-empty"):
        ReferenceVoice(())
    assert PresetVoice(" Ada ").voice_id == "Ada"
    assert DesignedVoice(" Warm ").description == "Warm"
    assert AudioSynthesisRequest("Read", Path("test.wav"), PromptDrivenAudio()).voice is None


def test_reference_limits_and_transcript_are_checked_before_synthesis():
    profile = AudioCapabilities(
        supported_voice_sources=frozenset({VoiceSourceKind.REFERENCE, VoiceSourceKind.DESIGN}),
        max_reference_audio_count=1,
        reference_transcript_required=True,
        supports_narration_tts=False,
    )
    clip = AudioReferenceClip(Path("sample.wav"), "Hello")
    profile.validate_source(ReferenceVoice((clip,)))
    profile.validate_source(DesignedVoice("A clear voice"))
    for invalid in (
        ReferenceVoice((clip, clip)),
        ReferenceVoice((AudioReferenceClip(clip.path, " "),)),
        PresetVoice("Ada"),
    ):
        with pytest.raises(UnprocessableError, match="voice_invalid"):
            profile.validate_source(invalid)
    with pytest.raises(UnprocessableError, match="model_invalid"):
        profile.validate(None, None)


def test_optional_preset_and_direction_roundtrip_in_frozen_task():
    profile = AudioCapabilities(
        supported_voice_sources=frozenset({VoiceSourceKind.PROMPT_ONLY}), supports_direction=True
    )
    project = {"narration_delivery": "use_tts", "audio_backend": "custom-1/reader", "narration_direction": " softly "}
    settings = require_project_tts_generation(project)
    assert (
        profile.validate(settings.voice, settings.speed, settings.direction)
        == settings.voice_source
        == PromptDrivenAudio()
    )
    assert settings.direction == "softly"
    assert require_project_tts_generation({"narration_delivery": "use_tts", **tts_group_fields(settings)}) == settings
    with pytest.raises(UnprocessableError, match="voice_invalid"):
        profile.validate("Ada", None)
    with pytest.raises(UnprocessableError, match="voice_required"):
        AudioCapabilities().validate(None, None)
    with pytest.raises(UnprocessableError, match="direction_unsupported"):
        AudioCapabilities().validate("Ada", None, "softly")
    closed = AudioCapabilities(voices=(VoiceOption("Ada", "Ada"),), closed_voices=True)
    with pytest.raises(UnprocessableError, match="voice_invalid"):
        closed.validate("B", None)
    assert AudioCapabilities(supports_dynamic_voices=True).validate("B", None) == PresetVoice("B")
