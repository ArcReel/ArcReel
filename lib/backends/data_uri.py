"""出站请求侧的 base64 data URI 编码。

各供应商的图像/视频接口普遍接受 `data:<mime>;base64,<内容>` 形态的内联素材，走 data URI
可以免掉一层文件服务。编码动作本身各家一致，差异只在「哪些扩展名映射到哪个 MIME」——
表由各供应商模块自己持有并传入，本模块不持有任何供应商口径。

与 `lib/infra/image_utils.py` / `lib/speech/audio_utils.py` 的分工：那两个模块守的是入站上传侧
（尺寸压缩、时长与格式校验），本模块只负责把已落盘的素材编成出站请求体里的字段。
"""

import base64
from collections.abc import Mapping
from pathlib import Path
from typing import BinaryIO

from lib.backends.container_sniff import sniff_container

_DEFAULT_IMAGE_MIME = "image/png"
# 3 字节对齐块（192 KiB）：中间块不产生 '=' 填充，分块拼接避免整文件字节 + base64 字节 + 字符串三份并存。
_B64_CHUNK_BYTES = 3 * 64 * 1024


def image_mime_from_bytes(content: bytes) -> str | None:
    """从常见图片格式的文件头识别 MIME，无法识别时交由扩展名兼容回退。"""
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    mime = sniff_container(content)
    return mime if mime in {"image/png", "image/jpeg", "image/webp", "image/heic", "image/heif"} else None


def _encode_stream_to_data_uri(stream: BinaryIO, mime: str, first_chunk: bytes = b"") -> str:
    out = f"data:{mime};base64,"
    chunk = first_chunk
    while True:
        if chunk:
            while len(chunk) % 3 != 0:
                needed = 3 - (len(chunk) % 3)
                extra = stream.read(needed)
                if not extra:
                    break
                chunk += extra
            out += base64.b64encode(chunk).decode("ascii")
        chunk = stream.read(_B64_CHUNK_BYTES)
        if not chunk:
            break
    return out


def file_to_data_uri(path: Path, mime: str) -> str:
    """本地文件 → base64 data URI；读不到时 OSError 向上冒泡由调用方决定语义。"""
    with path.open("rb") as stream:
        return _encode_stream_to_data_uri(stream, mime)


def image_to_data_uri(image_path: Path, mime_types: Mapping[str, str]) -> str:
    """本地图片 → base64 data URI，优先按实际字节识别 MIME。

    文件名可能在上传、生成或压缩过程中未随实际编码格式同步更新；若按扩展名声明 MIME，
    供应商会将这种 Data URL 作为格式伪造而拒绝。无法从文件头识别时，保留按供应商
    `mime_types` 查扩展名、未登记回落 PNG 的既有兼容行为。
    """
    with image_path.open("rb") as stream:
        first_chunk = stream.read(_B64_CHUNK_BYTES)
        mime = image_mime_from_bytes(first_chunk) or mime_types.get(image_path.suffix.lower(), _DEFAULT_IMAGE_MIME)
        return _encode_stream_to_data_uri(stream, mime, first_chunk)
