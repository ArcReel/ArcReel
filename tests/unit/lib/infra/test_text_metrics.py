"""lib.infra.text_metrics 的覆盖测试。"""

import unicodedata

import pytest

from lib.infra.text_metrics import count_reading_units, find_reading_unit_offset, reading_unit_noun


@pytest.mark.parametrize(
    ("text", "lang", "expected"),
    [
        ("今天天气真好我们一起去公园", "zh", 13),
        ("他说：「你好。」", "zh", 8),
        ("他说：abc 123", "zh", 3),
        ("hello, world!", "zh", 0),
        ("", "zh", 0),
        ("   \n\t  ", "zh", 0),
        (chr(0x20000), "zh", 1),
        (chr(0x2A6DF), "zh", 1),
        (chr(0x30000), "zh", 1),
        (chr(0x323AF), "zh", 1),
        (f"今天{chr(0x20000)}天气{chr(0x30000)}好", "zh", 7),
        ("The quick brown fox jumps over the lazy dog", "en", 9),
        ("call 911 now", "en", 3),
        ("don't worry, it's fine", "en", 6),
        ("", "en", 0),
        ("Hôm nay trời đẹp quá, chúng ta đi công viên nhé", "vi", 11),
        ("Привет, мир! Это тест.", "ru", 4),
        ("3 кота и 2 собаки", "ru", 5),
        ("Привет мир", "RU", 2),
        ("你好世界", None, 4),
        ("你好世界", "", 4),
        ("你好世界", "ja", 4),
        ("hello world", "EN", 2),
        ("hello world", "En", 2),
    ],
)
def test_count_reading_units(text: str, lang: str | None, expected: int) -> None:
    assert count_reading_units(text, lang) == expected


def test_vi_nfd_documents_caller_normalize_contract() -> None:
    nfc = "Hôm nay trời"
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfc != nfd
    assert count_reading_units(nfc, "vi") == 3
    assert count_reading_units(nfd, "vi") > 3
    assert count_reading_units(unicodedata.normalize("NFC", nfd), "vi") == 3


@pytest.mark.parametrize(
    ("text", "target", "lang", "expected"),
    [
        ("今天天气真好", 3, "zh", 3),
        ("他说：abc 123，好", 3, "zh", 3),
        ("hello world foo", 2, "en", 11),
        ("longwordone longwordtwo a b c d e", 2, "en", 23),
        ("longwordone longwordtwo a b c d e", 4, "en", 27),
        ("hello", 99, "en", 5),
        ("你好", 99, "zh", 2),
        ("hello", 0, "en", 0),
        ("hello", -1, "en", 0),
        ("", 5, "zh", 0),
        ("Hôm nay trời", 2, "vi", 7),
        ("hello world", 1, "ja", 11),
    ],
)
def test_find_reading_unit_offset(text: str, target: int, lang: str, expected: int) -> None:
    assert find_reading_unit_offset(text, target, lang) == expected


@pytest.mark.parametrize(
    ("lang", "expected"),
    [
        ("en", "词"),
        ("vi", "词"),
        ("ru", "词"),
        ("EN", "词"),
        (" Vi ", "词"),
        (" RU ", "词"),
        ("zh", "字"),
        (None, "字"),
        ("", "字"),
        ("ja", "字"),
    ],
)
def test_reading_unit_noun(lang: str | None, expected: str) -> None:
    assert reading_unit_noun(lang) == expected
