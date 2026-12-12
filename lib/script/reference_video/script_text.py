"""脚本编辑与归档修复所需的原文摘录和说话人识别。"""

import re
import unicodedata

from lib.script.reference_video.text_parser import line_speech_marks


def _normalize_for_anchor(text: str) -> str:
    """Unicode NFC 归一后把连续空白折叠为单个空格，只消除编码与空白差异，不删除空白本身。

    模型复制原文时换行与
    缩进的还原不可靠，但删字改字必须被抓住。NFC 与 ``lib.episode.episode_ledger.normalize_source_text``
    定义的源文坐标系一致——带组合附加符的语种（如 vi）源文可能以 NFD 落盘、模型回写 NFC，
    纯编码形式差异不该被判成改写。
    """
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def is_verbatim_source_anchor(source_text: str, novel_text: str) -> bool:
    """``source_text`` 在空白归一后是否为源文的逐字子串（空锚不算命中）。"""
    anchor = _normalize_for_anchor(source_text)
    return bool(anchor) and anchor in _normalize_for_anchor(novel_text)


def dialogue_speakers(text: str) -> list[str]:
    """按出现顺序取出台词记号的说话人（去重）——登记校验据此判说话人是否为登记角色。

    说话人取自 ``split_speech_line``，已在解析器入口归一到资产名比对坐标系
    （``lib.script.reference_video.text_parser`` 的 ``_normalize_source``），与资产表归一后的 key
    同形，本函数直接使用该结果，不再额外归一。

    说话人位写 ``@[角色/衍生]`` 时给出的是本体名：声音属于身份，衍生共享本体的参考音频与
    音色（见 ADR 0006）。写下的那套外观见 ``speech_speaker_references``。
    """
    seen: set[str] = set()
    speakers: list[str] = []
    for line in text.splitlines():
        for mark in line_speech_marks(line):
            if mark.speaker and mark.speaker not in seen:
                seen.add(mark.speaker)
                speakers.append(mark.speaker)
    return speakers
