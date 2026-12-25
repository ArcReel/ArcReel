"""镜头在规范化本集原文中的半开区间，偏移按 Unicode 码点计。"""

import bisect
import re
import unicodedata

from lib.episode.source_text import normalize_source_text
from lib.script.script_editor import resolve_items

_ELLIPSIS_RE = re.compile(r"…+|\.{3,}")
_TRAILING_CLOSERS = frozenset("。！？；…”’）」』】.!?;\"')]}")


def _content_char(char: str) -> bool:
    return not char.isspace() and not unicodedata.category(char).startswith("P")


class _CompactSource:
    """按需构建整篇原文的去标点/空白视图，供 ``link_source`` 多镜头复用。"""

    __slots__ = ("_compact", "_indices", "_text")

    def __init__(self, text: str) -> None:
        self._text = text
        self._compact: str | None = None
        self._indices: list[int] | None = None

    def slice_from(self, cursor: int) -> tuple[str, list[int], int]:
        if self._compact is None or self._indices is None:
            category = unicodedata.category
            indices = [i for i, ch in enumerate(self._text) if not ch.isspace() and category(ch)[0] != "P"]
            self._indices = indices
            self._compact = "".join(self._text[i] for i in indices)
        return self._compact, self._indices, bisect.bisect_left(self._indices, cursor)


def _locate_excerpt(
    text: str,
    excerpt: str,
    cursor: int = 0,
    compact_source: _CompactSource | None = None,
) -> tuple[int, int] | None:
    excerpt = normalize_source_text(excerpt).strip()
    if not excerpt:
        return None
    at = text.find(excerpt, cursor)
    if at >= 0:
        return at, at + len(excerpt)
    fragments = _ELLIPSIS_RE.split(excerpt)
    parts = ["".join(filter(_content_char, part)) for part in fragments]
    if not all(parts):
        return None
    if compact_source is not None:
        compact, indices, c_cursor = compact_source.slice_from(cursor)
    else:
        category = unicodedata.category
        indices = [i for i in range(cursor, len(text)) if not text[i].isspace() and category(text[i])[0] != "P"]
        compact = "".join(text[i] for i in indices)
        c_cursor = 0
    start = compact.find(parts[0], c_cursor)
    if start < 0 or start != compact.rfind(parts[0], c_cursor):
        return None
    end = start + len(parts[0])
    for part in parts[1:]:
        pos = compact.find(part, end)
        if pos < 0 or pos != compact.rfind(part, end):
            return None
        end = pos + len(part)
    stop = indices[end - 1] + 1
    while stop < len(text) and text[stop] in _TRAILING_CLOSERS:
        stop += 1
    return indices[start], stop


def locate_excerpt(text: str, excerpt: str, cursor: int = 0) -> tuple[int, int] | None:
    """优先精确匹配。改编稿可省略标点和空白，或用省略号连接首尾摘录。"""
    return _locate_excerpt(text, excerpt, cursor)


def link_source(
    script: dict,
    text: str,
    before: dict | None = None,
    *,
    stale_ids: set[str] | None = None,
) -> None:
    """选区和写稿游标优先。旧稿按镜头顺序定位，找不到时只接受全文唯一匹配。"""
    items, key, kind = resolve_items(script)
    field = "novel_text" if kind == "segments" else "source_text"
    previous = {row.get(key): row for row in (before or {}).get(kind, []) if isinstance(row, dict)}
    cursor = 0
    compact_source = _CompactSource(text)
    for row in items:
        if not isinstance(row, dict):
            continue
        old = previous.get(row.get(key), {})
        excerpt = row.get(field)
        excerpt = excerpt.strip() if isinstance(excerpt, str) else ""
        span = row.get("source_anchor")
        # 原文编辑只移动当前稿的选区。跨原文版本恢复时，同一摘录沿用已移动的选区
        # （含改写和已删除标记），恢复已删镜头或不同摘录则重新定位。
        if stale_ids and row.get(key) in stale_ids:
            if old.get(field) == row.get(field) and old.get("source_anchor"):
                span = row["source_anchor"] = old["source_anchor"]
            elif span and span["end"]:
                row.pop("source_anchor")
                span = None
        elif old.get("source_anchor") and "source_anchor" not in row:
            span = row["source_anchor"] = old["source_anchor"]
        elif (
            span
            and span != old.get("source_anchor")
            and (
                span["end"] > len(text) or (kind == "segments" and text[span["start"] : span["end"]].strip() != excerpt)
            )
        ):
            # 提交选段前可能有其他窗口改了原文。不能悄悄改指同文的第一处。
            span = row["source_anchor"] = {"start": 0, "end": 0}
        if not span and excerpt:
            match = _locate_excerpt(text, excerpt, cursor, compact_source)
            if not match:
                at = text.find(excerpt)
                if at >= 0 and at == text.rfind(excerpt):
                    match = (at, at + len(excerpt))
            if match:
                span = row["source_anchor"] = {"start": match[0], "end": match[1]}
        if span:
            cursor = max(cursor, span["end"])


def remap_source(script: dict, old: str, new: str) -> None:
    """把一次编辑压缩为一个替换区。两端边界插入不扩展选区，内部编辑保留覆盖。"""
    if not old:
        link_source(script, new)
        return
    link_source(script, old, script)
    left = 0
    while left < min(len(old), len(new)) and old[left] == new[left]:
        left += 1
    right = len(old)
    delta = len(new) - len(old)
    while right > left and right + delta > left and old[right - 1] == new[right + delta - 1]:
        right -= 1
    items, _, _ = resolve_items(script)
    for row in items:
        if not isinstance(row, dict) or not (span := row.get("source_anchor")):
            continue
        start, end = span["start"], span["end"]
        if end <= left:
            continue
        if start >= right:
            start += delta
            end += delta
        elif start >= left and end <= right:
            # 同次保存同时改了选段前后时，在变更区内保留前后都唯一的完整选段。
            passage = old[start:end]
            at = new.find(passage, left, right + delta)
            if (
                at >= 0
                and at == new.rfind(passage, left, right + delta)
                and old.find(passage, left, right) == old.rfind(passage, left, right)
            ):
                start, end = at, at + len(passage)
            else:
                # 不丢弃字段，否则遗留稿的唯一摘录兜底会误连到另一处同文。
                start = end = 0
        else:
            start = start if start < left else right + delta
            end = end + delta if end > right else left
        row["source_anchor"] = {"start": start, "end": end}
