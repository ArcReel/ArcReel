"""Canonical sound-owned provenance for video, subtitles, and presentations.

The builders describe artifact currency only. They do not persist a narration
delivery choice, generate subtitle timing, mix audio, submit provider work, or
own a second stale store beside :mod:`lib.artifacts.artifact_manifest`.
"""

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from lib.artifacts.artifact_manifest import ArtifactBasis, ArtifactBasisDescriptor
from lib.artifacts.input_gap import InputGap, add_absent_inputs
from lib.infra.content_digest import PREFIXED_DIGEST_RE, prefixed_sha256_file
from lib.infra.schema_guards import is_finite_number, is_str
from lib.project.asset_types import asset_name_comparison_key, normalize_asset_bucket
from lib.speech.narration_delivery import POST_PRODUCTION, USE_TTS
from lib.speech.speech_composition import SpeechMode, SpeechOwner, SpeechPreparation
from lib.speech.subtitle_sentences import split_sentences

RenditionVariant = Literal["post_production", "use_tts"]
_DEFAULT_SUBTITLE_TIMING_POLICY: Mapping[str, object] = {
    "kind": "mechanical-sentence-reading-units",
    "version": 2,
}
_DEFAULT_PRESENTATION_MIX_POLICY: Mapping[str, object] = {
    "kind": "provider-original-plus-optional-tts",
    "version": 1,
    "provider_video_gain": 1.0,
    "narration_audio_gain": 1.0,
}


@dataclass(frozen=True, slots=True)
class CharacterVoiceEvidence:
    """Effective voice facts for one speaking character in a paid video request."""

    speaker: str
    voice_style: str = ""
    reference_audio: Path | None = None

    def __post_init__(self) -> None:
        if not self.speaker.strip():
            raise ValueError("speaker must be a non-empty string")
        object.__setattr__(self, "speaker", asset_name_comparison_key(self.speaker))
        object.__setattr__(self, "voice_style", _canonical_text(self.voice_style))

    def basis_input(self) -> dict[str, object]:
        return {
            "speaker": self.speaker,
            "voice_style": self.voice_style,
            "reference_audio_digest": (
                prefixed_sha256_file(self.reference_audio) if self.reference_audio is not None else None
            ),
        }


@dataclass(frozen=True, slots=True)
class SelectedMediaEvidence:
    """Identity and observed boundary of one selected formal upstream medium."""

    basis: ArtifactBasisDescriptor
    content_digest: str
    actual_duration_seconds: float

    def __post_init__(self) -> None:
        if not is_str(self.content_digest) or PREFIXED_DIGEST_RE.fullmatch(self.content_digest) is None:
            raise ValueError("content_digest must be a canonical sha256-v1 digest")
        duration = self.actual_duration_seconds
        if not is_finite_number(duration):
            raise ValueError("actual_duration_seconds must be positive and finite")
        if duration <= 0:
            raise ValueError("actual_duration_seconds must be positive and finite")
        object.__setattr__(self, "actual_duration_seconds", float(duration))

    @classmethod
    def from_file(
        cls,
        *,
        basis: ArtifactBasis | ArtifactBasisDescriptor,
        path: Path,
        actual_duration_seconds: float,
    ) -> SelectedMediaEvidence:
        return cls(
            basis=_basis_descriptor(basis),
            content_digest=prefixed_sha256_file(path),
            actual_duration_seconds=actual_duration_seconds,
        )

    def basis_input(self) -> dict[str, object]:
        return {
            "basis": self.basis.to_dict(),
            "content_digest": self.content_digest,
            "actual_duration_seconds": self.actual_duration_seconds,
        }


@dataclass(frozen=True, slots=True)
class SubtitleUtteranceEvidence:
    """Canonical spoken text shared by subtitle artifacts and timing adapters."""

    owner: SpeechOwner
    text: str
    speaker: str | None = None

    def __post_init__(self) -> None:
        normalized_text = _canonical_text(self.text)
        if not normalized_text:
            raise ValueError("subtitle utterance text must be non-empty")
        normalized_speaker = (
            asset_name_comparison_key(self.speaker or "") if self.owner is SpeechOwner.CHARACTER else None
        )
        if self.owner is SpeechOwner.CHARACTER and not normalized_speaker:
            raise ValueError("character subtitle utterance requires a speaker")
        if self.owner is SpeechOwner.NARRATOR and self.speaker is not None:
            raise ValueError("narrator subtitle utterance cannot have a speaker")
        object.__setattr__(self, "text", normalized_text)
        object.__setattr__(self, "speaker", normalized_speaker)

    def basis_input(self) -> dict[str, object]:
        return {
            "owner": self.owner.value,
            "speaker": self.speaker,
            "text": self.text,
        }


def project_character_voice_evidence(
    preparation: SpeechPreparation,
    *,
    characters: object,
    voice_style_speakers: Sequence[str] = (),
    reference_audio_paths: Mapping[str, Path] | None = None,
) -> tuple[CharacterVoiceEvidence, ...]:
    """Adapt current character assets to an execution-frozen dependency shape.

    ``voice_style_speakers`` and ``reference_audio_paths`` name only facts that
    were actually wired into the paid request. Rebuilding later uses those same
    logical speakers, so a provider/config change cannot retroactively widen or
    shrink the artifact basis.
    """

    _require_prepared_speech(preparation)
    if preparation.mode is not SpeechMode.CHARACTER_SPEECH:
        return ()
    style_names = {asset_name_comparison_key(name) for name in voice_style_speakers}
    audio_paths = {asset_name_comparison_key(name): path for name, path in (reference_audio_paths or {}).items()}
    character_bucket = normalize_asset_bucket(characters)
    ordered_speakers = list(
        dict.fromkeys(
            asset_name_comparison_key(utterance.speaker or "")
            for utterance in preparation.utterances
            if utterance.owner is SpeechOwner.CHARACTER
        )
    )
    evidence: list[CharacterVoiceEvidence] = []
    for speaker in ordered_speakers:
        if speaker not in style_names and speaker not in audio_paths:
            continue
        character = character_bucket.get(speaker)
        voice_style = ""
        if speaker in style_names and isinstance(character, Mapping):
            raw_style = character.get("voice_style")
            voice_style = raw_style if isinstance(raw_style, str) else ""
        evidence.append(
            CharacterVoiceEvidence(
                speaker=speaker,
                voice_style=voice_style,
                reference_audio=audio_paths.get(speaker),
            )
        )
    return tuple(evidence)


def build_video_speech_basis(
    preparation: SpeechPreparation,
    *,
    voices: Sequence[CharacterVoiceEvidence] = (),
) -> ArtifactBasis:
    """Describe the speech facts carried by a provider video audio track.

    Narrator text belongs to the independent TTS/post-production paths and is
    intentionally omitted. Character speech includes only effective profiles for
    speakers that occur in this unit, keeping unrelated character edits local.
    """

    mode = _require_prepared_speech(preparation)
    profiles: dict[str, CharacterVoiceEvidence] = {}
    for voice in voices:
        if voice.speaker in profiles:
            raise ValueError(f"duplicate voice evidence for speaker: {voice.speaker!r}")
        profiles[voice.speaker] = voice

    if mode is not SpeechMode.CHARACTER_SPEECH:
        return ArtifactBasis.build(
            "artifact-speech/video",
            kind_version=1,
            inputs={"mode": mode.value},
        )

    utterances: list[dict[str, str]] = []
    speaker_order: list[str] = []
    for utterance in preparation.utterances:
        if utterance.owner is not SpeechOwner.CHARACTER:
            raise ValueError("character speech preparation contains a non-character utterance")
        speaker = asset_name_comparison_key(utterance.speaker or "")
        text = _canonical_text(utterance.text)
        if not speaker or not text:
            raise ValueError("character speech basis requires non-empty speaker and text")
        utterances.append({"speaker": speaker, "text": text})
        if speaker not in speaker_order:
            speaker_order.append(speaker)

    return ArtifactBasis.build(
        "artifact-speech/video",
        kind_version=1,
        inputs={
            "mode": mode.value,
            "utterances": utterances,
            "voices": [
                profiles[speaker].basis_input()
                if speaker in profiles
                else {
                    "speaker": speaker,
                    "voice_style": "",
                    "reference_audio_digest": None,
                }
                for speaker in speaker_order
            ],
        },
    )


def with_staged_reference_audio(request: ArtifactBasis, staged: ArtifactBasis) -> ArtifactBasis:
    """只用实发音频更新原稿。逐图绑定等约束排除的角色沿用原稿冻结的摘要。"""
    inputs = request.to_evidence_dict()["inputs"]
    sent = staged.to_evidence_dict()["inputs"]
    if not isinstance(inputs, Mapping) or not isinstance(sent, Mapping):
        raise TypeError("speech basis inputs must be objects")
    digests = {
        voice["speaker"]: voice["reference_audio_digest"]
        for voice in sent.get("voices", ())
        if voice["reference_audio_digest"] is not None
    }
    for voice in inputs.get("voices", ()):
        if voice["speaker"] in digests:
            voice["reference_audio_digest"] = digests[voice["speaker"]]
    return ArtifactBasis.build(request.kind, kind_version=request.kind_version, inputs=inputs)


def speech_preparation_gaps(preparation: SpeechPreparation) -> tuple[InputGap, ...]:
    """发声准入的问题按缺口记：问题码指向单位，逐项去重。"""

    return tuple(
        dict.fromkeys(InputGap(problem.code.value, name=problem.unit_id or None) for problem in preparation.problems)
    )


def build_blocked_video_speech_basis(preparation: SpeechPreparation) -> ArtifactBasis:
    """发声准入不通过的单位的视频发声依据（ADR 0025）。

    没有唯一发声归属（``mode`` 为空），逐条记发声归属、说话人与文本，准入问题记为缺席。
    混合发声单位因此照常投影依据；改好单位后归属定下来，依据随之变化。
    """

    gaps = speech_preparation_gaps(preparation)
    if not gaps:
        raise ValueError("an admitted speech preparation has no blocked speech basis")
    inputs: dict[str, object] = {"mode": None, "utterances": _ownership_inputs(preparation)}
    add_absent_inputs(inputs, gaps)
    return ArtifactBasis.build("artifact-speech/video", kind_version=1, inputs=inputs)


def build_blocked_subtitle_basis(
    preparation: SpeechPreparation,
    *,
    variant: RenditionVariant,
    video: SelectedMediaEvidence,
    narration_audio: SelectedMediaEvidence | None = None,
    timing_policy: Mapping[str, object] = _DEFAULT_SUBTITLE_TIMING_POLICY,
) -> ArtifactBasis:
    """发声准入不通过的单位的机械字幕依据（ADR 0025）：不切句、不定时间轴。

    与 :func:`build_blocked_video_speech_basis` 同一口径记发声归属，准入问题记为缺席；带旁白版本
    有旁白配音时以它为外边界，否则以视频为外边界。
    """

    gaps = speech_preparation_gaps(preparation)
    if not gaps:
        raise ValueError("an admitted speech preparation has no blocked subtitle basis")
    normalized_variant = _variant(variant)
    boundary = narration_audio if normalized_variant == USE_TTS and narration_audio is not None else video
    inputs: dict[str, object] = {
        "variant": normalized_variant,
        "mode": None,
        "utterances": _ownership_inputs(preparation),
        "boundary_media": boundary.basis_input(),
        "timing_policy": dict(timing_policy),
    }
    add_absent_inputs(inputs, gaps)
    return ArtifactBasis.build("artifact-speech/mechanical-subtitle", kind_version=1, inputs=inputs)


def _ownership_inputs(preparation: SpeechPreparation) -> list[dict[str, object]]:
    return [
        {
            "owner": utterance.owner.value,
            "speaker": asset_name_comparison_key(utterance.speaker) if utterance.speaker else None,
            "text": _canonical_text(utterance.text),
        }
        for utterance in preparation.utterances
    ]


def build_video_duration_basis(request_duration_seconds: int) -> ArtifactBasis:
    """Describe the paid video request tier, not an observed TTS duration."""

    if type(request_duration_seconds) is not int or request_duration_seconds <= 0:
        raise ValueError("request_duration_seconds must be a positive integer")
    return ArtifactBasis.build(
        "artifact-speech/video-duration",
        kind_version=1,
        inputs={"request_duration_seconds": request_duration_seconds},
    )


def build_mechanical_subtitle_basis(
    preparation: SpeechPreparation,
    *,
    variant: RenditionVariant,
    video: SelectedMediaEvidence,
    narration_audio: SelectedMediaEvidence | None = None,
    timing_policy: Mapping[str, object] = _DEFAULT_SUBTITLE_TIMING_POLICY,
    subtitle_sentences_prepared: bool = False,
) -> ArtifactBasis:
    """Describe a mechanical subtitle draft without materializing its timeline."""

    mode = _require_prepared_speech(preparation)
    normalized_variant = _variant(variant)

    narrator_uses_tts = mode is SpeechMode.NARRATOR_VOICEOVER and normalized_variant == USE_TTS
    if narrator_uses_tts and narration_audio is None:
        raise ValueError("use_tts narrator subtitle basis requires narration audio")
    boundary = narration_audio if narrator_uses_tts else video
    assert boundary is not None

    return ArtifactBasis.build(
        "artifact-speech/mechanical-subtitle",
        kind_version=1,
        inputs={
            "variant": normalized_variant,
            "mode": mode.value,
            "utterances": [
                utterance.basis_input()
                for utterance in project_subtitle_utterances(
                    preparation, subtitle_sentences_prepared=subtitle_sentences_prepared
                )
            ],
            "boundary_media": boundary.basis_input(),
            "timing_policy": dict(timing_policy),
        },
    )


PRESENTATION_WITHOUT_TRANSITION_SCHEMA_VERSION = 16
_PRESENTATION_BASIS_KIND = "artifact-speech/presentation"
_PRESENTATION_BASIS_VERSION = 3
_LEGACY_TRANSITION_PRESENTATION_BASIS_VERSION = 2


def build_presentation_basis(
    *,
    variant: RenditionVariant,
    video: SelectedMediaEvidence,
    subtitle: ArtifactBasis | ArtifactBasisDescriptor,
    narration_audio: SelectedMediaEvidence | None = None,
    provider_audio_enabled: bool = True,
    mix_policy: Mapping[str, object] = _DEFAULT_PRESENTATION_MIX_POLICY,
) -> ArtifactBasis:
    """Describe a final-presentation variant without performing media mixing."""

    normalized_variant = _variant(variant)
    subtitle_descriptor = _basis_descriptor(subtitle)
    if normalized_variant == USE_TTS and narration_audio is None:
        raise ValueError("use_tts presentation basis requires narration audio")
    if normalized_variant == POST_PRODUCTION and narration_audio is not None:
        raise ValueError("post_production presentation basis cannot include narration audio")

    return ArtifactBasis.build(
        _PRESENTATION_BASIS_KIND,
        kind_version=_PRESENTATION_BASIS_VERSION,
        inputs={
            "variant": normalized_variant,
            "video": video.basis_input(),
            "subtitle": subtitle_descriptor.to_dict(),
            "narration_audio": narration_audio.basis_input() if narration_audio is not None else None,
            "mix_policy": {
                **dict(mix_policy),
                "provider_audio_enabled": provider_audio_enabled,
            },
        },
    )


def build_legacy_transition_presentation_basis(presentation: ArtifactBasis, transition_to_next: str) -> ArtifactBasis:
    """schema 低于 16 的项目持久化的呈现模型依据：输入比当前依据多一项脚本条目上的转场。

    只在迁移链中出现：v15→v16 之前各步的整份激活按它核对存量呈现模型文件，v15→v16 再把文件与
    清单登记改写到当前依据。
    """

    if presentation.kind != _PRESENTATION_BASIS_KIND or presentation.kind_version != _PRESENTATION_BASIS_VERSION:
        raise ValueError("legacy transition basis derives only from a current presentation basis")
    if not is_str(transition_to_next):
        raise ValueError("transition_to_next must be a string")
    inputs = presentation.to_evidence_dict()["inputs"]
    if not isinstance(inputs, Mapping):  # pragma: no cover - ArtifactBasis invariant
        raise TypeError("presentation basis inputs must be an object")
    return ArtifactBasis.build(
        _PRESENTATION_BASIS_KIND,
        kind_version=_LEGACY_TRANSITION_PRESENTATION_BASIS_VERSION,
        inputs={**inputs, "transition_to_next": transition_to_next},
    )


_EVENT = (
    r"(?:笑|大笑|轻笑|笑声|叹气|叹息|停顿|咳嗽|清嗓|喘气|吸气|抽泣|"
    r"laugh|laughter|sigh|chuckle|gasp|cough|giggle|sob|pause|sniff|yawn|breath|inhale|exhale|clears throat)"
)
_EVENT_TAGS = re.compile(rf"(?:\[ *{_EVENT} *\]|\( *{_EVENT} *\)|（ *{_EVENT} *）|【 *{_EVENT} *】)+", re.IGNORECASE)


def strip_paralinguistic_tags(text: str) -> str:
    """只移除成对括号里的已知副语言事件，保留普通注释、段落和未标注的文本。"""

    def separator(match: re.Match[str]) -> str:
        before, after = text[match.start() - 1 : match.start()], text[match.end() : match.end() + 1]
        return " " if before.isascii() and before.isalnum() and after.isascii() and after.isalnum() else ""

    cleaned, count = _EVENT_TAGS.subn(separator, text)
    if not count:
        return text
    cleaned = re.sub(r"[ \t]+(?=[,.;:!?，。！？、；：]|\n)", "", cleaned)
    return re.sub(r"[ \t]{2,}", " ", cleaned).strip()


def project_subtitle_utterances(
    preparation: SpeechPreparation, *, subtitle_sentences_prepared: bool = False
) -> tuple[SubtitleUtteranceEvidence, ...]:
    """Project canonical sentences, preserving boundaries when replaying frozen cues."""

    _require_prepared_speech(preparation)
    values: list[SubtitleUtteranceEvidence] = []
    for utterance in preparation.utterances:
        text = strip_paralinguistic_tags(_canonical_text(utterance.text))
        if not text:
            continue
        values.extend(
            SubtitleUtteranceEvidence(
                owner=utterance.owner,
                speaker=utterance.speaker,
                text=sentence,
            )
            for sentence in ((text,) if subtitle_sentences_prepared else split_sentences(text))
        )
    return tuple(values)


def _require_prepared_speech(preparation: SpeechPreparation) -> SpeechMode:
    if preparation.problems or preparation.mode is None:
        raise ValueError("cannot build artifact basis from blocked speech preparation")
    return preparation.mode


def _basis_descriptor(value: ArtifactBasis | ArtifactBasisDescriptor) -> ArtifactBasisDescriptor:
    if isinstance(value, ArtifactBasis):
        return ArtifactBasisDescriptor.from_basis(value)
    return value


def _variant(value: object) -> RenditionVariant:
    if value == POST_PRODUCTION:
        return POST_PRODUCTION
    if value == USE_TTS:
        return USE_TTS
    raise ValueError(f"unsupported rendition variant: {value!r}")


def _canonical_text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("speech text must be a string")
    return unicodedata.normalize("NFC", value.replace("\r\n", "\n").replace("\r", "\n")).strip()


__all__ = [
    "PRESENTATION_WITHOUT_TRANSITION_SCHEMA_VERSION",
    "CharacterVoiceEvidence",
    "RenditionVariant",
    "SelectedMediaEvidence",
    "SubtitleUtteranceEvidence",
    "build_blocked_subtitle_basis",
    "build_blocked_video_speech_basis",
    "build_legacy_transition_presentation_basis",
    "build_mechanical_subtitle_basis",
    "build_presentation_basis",
    "build_video_duration_basis",
    "build_video_speech_basis",
    "project_character_voice_evidence",
    "project_subtitle_utterances",
    "speech_preparation_gaps",
    "strip_paralinguistic_tags",
    "with_staged_reference_audio",
]
