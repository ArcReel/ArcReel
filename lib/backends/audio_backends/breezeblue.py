"""BreezeBlue HTTP TTS、音色目录与临时试听。设计和克隆均不保存到供应商账户。"""

import asyncio
import base64
import subprocess
from typing import Any
from urllib.parse import quote

import httpx2

from lib.backends.artifact_download_guard import artifact_http_client
from lib.backends.audio_backends.base import (
    AudioCapability,
    AudioSynthesisRequest,
    AudioSynthesisResult,
    audio_format_for,
)
from lib.backends.audio_profiles import AudioCapabilities, VoiceOption, endpoint_profile
from lib.backends.backend_runtime import SYNC_SUBMIT_TIMEOUT_SECONDS, submit_post
from lib.backends.breezeblue_shared import breezeblue_base_url, breezeblue_headers
from lib.backends.http_status_errors import raise_for_status_redacted
from lib.backends.providers import PROVIDER_BREEZEBLUE
from lib.backends.transport_layer import TransportLayer
from lib.backends.voice_sources import DesignedVoice, PresetVoice, ReferenceVoice
from lib.infra.async_thread import run_noninterruptible_sync
from lib.infra.ffmpeg import ffmpeg_executable
from lib.speech.voice_preview import REFERENCE_MAX_BYTES, REFERENCE_MIME

DEFAULT_MODEL = "breeze-tts-2"
_FORMATS = frozenset({"wav", "mp3"})
_LANGUAGES = {
    "chinese": "zh",
    "english": "en",
    "japanese": "ja",
    "korean": "ko",
    "french": "fr",
    "german": "de",
    "russian": "ru",
    "italian": "it",
    "spanish": "es",
    "portuguese": "pt",
    "vietnamese": "vi",
    "arabic": "ar",
    "thai": "th",
    "indonesian": "id",
    "hindi": "hi",
}


def _voice_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or value in {".", ".."}:
        raise ValueError("BreezeBlue invalid voice ID")
    return quote(value, safe="")


def _option(voice: dict[str, Any]) -> VoiceOption:
    voice_id = voice["voice_id"]
    details = [voice.get(key) for key in ("voice_type", "language_code", "gender", "age", "accent")]
    details.extend(voice.get("tone") or [])
    label = " · ".join([voice.get("name") or voice_id, *filter(None, details)])
    return VoiceOption(id=voice_id, label=label)


def _design_audio(response: httpx2.Response, output_format: str) -> bytes:
    previews = response.json().get("previews")
    if not previews:
        raise RuntimeError("BreezeBlue returned no design preview")
    preview = previews[0]
    audio = base64.b64decode(preview["audio_base_64"], validate=True)
    mime = preview["media_type"].partition(";")[0].lower()
    if mime not in {"wav": {"audio/wav", "audio/x-wav"}, "mp3": {"audio/mpeg", "audio/mp3"}}[output_format]:
        audio = subprocess.run(
            [
                ffmpeg_executable(),
                "-v",
                "error",
                "-protocol_whitelist",
                "pipe",
                "-i",
                "pipe:0",
                "-vn",
                "-f",
                output_format,
                "pipe:1",
            ],
            input=audio,
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
    return audio


def _audio(response: httpx2.Response) -> bytes:
    raise_for_status_redacted(response)
    if response.headers.get("content-type", "").lower().startswith(("application/json", "text/")):
        raise RuntimeError("BreezeBlue returned a non-audio response")
    return response.content


class BreezeBlueAudioBackend:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        provider_name: str = PROVIDER_BREEZEBLUE,
        http_timeout: float = SYNC_SUBMIT_TIMEOUT_SECONDS,
        transport_layer: TransportLayer | None = None,
    ) -> None:
        self._headers = breezeblue_headers(api_key)
        self._base_url = breezeblue_base_url(base_url)
        self._model = model or DEFAULT_MODEL
        self._provider_name = provider_name
        self._http_timeout = http_timeout
        self._transport_layer = transport_layer

    @property
    def name(self) -> str:
        return self._provider_name

    @property
    def model(self) -> str:
        return self._model

    @property
    def capabilities(self) -> set[AudioCapability]:
        return {AudioCapability.TEXT_TO_SPEECH, AudioCapability.SPEECH_SPEED}

    def audio_capabilities(self) -> AudioCapabilities:
        return endpoint_profile("breezeblue-tts", self.model)

    def _client(self, timeout: float) -> httpx2.AsyncClient:
        return artifact_http_client(
            base_url=self._base_url, headers=self._headers, timeout=timeout, transport_layer=self._transport_layer
        )

    async def list_voices(self) -> list[VoiceOption]:
        # 每次显式读取都刷新，按账户隔离；总超时覆盖所有分页。
        options: dict[str, VoiceOption] = {}
        async with asyncio.timeout(10), self._client(10) as client:
            page = 1
            while True:
                response = await client.get("voices", params={"voice_type": "all", "page": page, "page_size": 50})
                raise_for_status_redacted(response)
                body = response.json()
                previous = len(options)
                for item in body["voices"]:
                    option = _option(item)
                    options[option.id] = option
                if not body.get("has_more") or len(options) == previous:
                    return list(options.values())
                page += 1

    async def synthesize(self, request: AudioSynthesisRequest) -> AudioSynthesisResult:
        source = request.voice_source
        self.audio_capabilities().validate_source(source, request.speed, request.direction)
        fmt = audio_format_for(request.output_path, _FORMATS)
        language = request.language_type.strip().lower().split("-")[0]
        code = _LANGUAGES.get(language, language if len(language) == 2 else None)
        payload: dict[str, Any] = {"text": request.text, "model_id": self.model}
        if code:
            payload["language_code"] = code
        async with self._client(self._http_timeout) as client:
            if isinstance(source, ReferenceVoice):
                audio = await self._clone(client, source, code, fmt)
            else:
                if isinstance(source, PresetVoice):
                    path = f"text-to-speech/{_voice_id(source.voice_id)}"
                    if request.direction and request.direction.strip():
                        payload["instructions"] = request.direction
                    if request.speed is not None:
                        payload["voice_settings"] = {"speed": request.speed}
                elif isinstance(source, DesignedVoice):
                    path = "voice-previews/design"
                    payload.update(voice_description=source.description, preview_count=1)
                else:
                    raise ValueError("Unsupported voice source")
                response = await submit_post(
                    lambda: client.post(path, params={"output_format": fmt}, json=payload),
                    provider=self.name,
                    include_provider_reason=False,
                    log_response_body=False,
                )
                audio = (
                    await run_noninterruptible_sync(_design_audio, response, fmt)
                    if isinstance(source, DesignedVoice)
                    else _audio(response)
                )
        if not audio:
            raise RuntimeError("BreezeBlue returned empty audio")
        await run_noninterruptible_sync(request.output_path.write_bytes, audio)
        return AudioSynthesisResult(
            provider=self.name, model=self.model, text=request.text, output_path=request.output_path
        )

    async def _clone(self, client: httpx2.AsyncClient, source: ReferenceVoice, code: str | None, fmt: str) -> bytes:
        path = source.clips[0].path
        content = await run_noninterruptible_sync(path.read_bytes)
        mime = REFERENCE_MIME.get(path.suffix.lower())
        if not mime or not content or len(content) > REFERENCE_MAX_BYTES:
            raise ValueError("Invalid BreezeBlue reference clip")
        response = await submit_post(
            lambda: client.post(
                "voice-previews/clone",
                files={"files": (path.name, content, mime)},
                data={"reference_language_code": code} if code else {},
            ),
            provider=self.name,
            include_provider_reason=False,
            log_response_body=False,
        )
        preview_id = _voice_id(response.json()["generated_voice_id"])
        return _audio(await client.get(f"voice-previews/{preview_id}/stream", params={"output_format": fmt}))
