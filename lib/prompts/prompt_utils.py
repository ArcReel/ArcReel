"""序列化声明、组装视频请求和抽取负向约束。"""

import logging
import re
from collections.abc import Mapping
from typing import Any

import yaml

from lib.project.asset_types import normalize_asset_bucket, normalize_asset_name
from lib.prompts.prompt_style import IMAGE_EXCLUSIONS as IMAGE_EXCLUSIONS
from lib.prompts.prompt_style import PRODUCT_FIDELITY as PRODUCT_FIDELITY
from lib.prompts.prompt_style import VIDEO_AVOID
from lib.prompts.prompt_style import media_style_lines as media_style_lines
from lib.script.reference_video.text_parser import SpeechMark, split_speech_line, unescape_speech_xml

logger = logging.getLogger(__name__)

# 提示词 YAML 的行宽上限。PyYAML 默认 80 列，超宽的纯量会在 ASCII 空格处折成多行——
# 英文 / 越南语提示词几乎每个值都超 80 列，折行会把原文塞进换行再喂给供应商。取一个任何
# 提示词都达不到的值，值内容与作者所写逐字一致。
_PROMPT_YAML_WIDTH = 1_000_000


def _dump_prompt_yaml(ordered: Mapping[str, Any]) -> str:
    """提示词各段共用的 YAML 序列化：键序保持插入序、Unicode 原样、块式布局、不折行。"""
    return yaml.dump(
        dict(ordered),
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
        width=_PROMPT_YAML_WIDTH,
    )


_AVOID_LINE = re.compile(r"^Avoid:[ \t]*(.*)$")

_AVOID_SEPARATOR = "，"

_BLANK_RUN = re.compile(r"\n{3,}")


def require_image_prompt(prompt: object) -> str:
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("image_prompt must be a non-empty string")
    return prompt.strip()


def _render_inline_storyboard_speech(body: str) -> tuple[str, list[str], bool]:
    speakers: list[str] = []
    has_inline_say = False
    rendered_lines: list[str] = []
    for raw_line in body.split("\n"):
        pieces: list[str] = []
        for part in split_speech_line(raw_line):
            if isinstance(part, SpeechMark) and part.syntax == "say" and part.speaker:
                has_inline_say = True
                if part.speaker not in speakers:
                    speakers.append(part.speaker)
                pieces.append(f"{part.speaker_reference}说：“{part.text}”")
            elif isinstance(part, SpeechMark):
                pieces.append(part.raw)
            else:
                pieces.append(unescape_speech_xml(part))
        rendered_lines.append("".join(pieces))
    return "\n".join(rendered_lines), speakers, has_inline_say


def _build_voice_style_lines(speakers: list[str], characters: dict[str, Any]) -> list[str]:
    normalized = normalize_asset_bucket(characters)
    seen: set[str] = set()
    lines: list[str] = []
    for speaker in speakers:
        speaker_key = normalize_asset_name(speaker)
        if not speaker_key or speaker_key in seen:
            continue
        seen.add(speaker_key)
        character = normalized.get(speaker_key)
        if not isinstance(character, dict):
            continue
        voice_style = character.get("voice_style")
        if isinstance(voice_style, str) and voice_style.strip():
            lines.append(f"{speaker}的声音特征：{voice_style.strip()}。")
    return lines


def render_storyboard_video_prompt(
    prompt: object,
    item: Mapping[str, Any] | None = None,
    *,
    content_mode: str,
    voice_characters: dict[str, Any] | None,
) -> str:
    """预览、准入和执行都从视觉正文与角色现场台词组装请求。后期旁白只交给字幕与配音。"""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must not be empty")
    raw_body, _ = split_avoid_lines(prompt)
    body, inline_speakers, has_inline_say = _render_inline_storyboard_speech(raw_body)
    legacy_dialogue = [] if has_inline_say else utterances_to_dialogue(item.get("utterances") if item else None)

    speakers = list(inline_speakers)
    for entry in legacy_dialogue:
        if entry["speaker"] not in speakers:
            speakers.append(entry["speaker"])

    if content_mode == "drama" and voice_characters and speakers:
        voice_lines = [
            line for line in _build_voice_style_lines(speakers, voice_characters) if f"\n{line}\n" not in f"\n{body}\n"
        ]
        if voice_lines:
            header = "\n".join(voice_lines)
            body = f"{header}\n\n{body}" if body else header

    if legacy_dialogue:
        spoken_lines: list[str] = []
        for entry in legacy_dialogue:
            rendered_line = f"{entry['speaker']}说：“{entry['line']}”"
            if f"\n{rendered_line}\n" not in f"\n{body}\n" and rendered_line not in body:
                spoken_lines.append(rendered_line)
        if spoken_lines:
            spoken_block = "\n".join(spoken_lines)
            body = f"{body}\n\n{spoken_block}" if body else spoken_block

    return f"{body}\n\n{VIDEO_AVOID}" if body else VIDEO_AVOID


def split_avoid_lines(text: str) -> tuple[str, str]:
    """把提示词正文里的排除项行拆出来，返回 ``(正文, 排除项文本)``。

    正文里的 ``Avoid:`` 行是各通道共享的排除项声明，按产出媒体注入。多数供应商没有负向
    参数，这些行只能留在正文里当措辞；ComfyUI 端点有负向提示词的节点绑定，故要把它们从正文
    拆出来单独填。两侧共用这一份识别：正文该删哪些行的判据只有一条，通道之间不会一边删一边留。

    正文按行去掉全部排除项行后，连续空行塌缩成一个、首尾空白去掉——被删的行常自带前后空行，
    不塌缩会在正文中间留下一段空白。排除项文本按出现顺序以「，」拼接，逐行去掉前缀后的措辞
    原样保留，空措辞的行不进拼接（它只是个孤零零的 ``Avoid:``）。
    """
    kept: list[str] = []
    avoided: list[str] = []
    for line in text.split("\n"):
        match = _AVOID_LINE.match(line)
        if match is None:
            kept.append(line)
            continue
        phrase = match.group(1).strip()
        if phrase:
            avoided.append(phrase)
    body = _BLANK_RUN.sub("\n\n", "\n".join(kept)).strip()
    return body, _AVOID_SEPARATOR.join(avoided)


def append_avoid_text(literal: str, avoid_text: str) -> str:
    """把拆出的排除项文本追加到负向节点的字面值之后。

    追加而不覆盖：workflow 作者写在负向节点里的措辞是这份 workflow 的一部分（触发词、质量
    词），抹掉它等于改写作者的底稿。字面值为空时直接写入，不留一个前导分隔符。
    """
    if not literal.strip():
        return avoid_text
    if not avoid_text:
        return literal
    return f"{literal}{_AVOID_SEPARATOR}{avoid_text}"


def yaml_section(ordered: dict[str, Any]) -> str:
    return _dump_prompt_yaml(ordered).rstrip()


def utterances_to_dialogue(utterances: object) -> list[dict[str, str]]:
    """分镜口型音轨出口：从有序 ``utterances`` 取 dialogue-kind 条目，转成 video YAML 的
    ``{speaker, line}`` 列表（保留时序）。

    voiceover-kind 不进视频提示词（无 speaker，留给字幕 / TTS）。对脏数据稳健：非 list 整体、
    非 dict/object 元素、非 dialogue 条目一律跳过；dialogue 须 speaker 与 line 同时非空才进口型音轨，
    缺 speaker 的脏 dialogue（契约要求 dialogue 必带非空 speaker）不重新喂给 lip-sync / video prompt。

    兼容两种条目形态：原始 JSON ``dict`` 与已实例化的 Pydantic ``Utterance`` 模型对象（取同名属性）。
    speaker / text 用 ``isinstance(_, str)`` 显式取值，非字符串（如数字）按空处理、不 ``str()`` 强转，
    避免脏类型被静默字符串化进 YAML。
    """
    dialogue: list[dict[str, str]] = []
    if not isinstance(utterances, list):
        return dialogue
    for entry in utterances:
        if isinstance(entry, dict):
            kind = entry.get("kind")
            speaker_val = entry.get("speaker")
            text_val = entry.get("text")
        elif hasattr(entry, "kind"):
            kind = getattr(entry, "kind", None)
            speaker_val = getattr(entry, "speaker", None)
            text_val = getattr(entry, "text", None)
        else:
            continue

        if kind != "dialogue":
            continue

        speaker = speaker_val.strip() if isinstance(speaker_val, str) else ""
        line = text_val.strip() if isinstance(text_val, str) else ""
        if speaker and line:
            dialogue.append({"speaker": speaker, "line": line})
    return dialogue
