"""选用素材只读取绑定在该内容版本上的实测值。模型请求时长和历史标签不能证明区间。"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, PositiveInt, ValidationError

from lib.infra.ffmpeg import FfmpegUnavailableError
from lib.infra.media_probe import MediaProbeError, probe_media_sync

MEDIA_KINDS = ("videos", "reference_videos", "audio")
MEDIA_INFO = "media_info"


class VersionMedia(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)
    content_version_id: str
    content_digest: str
    video_us: PositiveInt | None
    audio_us: PositiveInt | None
    has_audio: bool


def version_media(record: Mapping[str, Any]) -> VersionMedia | None:
    if MEDIA_INFO not in record:
        return None
    try:
        media = VersionMedia.model_validate(record.get(MEDIA_INFO))
    except ValidationError:
        return None
    if media.content_version_id != record.get("content_version_id") or media.content_digest != record.get(
        "content_digest"
    ):
        return None
    return media


def record_media(record: dict[str, Any], path: Path, *, measured_audio: float | None = None) -> None:
    record.pop(MEDIA_INFO, None)
    video = None
    audio = measured_audio
    has_audio = audio is not None
    if audio is None:
        try:
            probe = probe_media_sync(path)
        except MediaProbeError, FfmpegUnavailableError, OSError:
            # 即使文件不可解码也保留已付费的原件。缺少实测值会阻断交付。
            return
        picture = probe.first_stream("video")
        sound = probe.first_stream("audio")
        video = picture.duration_seconds if picture else None
        audio = sound.duration_seconds if sound else None
        has_audio = sound is not None
    record[MEDIA_INFO] = VersionMedia(
        content_version_id=record["content_version_id"],
        content_digest=record["content_digest"],
        video_us=round(video * 1_000_000) if video else None,
        audio_us=round(audio * 1_000_000) if audio else None,
        has_audio=has_audio,
    ).model_dump()
