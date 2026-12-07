"""记忆索引 ``index.md``（兼容既有 ``MEMORY.md``）的加载口径：行数、字节数、超限判定与截断的单一实现。"""

from __future__ import annotations

from dataclasses import dataclass

WIKI_INDEX_FILENAME = "index.md"
LEGACY_INDEX_FILENAME = "MEMORY.md"
WIKI_LOG_FILENAME = "log.md"
INDEX_FILENAME = WIKI_INDEX_FILENAME
INDEX_FILENAMES = (WIKI_INDEX_FILENAME, LEGACY_INDEX_FILENAME)

INDEX_MAX_LINES = 200
INDEX_MAX_BYTES = 25_000

_TRUNCATION_NOTICE = (
    "> 提示：`{filename}` 共 {line_count} 行 / {byte_size} 字节，"
    "超出 {max_lines} 行 / {max_bytes} 字节的加载上限，以上只是被加载的部分。"
    "每条索引保持一行、约 200 字符以内，细节写进记忆文件。"
)


@dataclass(frozen=True)
class MemoryIndexStats:
    """一份索引正文的规模与超限判定。"""

    line_count: int
    byte_size: int

    @property
    def over_limit(self) -> bool:
        return self.line_count > INDEX_MAX_LINES or self.byte_size > INDEX_MAX_BYTES


def memory_index_stats(text: str) -> MemoryIndexStats:
    """索引正文的行数与 UTF-8 字节数；空白内容按零处理。"""
    trimmed = text.strip()
    if not trimmed:
        return MemoryIndexStats(line_count=0, byte_size=0)
    return MemoryIndexStats(line_count=trimmed.count("\n") + 1, byte_size=len(trimmed.encode("utf-8")))


def truncate_memory_index(text: str, *, filename: str = WIKI_INDEX_FILENAME) -> str:
    """把索引正文截到加载上限内，超限时追加一行提示。"""
    trimmed = text.strip()
    if not trimmed:
        return ""
    stats = memory_index_stats(trimmed)
    if not stats.over_limit:
        return trimmed

    kept = "\n".join(trimmed.split("\n")[:INDEX_MAX_LINES])
    encoded = kept.encode("utf-8")
    if len(encoded) > INDEX_MAX_BYTES:
        head = encoded[:INDEX_MAX_BYTES]
        newline_at = head.rfind(b"\n")
        head = head[:newline_at] if newline_at > 0 else head
        kept = head.decode("utf-8", errors="ignore")
    notice = _TRUNCATION_NOTICE.format(
        filename=filename,
        line_count=stats.line_count,
        byte_size=stats.byte_size,
        max_lines=INDEX_MAX_LINES,
        max_bytes=INDEX_MAX_BYTES,
    )
    return f"{kept}\n{notice}"
