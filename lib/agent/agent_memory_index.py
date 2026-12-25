"""记忆索引 ``index.md``（兼容既有 ``MEMORY.md``）的加载口径：行数、字节数、超限判定的单一实现。"""

from dataclasses import dataclass

WIKI_INDEX_FILENAME = "index.md"
LEGACY_INDEX_FILENAME = "MEMORY.md"
WIKI_LOG_FILENAME = "log.md"
INDEX_FILENAME = WIKI_INDEX_FILENAME

INDEX_MAX_LINES = 200
INDEX_MAX_BYTES = 25_000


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
