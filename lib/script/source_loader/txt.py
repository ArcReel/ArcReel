"""TXT/MD 文本解码：4 层策略。

1. BOM 优先（UTF-8-SIG / UTF-16 LE/BE）
2. 严格 UTF-8
3. charset-normalizer 概率检测（chaos < 0.5）
4. gb18030 + errors='replace' 兜底（>5% 乱码判定失败）
"""

import logging
from pathlib import Path

import charset_normalizer
from charset_normalizer.constant import TOO_SMALL_SEQUENCE

from .base import ExtractedText
from .errors import SourceDecodeError

logger = logging.getLogger(__name__)

_REPLACE_THRESHOLD = 0.05


def decode_txt(raw: bytes) -> tuple[str, str]:
    for bom, encoding, label in (
        (b"\xef\xbb\xbf", "utf-8", "utf-8-sig"),
        (b"\xff\xfe", "utf-16-le", "utf-16-le"),
        (b"\xfe\xff", "utf-16-be", "utf-16-be"),
    ):
        if raw.startswith(bom):
            try:
                return raw[len(bom) :].decode(encoding), label
            except UnicodeDecodeError as exc:
                raise SourceDecodeError(filename="<bytes>", tried_encodings=[label]) from exc

    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass

    matches = charset_normalizer.from_bytes(raw)
    best = matches.best()
    # 短文缺少语言特征时，CP949 与 GB18030 可能完全同分。仅当后者消除了
    # 汉字中混入的韩文音节时才改选，纯韩文、Big5 和有检测优势的结果保持原判。
    if (
        len(raw) < TOO_SMALL_SEQUENCE
        and best is not None
        and best.encoding == "cp949"
        and best.coherence == best.chaos == 0
    ):
        for candidate in matches:
            if (
                candidate.encoding == "gb18030"
                and candidate.coherence == candidate.chaos == 0
                and "CJK Unified Ideographs" in candidate.alphabets
                and set(best.alphabets) == {*candidate.alphabets, "Hangul Syllables"}
            ):
                best = candidate
                break
    detected_enc: str | None = None
    if best is not None and best.chaos < 0.5 and best.encoding:
        detected_enc = best.encoding
        try:
            return raw.decode(best.encoding), best.encoding
        except UnicodeDecodeError, LookupError:
            pass

    decoded = raw.decode("gb18030", errors="replace")
    replace_ratio = decoded.count("\ufffd") / len(decoded) if decoded else 0.0
    if replace_ratio > _REPLACE_THRESHOLD:
        raise SourceDecodeError(
            filename="<bytes>",
            tried_encodings=["utf-8", detected_enc, "gb18030"],
        )
    if "\ufffd" in decoded:
        logger.warning(
            "gb18030 fallback with %d replacements (ratio=%.4f)",
            decoded.count("\ufffd"),
            replace_ratio,
        )
        return decoded, "gb18030-lossy"
    return decoded, "gb18030"


class TxtExtractor:
    def extract(self, path: Path) -> ExtractedText:
        raw = path.read_bytes()
        try:
            text, enc = decode_txt(raw)
        except SourceDecodeError as exc:
            raise SourceDecodeError(filename=path.name, tried_encodings=exc.tried_encodings) from exc
        return ExtractedText(text=text, used_encoding=enc, chapter_count=0)
