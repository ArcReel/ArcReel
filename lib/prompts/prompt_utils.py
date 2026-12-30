"""序列化声明、组装视频请求和抽取负向约束。"""

import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

import yaml

from lib.project.asset_types import normalize_asset_bucket, normalize_asset_name
from lib.prompts.prompt_style import IMAGE_EXCLUSIONS as IMAGE_EXCLUSIONS
from lib.prompts.prompt_style import PRODUCT_FIDELITY as PRODUCT_FIDELITY
from lib.prompts.prompt_style import VIDEO_AVOID, audio_reference_instruction
from lib.prompts.prompt_style import media_style_lines as media_style_lines
from lib.script.reference_video.text_parser import (
    SpeechMark,
    split_prompt_lines,
    split_speech_line,
    unescape_speech_xml,
)

logger = logging.getLogger(__name__)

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
_SPEECH_CLAUSE_BOUNDARIES = ' \t\u3000\n，,、。！？!?；;：:“”"'


def require_image_prompt(prompt: object) -> str:
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("image_prompt must be a non-empty string")
    return prompt.strip()


def _render_inline_storyboard_speech(body: str) -> tuple[str, list[str]]:
    speakers: list[str] = []
    rendered_lines: list[str] = []
    for raw_line in split_prompt_lines(body):
        pieces: list[str] = []
        for part in split_speech_line(raw_line):
            if isinstance(part, SpeechMark):
                if part.speaker not in speakers:
                    speakers.append(part.speaker)
                if pieces and pieces[-1] and pieces[-1][-1] not in _SPEECH_CLAUSE_BOUNDARIES:
                    pieces.append(" ")
                pieces.append(f"{part.speaker}说：“{part.text}”")
            else:
                pieces.append(unescape_speech_xml(part))
        rendered_lines.append("".join(pieces))
    return "\n".join(rendered_lines), speakers


def _build_voice_style_lines(
    speakers: list[str], characters: Mapping[str, Any], audio_speakers: Sequence[str]
) -> list[str]:
    audio_no = {name: index for index, name in enumerate(audio_speakers, 1)}
    normalized = normalize_asset_bucket(dict(characters))
    seen: set[str] = set()
    lines: list[str] = []
    for speaker in speakers:
        base_speaker = speaker.split("/", 1)[0].strip()
        speaker_key = normalize_asset_name(base_speaker)
        if not speaker_key or speaker_key in seen:
            continue
        seen.add(speaker_key)
        character = normalized.get(speaker_key)
        if not isinstance(character, dict):
            continue
        if speaker_key in audio_no:
            lines.append(f"{base_speaker}的{audio_reference_instruction(audio_no[speaker_key])}。")
        voice_style = character.get("voice_style")
        if isinstance(voice_style, str) and voice_style.strip():
            lines.append(f"{base_speaker}的声音特征：{voice_style.strip()}。")
    return lines


def render_storyboard_video_prompt(
    prompt: object,
    *,
    content_mode: str,
    voice_characters: Mapping[str, Any] | None,
    audio_speakers: Sequence[str] = (),
) -> str:
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must not be empty")
    raw_body, _ = split_avoid_lines(prompt)
    body, speakers = _render_inline_storyboard_speech(raw_body)

    if content_mode in ("drama", "ad") and voice_characters and speakers:
        voice_lines = [
            line
            for line in _build_voice_style_lines(speakers, voice_characters, audio_speakers)
            if f"\n{line}\n" not in f"\n{body}\n"
        ]
        if voice_lines:
            header = "\n".join(voice_lines)
            body = f"{header}\n\n{body}" if body else header

    return f"{body}\n\n{VIDEO_AVOID}" if body else VIDEO_AVOID


def split_avoid_lines(text: str) -> tuple[str, str]:
    """把提示词正文里的排除项行拆出来，返回 ``(正文, 排除项文本)``。"""
    kept: list[str] = []
    avoided: list[str] = []
    for line in split_prompt_lines(text):
        match = _AVOID_LINE.match(line)
        if match is None:
            kept.append(line)
            continue
        parts = split_speech_line(match.group(1))
        speech_parts = [part.raw for part in parts if isinstance(part, SpeechMark)]
        phrase = "".join(part for part in parts if isinstance(part, str)).strip()
        if phrase:
            avoided.append(phrase)
        if speech_parts:
            kept.append(" ".join(speech_parts))
    body = _BLANK_RUN.sub("\n\n", "\n".join(kept)).strip()
    return body, _AVOID_SEPARATOR.join(avoided)


def append_avoid_text(literal: str, avoid_text: str) -> str:
    if not literal.strip():
        return avoid_text
    if not avoid_text:
        return literal
    return f"{literal}{_AVOID_SEPARATOR}{avoid_text}"


def yaml_section(ordered: dict[str, Any]) -> str:
    return _dump_prompt_yaml(ordered).rstrip()
