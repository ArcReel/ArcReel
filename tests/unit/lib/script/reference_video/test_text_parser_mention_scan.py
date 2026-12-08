"""``_iter_mentions`` 改为按 ``str.find`` 跳读后，结果须与逐字符扫描的旧实现逐项一致。"""

import random
from collections.abc import Iterator

from lib.script.reference_video.text_parser import _iter_mentions


def _reference_iter_mentions(text: str) -> Iterator[tuple[int, int, str]]:
    """改写前的逐字符实现，作为对照。"""

    def ascii_word(ch: str) -> bool:
        return ch == "_" or (ch.isascii() and ch.isalnum())

    def legacy(ch: str) -> bool:
        return ch == "_" or (ch.isascii() and ch.isalnum()) or ("一" <= ch <= "鿿")

    def next_positions(targets: set[str]) -> list[int]:
        out = [len(text)] * (len(text) + 1)
        for k in range(len(text) - 1, -1, -1):
            out[k] = k if text[k] in targets else out[k + 1]
        return out

    next_square = next_positions({"]"})
    next_line_break = next_positions({"\r", "\n"})
    i = 0
    while i < len(text):
        if text[i] != "@" or (i > 0 and ascii_word(text[i - 1])) or i + 1 >= len(text):
            i += 1
            continue
        if text[i + 1] == "[":
            start = i + 2
            close = next_square[start]
            if start < close < next_line_break[start]:
                yield i, close + 1, text[start:close]
                i = close + 1
                continue
            i += 1
            continue
        j = i + 1
        while j < len(text) and legacy(text[j]):
            j += 1
        if j > i + 1:
            yield i, j, text[i + 1 : j]
            i = j
            continue
        i += 1


_CASES = [
    "",
    "@",
    "@[",
    "@[]",
    "@[]]",
    "a@b",
    "x @[角色/衍生] 说 @hero, @[场景 A]",
    "@[跨\n行]",
    "@[跨\r行] @[ok]",
    "@@[a]@[b]@c_1@中文名 末尾@",
    "email foo@bar.com and @[x]]",
    "@[a@[b]] @[",
    "@[x\n@[y] @[z\r]",
    "@[" * 50 + "\n" + "]" + "@[" * 50 + "]",
    "@[ @角色 @[ok]",
]


def test_known_cases_match_reference():
    for text in _CASES:
        assert list(_iter_mentions(text)) == list(_reference_iter_mentions(text)), text


def test_random_texts_match_reference():
    rng = random.Random(20261208)
    alphabet = ["@", "[", "]", "\n", "\r", " ", "a", "Z", "_", "1", "中", "：", "{", "}", "/", ".", "é"]
    for _ in range(5000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        assert list(_iter_mentions(text)) == list(_reference_iter_mentions(text)), repr(text)
