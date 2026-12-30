"""语音合成请求的音色来源。"""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import ClassVar, Literal


class VoiceSourceKind(StrEnum):
    PRESET = "preset"
    DESIGN = "design"
    REFERENCE = "reference"
    PROMPT_ONLY = "prompt_only"


@dataclass(frozen=True)
class PresetVoice:
    voice_id: str
    kind: ClassVar[Literal[VoiceSourceKind.PRESET]] = VoiceSourceKind.PRESET

    def __post_init__(self) -> None:
        if not self.voice_id.strip():
            raise ValueError("voice_id must be non-empty")
        object.__setattr__(self, "voice_id", self.voice_id.strip())


@dataclass(frozen=True)
class DesignedVoice:
    description: str
    kind: ClassVar[Literal[VoiceSourceKind.DESIGN]] = VoiceSourceKind.DESIGN

    def __post_init__(self) -> None:
        if not self.description.strip():
            raise ValueError("description must be non-empty")
        object.__setattr__(self, "description", self.description.strip())


@dataclass(frozen=True)
class AudioReferenceClip:
    path: Path
    transcript: str | None = None


@dataclass(frozen=True)
class ReferenceVoice:
    clips: tuple[AudioReferenceClip, ...]
    kind: ClassVar[Literal[VoiceSourceKind.REFERENCE]] = VoiceSourceKind.REFERENCE

    def __post_init__(self) -> None:
        if type(self.clips) is not tuple or not self.clips:
            raise ValueError("clips must be a non-empty tuple")


@dataclass(frozen=True)
class PromptDrivenAudio:
    kind: ClassVar[Literal[VoiceSourceKind.PROMPT_ONLY]] = VoiceSourceKind.PROMPT_ONLY


type VoiceSource = PresetVoice | DesignedVoice | ReferenceVoice | PromptDrivenAudio
