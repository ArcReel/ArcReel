"""镜头在规范化本集原文中的半开区间，偏移按 Unicode 码点计。"""

from lib.script.script_editor import resolve_items


def link_source(script: dict, text: str, before: dict | None = None) -> None:
    """选区和写稿游标优先。旧稿按镜头顺序定位，找不到时只接受全文唯一匹配。"""
    items, key, kind = resolve_items(script)
    field = "novel_text" if kind == "segments" else "source_text"
    previous = {row.get(key): row for row in (before or {}).get(kind, []) if isinstance(row, dict)}
    cursor = 0
    for row in items:
        if not isinstance(row, dict):
            continue
        old = previous.get(row.get(key), {})
        excerpt = row.get(field)
        excerpt = excerpt.strip() if isinstance(excerpt, str) else ""
        span = row.get("source_anchor")
        # 原文编辑后摘录可能已不同。普通改稿和恢复旧版都沿用当前镜号的原文位置。
        if old.get("source_anchor"):
            span = row["source_anchor"] = old["source_anchor"]
        elif span and (span["end"] > len(text) or text[span["start"] : span["end"]].strip() != excerpt):
            # 提交选段前可能有其他窗口改了原文。不能悄悄改指同文的第一处。
            span = row["source_anchor"] = {"start": 0, "end": 0}
        if not span and excerpt:
            start = text.find(excerpt, cursor)
            if start < 0 and text.find(excerpt) == text.rfind(excerpt):
                start = text.find(excerpt)
            if start >= 0:
                span = row["source_anchor"] = {"start": start, "end": start + len(excerpt)}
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
