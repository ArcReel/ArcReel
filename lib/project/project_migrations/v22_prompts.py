"""The v22 renderer's author-owned YAML sections, without request-time decoration."""

import re
from typing import Any

import yaml

from lib.prompts.prompt_utils import yaml_section


def _image_body(prompt: dict) -> str:
    composition = prompt.get("composition") or {}
    return yaml_section(
        {
            "Scene": prompt["scene"].strip(),
            "Composition": {
                "shot_type": composition.get("shot_type") or "Medium Shot",
                "lighting": composition.get("lighting") or "",
                "ambiance": composition.get("ambiance") or "",
            },
        }
    )


def _video_body(prompt: dict) -> str:
    return yaml_section(
        {
            "Action": prompt["action"].strip(),
            "Camera_Motion": prompt.get("camera_motion") or "Static",
            "Ambiance_Audio": prompt.get("ambiance_audio") or "",
        }
    )


# v22 的「转文本」曾直接复制预览。只取出与旧渲染器逐字往返的声明段，不解析自由正文。
_DECLARATION = re.compile(r"^(Dialogue|Voice_Profiles):\n(?:- Speaker: [^\n]*(?:\n|$)|  [^\n]*(?:\n|$)|\n)+", re.M)


def _unpack_preview(text: str) -> tuple[str, list[dict]]:
    lines = []

    def remove(match: re.Match[str]) -> str:
        section = match[0]
        try:
            data = yaml.safe_load(section)
        except yaml.YAMLError, ValueError, RecursionError:
            return section
        key = match[1]
        field = "Line" if key == "Dialogue" else "Voice_Style"
        rows = data.get(key) if isinstance(data, dict) else None
        if (
            not isinstance(rows, list)
            or not rows
            or any(
                not isinstance(row, dict)
                or row.keys() != {"Speaker", field}
                or not all(isinstance(value, str) for value in row.values())
                for row in rows
            )
            or yaml_section(data) != section.rstrip()
        ):
            return section
        if key == "Dialogue":
            lines.extend({"speaker": d["Speaker"], "line": d["Line"]} for d in rows)
        return ""

    body = _DECLARATION.sub(remove, text)
    if body == text:
        return text, []
    return body.rstrip().removesuffix("\nAvoid: BGM、文字字幕、水印、Logo").rstrip(), lines


def convert_item(item: dict[str, Any], kind: str) -> bool:
    """Return whether the original must be kept for manual recovery."""
    image = item.get("image_prompt")
    video = item.get("video_prompt")
    keep = False
    if isinstance(image, dict):
        try:
            item["image_prompt"] = _image_body(image)
        except KeyError, AttributeError:
            item["image_prompt"] = yaml_section(image) or None
            keep = True
    dialogue = []
    if isinstance(video, dict):
        dialogue = video.get("dialogue") or []
        try:
            item["video_prompt"] = _video_body(video)
        except KeyError, AttributeError:
            visual = {k: v for k, v in video.items() if k not in ("dialogue", "voice_profiles")}
            item["video_prompt"] = yaml_section(visual) if visual else None
            keep = True
    elif isinstance(video, str):
        item["video_prompt"], dialogue = _unpack_preview(video)
    if video is not None and not item["video_prompt"]:
        item["video_prompt"] = None
        item["pending_authoring"] = True
        keep = True

    # 同一份列表里的重复可以是刻意复读。只比较不同来源，绝不按台词全局去重。
    narrator = item.get("novel_text" if kind == "segments" else "voiceover_text") if kind != "scenes" else None
    narrator = narrator.strip() if isinstance(narrator, str) else ""
    extra = []
    if not isinstance(dialogue, list):
        keep = True
        dialogue = []
    for entry in dialogue:
        if not isinstance(entry, dict) or not isinstance(entry.get("line"), str):
            keep = True
            continue
        line = entry["line"].strip()
        speaker = entry.get("speaker") or ""
        if not isinstance(speaker, str) or not line:
            keep = True
            continue
        speaker = speaker.strip()
        if line == narrator or any(
            f"{left}{line}{right}" in narrator for left, right in (("“", "”"), ("「", "」"), ('"', '"'))
        ):
            continue
        if not speaker and kind != "scenes":
            keep = True
            continue
        extra.append(
            {"kind": "dialogue" if speaker else "voiceover", "speaker": speaker or None, "text": entry["line"]}
        )
    if kind == "scenes":
        voiceover = item.pop("voiceover", [])
        if not isinstance(voiceover, list):
            keep = True
            voiceover = []
        for text in voiceover:
            if isinstance(text, str) and text.strip():
                extra.append({"kind": "voiceover", "speaker": None, "text": text})
            else:
                keep = True
    if extra:
        if "utterances" in item:
            # v22 已经编辑过的列表（包括主动清空）优先。冲突的旧副本只留在报告备份里。
            original = item["utterances"]
            keep |= not isinstance(original, list) or any(line not in original for line in extra)
        else:
            item["utterances"] = extra
    return keep
