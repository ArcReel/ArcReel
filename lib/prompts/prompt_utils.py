"""序列化声明、组装视频请求和抽取负向约束。"""

import logging
import re
from collections.abc import Mapping
from typing import Any

import yaml

from lib.project.asset_types import normalize_asset_bucket, normalize_asset_name
from lib.prompts.prompt_style import normalize_style_value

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


IMAGE_EXCLUSIONS = "水印、多余文字、Logo"
VIDEO_AVOID = "Avoid: BGM、文字字幕、水印、Logo"
PRODUCT_FIDELITY = "logo、文字、配色、材质、比例与结构不得改变或臆造"


def media_style_lines(style: object, description: object) -> list[str]:
    return [
        f"{label}: {text}"
        for label, value in (("Style", style), ("Visual style", description))
        if (text := normalize_style_value(value))
    ]


_AVOID_LINE = re.compile(r"^Avoid:[ \t]*(.*)$")

_AVOID_SEPARATOR = "，"

_BLANK_RUN = re.compile(r"\n{3,}")


def require_image_prompt(prompt: object) -> str:
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("image_prompt must be a non-empty string")
    return prompt.strip()


def render_storyboard_video_prompt(
    prompt: object,
    item: Mapping[str, Any] | None = None,
    *,
    content_mode: str,
    voice_characters: dict[str, Any] | None,
) -> str:
    """预览、准入和执行都从视觉正文与有序台词组装请求。画外音只交给字幕与配音。"""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must not be empty")
    body, _ = split_avoid_lines(prompt)
    dialogue = utterances_to_dialogue(item.get("utterances") if item else None)
    if dialogue:
        sections = []
        if content_mode == "drama" and voice_characters:
            profiles = _build_voice_profiles(dialogue, voice_characters)
            if profiles:
                sections.append(yaml_section({"Voice_Profiles": profiles}))
        sections.append(yaml_section({"Dialogue": [{"Speaker": d["speaker"], "Line": d["line"]} for d in dialogue]}))
        # 已渲染请求重试时只补缺失的声明，保留作者的正文和台词顺序。
        if pending := [section for section in sections if f"\n{section}\n" not in f"\n{body}\n"]:
            body += "\n\n" + "\n".join(pending)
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


def _build_voice_profiles(dialogue: list[Any], characters: dict[str, Any]) -> list[dict[str, str]]:
    """从 dialogue speakers 与角色资产派生 Voice_Profiles 声明段。

    仅收录角色资产存在且 ``voice_style`` 非空者，一个 speaker 一条（按 dialogue 中首次
    出现的顺序去重）；speaker 未命中角色资产或资产 ``voice_style`` 为空，静默跳过
    （不建面向用户的提示通道，调用方按需记 logger）。

    speaker 与角色表 key 可能是 NFC/NFD 中的任一形态（存量剧本/桶无需迁移），按
    ``lib.project.asset_types`` 的比对坐标系归一后索引与去重，``Speaker`` 展示值保留 dialogue 原文。

    ``characters`` 来自明文 project.json，用户手编或外部脚本可能写成非 dict，逐层做类型
    收窄而非直接下标（同 ``lib.config.resolver._safe_dict`` 的取向）。
    """
    characters = normalize_asset_bucket(characters)
    seen: set[str] = set()
    profiles: list[dict[str, str]] = []
    for entry in dialogue:
        speaker = entry.get("speaker") if isinstance(entry, dict) else None
        if not isinstance(speaker, str) or not speaker:
            continue
        speaker_key = normalize_asset_name(speaker)
        if speaker_key in seen:
            continue
        seen.add(speaker_key)
        character = characters.get(speaker_key)
        if not isinstance(character, dict):
            logger.debug("Voice_Profiles 跳过：speaker %r 未命中角色资产", speaker)
            continue
        voice_style = character.get("voice_style")
        if isinstance(voice_style, str) and voice_style.strip():
            profiles.append({"Speaker": speaker, "Voice_Style": voice_style.strip()})
        else:
            logger.debug("Voice_Profiles 跳过：角色 %r 的 voice_style 为空", speaker)
    return profiles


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
