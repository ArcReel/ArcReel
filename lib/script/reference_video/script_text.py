"""归档修复所需的说话人识别。"""

from lib.script.reference_video.text_parser import line_speech_marks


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
