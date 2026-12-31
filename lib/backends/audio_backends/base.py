"""语音合成（TTS）服务层核心接口定义。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from lib.backends.audio_profiles import AudioCapabilities
from lib.backends.audio_profiles import VoiceOption as VoiceOption
from lib.backends.voice_sources import AudioReferenceClip as AudioReferenceClip
from lib.backends.voice_sources import DesignedVoice as DesignedVoice
from lib.backends.voice_sources import PresetVoice as PresetVoice
from lib.backends.voice_sources import PromptDrivenAudio as PromptDrivenAudio
from lib.backends.voice_sources import ReferenceVoice as ReferenceVoice
from lib.backends.voice_sources import VoiceSource as VoiceSource
from lib.backends.voice_sources import VoiceSourceKind as VoiceSourceKind
from lib.infra.async_thread import run_noninterruptible_sync


def audio_format_for(output_path: Path, supported: frozenset[str]) -> str:
    """按文件扩展名选择供应商支持的格式，未知扩展名使用 WAV。"""
    suffix = output_path.suffix.lstrip(".").lower()
    return suffix if suffix in supported else "wav"


class AudioCapability(StrEnum):
    """音频后端支持的能力枚举。"""

    TEXT_TO_SPEECH = "text_to_speech"
    SPEECH_SPEED = "speech_speed"


@dataclass(frozen=True)
class AudioSynthesisRequest:
    """通用语音合成请求。音色来源和演绎指导按后端能力校验。"""

    text: str
    output_path: Path
    voice_source: VoiceSource
    language_type: str = "Chinese"
    speed: float | None = None
    direction: str | None = None

    @property
    def voice(self) -> str | None:
        return self.voice_source.voice_id if isinstance(self.voice_source, PresetVoice) else None


@dataclass
class AudioSynthesisResult:
    """通用语音合成结果。

    用量按用量契约上报（ADR 0016）：``text`` 是发给供应商的原始文本，按字符计价时字符数由计算器按价目表
    的「汉字计 2」属性统计；按 token 计价的模型另报 ``input_tokens``（输入 token）与 ``audio_output_tokens``
    （输出音频 token），供应商没有回报时为 ``None``。供应商回报了计费字符数时另报 ``billed_characters``，
    字符数计量项改用它，不再按文本统计。
    """

    provider: str
    model: str
    text: str
    output_path: Path
    input_tokens: int | None = None
    audio_output_tokens: int | None = None
    billed_characters: int | None = None


class AudioBackend(Protocol):
    """语音合成后端协议。"""

    @property
    def name(self) -> str: ...

    @property
    def model(self) -> str: ...

    @property
    def capabilities(self) -> set[AudioCapability]: ...

    def audio_capabilities(self) -> AudioCapabilities: ...

    async def list_voices(self) -> list[VoiceOption]: ...

    async def synthesize(self, request: AudioSynthesisRequest) -> AudioSynthesisResult: ...


async def synthesize_audio_bytes(
    backend: AudioBackend,
    request: AudioSynthesisRequest,
    request_speech: Callable[[AudioSynthesisRequest], Awaitable[bytes]],
) -> AudioSynthesisResult:
    """单次请求直接返回音频字节的通道共用校验与不可中断写盘。"""
    backend.audio_capabilities().validate_source(request.voice_source, request.speed, request.direction)
    audio = await request_speech(request)
    await run_noninterruptible_sync(request.output_path.write_bytes, audio)
    return AudioSynthesisResult(
        provider=backend.name,
        model=backend.model,
        text=request.text,
        output_path=request.output_path,
    )
