import re
from dataclasses import dataclass
from typing import Any, Literal

import yaml

from lib.project.asset_types import asset_name_comparison_key
from lib.prompts.prompt_utils import yaml_section
from lib.script.reference_video.text_parser import format_say_tag, normalize_prompt_source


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
_V22_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@(?:\[([^\]\n]+)\]|([A-Za-z0-9_\u4e00-\u9fff]+))")
_V22_NARRATOR_PREFIX_RE = re.compile(r"(?:^|[\s。！？；，、,.!?;])((?:旁白|画外音)\s*[：:]\s*)$")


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


@dataclass(frozen=True, slots=True)
class _V22UnitFragment:
    kind: Literal["prose", "dialogue", "voiceover"]
    text: str
    speaker: str = ""


def _parse_v22_unit_line(line: str) -> list[_V22UnitFragment]:
    mentions = [(m.start(), m.end(), (m.group(1) or m.group(2) or "").strip()) for m in _V22_MENTION_RE.finditer(line)]
    out: list[_V22UnitFragment] = []
    cursor = 0
    scan = 0
    n = len(line)
    while scan < n:
        open_idx = line.find("{", scan)
        if open_idx < 0:
            break
        enclosing = next((m for m in mentions if m[0] < open_idx < m[1]), None)
        if enclosing is not None:
            scan = enclosing[1]
            continue
        close_idx = line.find("}", open_idx + 1)
        while close_idx >= 0 and any(m[0] < close_idx < m[1] for m in mentions):
            close_idx = line.find("}", close_idx + 1)
        if close_idx < 0:
            break
        inner = line[open_idx + 1 : close_idx]
        if "{" in inner or not inner.strip():
            scan = open_idx + 1 if "{" in inner else close_idx + 1
            continue

        head = open_idx
        while head > cursor and line[head - 1].isspace():
            head -= 1
        has_colon = False
        if head > cursor and line[head - 1] in "：:":
            head -= 1
            has_colon = True
            while head > cursor and line[head - 1].isspace():
                head -= 1

        mention = next((m for m in mentions if m[1] == head and m[0] >= cursor), None)
        if mention is not None and asset_name_comparison_key(mention[2]):
            if mention[0] > cursor:
                out.append(_V22UnitFragment(kind="prose", text=line[cursor : mention[0]]))
            out.append(
                _V22UnitFragment(
                    kind="dialogue",
                    speaker=asset_name_comparison_key(mention[2]),
                    text=inner.strip(),
                )
            )
            cursor = close_idx + 1
            scan = cursor
            continue

        if has_colon:
            prefix = line[cursor:open_idx]
            label_match = _V22_NARRATOR_PREFIX_RE.search(prefix)
            if label_match is None:
                scan = close_idx + 1
                continue
            label_start = cursor + label_match.start(1)
            if label_start > cursor:
                out.append(_V22UnitFragment(kind="prose", text=line[cursor:label_start]))
            out.append(_V22UnitFragment(kind="voiceover", text=inner.strip()))
            cursor = close_idx + 1
            scan = cursor
            continue

        if head > cursor and line[head - 1] == "]":
            scan = close_idx + 1
            continue

        if open_idx > cursor:
            out.append(_V22UnitFragment(kind="prose", text=line[cursor:open_idx]))
        out.append(_V22UnitFragment(kind="voiceover", text=inner.strip()))
        cursor = close_idx + 1
        scan = cursor

    if cursor < n:
        out.append(_V22UnitFragment(kind="prose", text=line[cursor:]))
    return out


def _convert_video_unit(item: dict[str, Any]) -> bool:
    raw_text = item.get("text")
    if not isinstance(raw_text, str) or "{" not in raw_text:
        return False
    normalized = normalize_prompt_source(raw_text)
    parsed_lines = [_parse_v22_unit_line(line) for line in normalized.split("\n")]
    if not any(frag.kind != "prose" for line in parsed_lines for frag in line):
        return False

    visual_mentions: set[str] = set()
    for line in parsed_lines:
        for frag in line:
            if frag.kind == "prose":
                for m in _V22_MENTION_RE.finditer(frag.text):
                    key = asset_name_comparison_key(m.group(1) or m.group(2) or "")
                    if key:
                        visual_mentions.add(key)

    next_lines: list[str] = []
    vo_lines: list[str] = []
    has_dialogue = False
    for line in parsed_lines:
        pieces: list[str] = []
        for frag in line:
            if frag.kind == "prose":
                pieces.append(frag.text)
            elif frag.kind == "dialogue":
                has_dialogue = True
                tag = format_say_tag(frag.speaker, frag.text)
                if frag.speaker not in visual_mentions:
                    visual_mentions.add(frag.speaker)
                    tag = f"@[{frag.speaker}] {tag}"
                if pieces and pieces[-1] and not pieces[-1][-1].isspace():
                    pieces.append(" ")
                pieces.append(tag)
            else:
                vo_lines.append(frag.text)
        joined = "".join(pieces).strip()
        if joined:
            next_lines.append(joined)

    keep = False
    if next_lines:
        item["text"] = "\n".join(next_lines)
    else:
        item["text"] = ""
        item["pending_authoring"] = True
        item["needs_replan"] = True
        keep = True

    if vo_lines:
        existing_vo = item.get("voiceover")
        vo_parts = [existing_vo.strip()] if isinstance(existing_vo, str) and existing_vo.strip() else []
        vo_parts.extend(vo_lines)
        item["voiceover"] = "\n".join(vo_parts)
        if has_dialogue:
            item["needs_replan"] = True
            keep = True
    return keep


def convert_item(item: dict[str, Any], kind: str) -> bool:
    """Return whether the original must be kept for manual recovery."""
    if kind == "video_units":
        return _convert_video_unit(item)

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

    narrator = item.get("novel_text" if kind == "segments" else "voiceover_text") if kind != "scenes" else None
    narrator = narrator.strip() if isinstance(narrator, str) else ""
    extra: list[dict[str, Any]] = []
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
    if kind == "scenes" and isinstance(item.get("voiceover"), list):
        raw_vo = item.pop("voiceover")
        for text in raw_vo:
            if isinstance(text, str) and text.strip():
                extra.append({"kind": "voiceover", "speaker": None, "text": text})
            else:
                keep = True

    had_utterances = "utterances" in item
    raw_utterances = item.pop("utterances", None)
    rows: list[dict[str, Any]] = []
    if had_utterances:
        if not isinstance(raw_utterances, list):
            keep = True
            rows = extra
        else:
            if any(line not in raw_utterances for line in extra):
                keep = True
            for entry in raw_utterances:
                if (
                    not isinstance(entry, dict)
                    or entry.get("kind") not in ("dialogue", "voiceover")
                    or not isinstance(entry.get("text"), str)
                    or not entry["text"].strip()
                ):
                    keep = True
                    continue
                if entry["kind"] == "dialogue":
                    sp = entry.get("speaker")
                    if not isinstance(sp, str) or not sp.strip():
                        keep = True
                        continue
                    rows.append({"kind": "dialogue", "speaker": sp.strip(), "text": entry["text"].strip()})
                else:
                    if entry.get("speaker") not in (None, ""):
                        keep = True
                    rows.append({"kind": "voiceover", "speaker": None, "text": entry["text"].strip()})
    else:
        rows = extra

    say_tags = [format_say_tag(row["speaker"], row["text"]) for row in rows if row["kind"] == "dialogue"]
    vo_lines = [row["text"] for row in rows if row["kind"] == "voiceover"]

    if say_tags:
        joined_say = "\n".join(say_tags)
        current_vp = item.get("video_prompt")
        if isinstance(current_vp, str) and current_vp.strip():
            item["video_prompt"] = f"{current_vp.rstrip()}\n{joined_say}"
        else:
            item["video_prompt"] = joined_say
            item.pop("pending_authoring", None)
        if narrator:
            item["needs_replan"] = True
            keep = True

    if vo_lines:
        if kind == "scenes":
            existing_vo = item.get("voiceover")
            vo_parts = [existing_vo.strip()] if isinstance(existing_vo, str) and existing_vo.strip() else []
            vo_parts.extend(vo_lines)
            item["voiceover"] = "\n".join(vo_parts)
            if say_tags:
                item["needs_replan"] = True
                keep = True
        else:
            keep = True

    return keep
