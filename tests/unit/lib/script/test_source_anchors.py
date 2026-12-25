"""Unit tests for source_anchors: locate_excerpt and link_source equivalence & edge cases."""

import copy
import inspect
import re
import unicodedata

import pytest

from lib.episode.source_text import normalize_source_text
from lib.script.source_anchors import link_source, locate_excerpt


def _reference_locate_excerpt(text: str, excerpt: str, cursor: int = 0) -> tuple[int, int] | None:
    """Direct O(L) reference oracle matching the original specification."""
    excerpt = normalize_source_text(excerpt).strip()
    if not excerpt:
        return None
    at = text.find(excerpt, cursor)
    if at >= 0:
        return at, at + len(excerpt)
    fragments = re.split(r"…+|\.{3,}", excerpt)
    parts = [
        "".join(ch for ch in part if not ch.isspace() and not unicodedata.category(ch).startswith("P"))
        for part in fragments
    ]
    if not all(parts):
        return None
    indices = [
        i
        for i in range(cursor, len(text))
        if not text[i].isspace() and not unicodedata.category(text[i]).startswith("P")
    ]
    compact = "".join(text[i] for i in indices)
    start = compact.find(parts[0])
    if start < 0 or start != compact.rfind(parts[0]):
        return None
    end = start + len(parts[0])
    for part in parts[1:]:
        pos = compact.find(part, end)
        if pos < 0 or pos != compact.rfind(part, end):
            return None
        end = pos + len(part)
    stop = indices[end - 1] + 1
    while stop < len(text) and text[stop] in "。！？；…”’）」』】.!?;\"')]}":
        stop += 1
    return indices[start], stop


def test_locate_excerpt_preserves_public_signature():
    params = list(inspect.signature(locate_excerpt).parameters.values())
    assert [(p.name, p.default) for p in params] == [
        ("text", inspect.Parameter.empty),
        ("excerpt", inspect.Parameter.empty),
        ("cursor", 0),
    ]


@pytest.mark.parametrize(
    ("text", "excerpt", "cursor"),
    [
        ("门开。风吹。雨停。", "风吹。", 0),
        ("清晨，天亮了！远处，大门打开了。", "清晨天亮了", 0),
        ("清晨，天亮了！远处，大门打开了。", "清晨天亮了……大门打开了", 0),
        ("Alpha, beta! Gamma... delta?", "Alpha beta...Gamma delta", 0),
        ("🌧\n雨落青阶。\n👨‍👩‍👧‍👦 笑着说：「真美！」", "🌧雨落青阶……👨‍👩‍👧‍👦笑着说真美", 0),
        ("重复段落。重复段落。", "重复段落", 0),
        ("重复段落。唯一句。重复段落。", "重复段落", 5),
        ("", "任意摘录", 0),
        ("正文内容。", "", 0),
        ("正文内容。", "。！？……", 0),
        ("短文。", "短文", 999),
        ("……！？", "甲", 0),
    ],
)
def test_locate_excerpt_matches_reference_oracle(text: str, excerpt: str, cursor: int):
    assert locate_excerpt(text, excerpt, cursor) == _reference_locate_excerpt(text, excerpt, cursor)


def test_link_source_bit_exact_across_mixed_adapted_unmatched_unicode_and_large_source():
    """Verify link_source matches per-shot oracle across exact, adapted, ellipsis, unmatched, emoji, and large text."""
    filler = "雨夜古道灯火微明，石阶湿滑寒风掠过长廊。" * 15
    paragraphs = [
        "第000幕，🌧林渊踏入庭院。" + filler + "沈清秋道：「启封！」",
        "第001幕，👨‍👩‍👧‍👦众人抬头。" + filler + "「走吧！」重复，句。重复，句。",
        "第002幕，Alpha, beta; gamma!" + filler + "End of scene (final).",
        "第003幕，唯一精确回退句。",
    ]
    paragraphs.extend(f"第{i:03d}幕，青石长阶微雨。" + filler + f"编号{i:03d}落幕。" for i in range(4, 40))
    text = "\n".join(paragraphs)

    rows = [
        {"scene_id": "S0", "source_text": "无对应改编概括"},
        {"scene_id": "S1", "source_text": "第000幕🌧林渊踏入庭院……启封"},
        {"scene_id": "S2", "source_text": "第001幕👨‍👩‍👧‍👦众人抬头...走吧"},
        {"scene_id": "S3", "source_text": "重复句"},  # non-unique adapted, non-unique exact -> unmatched
        {"scene_id": "S4", "source_text": "第002幕Alphabeta...End of scene final"},
        {"scene_id": "S5", "source_text": "第003幕，唯一精确回退句。"},
        {"scene_id": "S6", "source_text": "第000幕，🌧林渊踏入庭院。"},  # behind cursor, unique full-text fallback!
        {"scene_id": "S7", "source_text": ""},
        *(
            {
                "scene_id": f"S{i + 4}",
                "source_text": f"第{i:03d}幕青石长阶微雨……编号{i:03d}落幕"
                if i % 2 == 0
                else f"第{i:03d}幕青石长阶微雨",
            }
            for i in range(4, 40)
        ),
    ]
    actual = {"episode": 1, "scenes": copy.deepcopy(rows)}
    link_source(actual, text)

    # Compute expected spans independently using the reference oracle
    expected = copy.deepcopy(rows)
    cursor = 0
    for row in expected:
        excerpt = row["source_text"].strip()
        if excerpt:
            match = _reference_locate_excerpt(text, excerpt, cursor)
            if not match and text.find(excerpt) >= 0 and text.find(excerpt) == text.rfind(excerpt):
                start = text.index(excerpt)
                match = (start, start + len(excerpt))
            if match:
                row["source_anchor"] = {"start": match[0], "end": match[1]}
                cursor = max(cursor, match[1])

    assert actual["scenes"] == expected
    # Confirm unmatched rows stayed unanchored while matched rows anchored accurately
    assert "source_anchor" not in actual["scenes"][0]
    assert "source_anchor" not in actual["scenes"][3]
    assert actual["scenes"][1]["source_anchor"]["start"] == 0
    assert (
        text[actual["scenes"][6]["source_anchor"]["start"] : actual["scenes"][6]["source_anchor"]["end"]]
        == "第000幕，🌧林渊踏入庭院。"
    )
