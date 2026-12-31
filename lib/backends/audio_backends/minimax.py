"""MiniMaxAudioBackend — MiniMax 同步语音合成后端（``POST {host}/v1/t2a_v2``）。

非流式请求以 ``output_format=hex`` 取回音频：响应 ``data.audio`` 是按 ``audio_setting.format``
编码后的音频字节的 hex 串，解码即可落盘，无需二段下载。业务错误以 HTTP 200 +
``base_resp.status_code`` 非零承载。schema 依据 docs/api-docs/endpoints/minimax-tts.md
所列官方文档。内置 ``minimax`` 供应商与自定义供应商的 ``minimax-tts`` 端点共用本通道。
"""

import logging

from lib.backends.artifact_download_guard import artifact_http_client
from lib.backends.audio_backends.base import (
    AudioCapability,
    AudioSynthesisRequest,
    AudioSynthesisResult,
    VoiceOption,
    audio_format_for,
)
from lib.backends.audio_profiles import AudioCapabilities, endpoint_profile
from lib.backends.backend_runtime import SYNC_SUBMIT_TIMEOUT_SECONDS, submit_post
from lib.backends.http_status_errors import raise_for_status_redacted
from lib.backends.minimax_shared import minimax_headers, minimax_text_base_url, resolve_minimax_api_key
from lib.backends.providers import PROVIDER_MINIMAX
from lib.backends.transport_layer import TransportLayer
from lib.infra.async_thread import run_noninterruptible_sync

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "speech-2.8-hd"

_SUPPORTED_FORMATS = frozenset({"mp3", "wav", "flac", "pcm"})


def _decode_audio(payload: object) -> bytes:
    """取出 ``data.audio`` 并按 hex 解码；``base_resp`` 非零或音频缺失时抛 RuntimeError。"""
    body = payload if isinstance(payload, dict) else {}
    base = body.get("base_resp")
    base = base if isinstance(base, dict) else {}
    code = base.get("status_code")
    if code not in (None, 0):
        raise RuntimeError(f"MiniMax 语音合成失败 status_code={code}: {base.get('status_msg', '')}".strip())
    data = body.get("data")
    data = data if isinstance(data, dict) else {}
    audio_hex = data.get("audio")
    if not isinstance(audio_hex, str) or not audio_hex:
        raise RuntimeError("MiniMax 语音合成响应缺少 data.audio")
    try:
        return bytes.fromhex(audio_hex)
    except ValueError as exc:
        raise RuntimeError("MiniMax 语音合成响应的 data.audio 不是合法 hex") from exc


class MiniMaxAudioBackend:
    """MiniMax 同步语音合成后端（``t2a_v2``）。"""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        provider_name: str = PROVIDER_MINIMAX,
        http_timeout: float = SYNC_SUBMIT_TIMEOUT_SECONDS,
        transport_layer: TransportLayer | None = None,
    ) -> None:
        self._api_key = resolve_minimax_api_key(api_key)
        self._base_url = minimax_text_base_url(base_url)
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
        return endpoint_profile("minimax-tts", self._model)

    async def list_voices(self) -> list[VoiceOption]:
        async with artifact_http_client(timeout=10.0, transport_layer=self._transport_layer) as client:
            resp = await client.post(
                f"{self._base_url}/get_voice",
                json={"voice_type": "all"},
                headers=minimax_headers(self._api_key),
            )
        raise_for_status_redacted(resp)
        payload = resp.json()
        body = payload if isinstance(payload, dict) else {}
        base = body.get("base_resp")
        if isinstance(base, dict) and base.get("status_code") not in (None, 0):
            raise RuntimeError(f"MiniMax get_voice failed status_code={base.get('status_code')}")
        options: dict[str, VoiceOption] = {}
        for group in ("voice_cloning", "voice_generation", "system_voice"):
            items = body.get(group)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                voice_id = item.get("voice_id")
                if not isinstance(voice_id, str) or not voice_id.strip():
                    continue
                name = item.get("voice_name") or item.get("name") or voice_id
                desc = item.get("description")
                desc_text = (
                    " / ".join(s.strip() for s in desc if isinstance(s, str) and s.strip())
                    if isinstance(desc, list)
                    else (desc.strip() if isinstance(desc, str) and desc.strip() else "")
                )
                label = " · ".join(p for p in (str(name).strip() or voice_id, desc_text) if p)
                options.setdefault(voice_id, VoiceOption(id=voice_id, label=label))
        return list(options.values()) or list(self.audio_capabilities().voices)

    async def synthesize(self, request: AudioSynthesisRequest) -> AudioSynthesisResult:
        self.audio_capabilities().validate_source(request.voice_source, request.speed, request.direction)
        audio = await self._request_speech(request)
        await run_noninterruptible_sync(request.output_path.write_bytes, audio)
        logger.info("MiniMax 语音合成完成: %s", request.output_path)
        return AudioSynthesisResult(
            provider=self._provider_name,
            model=self._model,
            text=request.text,
            output_path=request.output_path,
        )

    async def _request_speech(self, request: AudioSynthesisRequest) -> bytes:
        voice_setting: dict = {"voice_id": request.voice}
        if request.speed is not None:
            voice_setting["speed"] = request.speed
        payload = {
            "model": self._model,
            "text": request.text,
            "stream": False,
            "output_format": "hex",
            "voice_setting": voice_setting,
            "audio_setting": {"format": audio_format_for(request.output_path, _SUPPORTED_FORMATS)},
        }
        logger.info(
            "调用 %s 语音合成 API model=%s voice=%s format=%s chars=%d",
            self.name,
            self._model,
            request.voice,
            payload["audio_setting"]["format"],
            len(request.text),
        )
        async with artifact_http_client(timeout=self._http_timeout, transport_layer=self._transport_layer) as client:
            resp = await submit_post(
                lambda: client.post(
                    f"{self._base_url}/t2a_v2",
                    json=payload,
                    headers=minimax_headers(self._api_key),
                ),
                provider=self._provider_name,
                include_provider_reason=False,
            )
        return await run_noninterruptible_sync(lambda: _decode_audio(resp.json()))
