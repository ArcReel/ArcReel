import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from typing import Literal

from lib.project.asset_types import asset_name_comparison_key
from lib.references.reference_catalog import (
    ReferenceCatalog,
    build_reference_catalog,
    renamed_reference,
    split_derivative_reference,
)
from lib.script.script_models import ReferenceResource

_CONTROL_BYTES_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufeff]")
_LINE_BREAK_RE = re.compile(r"\r\n|[\r\x85\u2028\u2029]")
_INLINE_LINE_BREAK_RE = re.compile(r"\n+")

_XML_ENTITIES: dict[str, str] = {
    "lt": "<",
    "gt": ">",
    "quot": '"',
    "apos": "'",
    "amp": "&",
}
_XML_ENTITY_RE = re.compile(r"&(lt|gt|quot|apos|amp);")
_PLAIN_ENTITY_ESCAPE_RE = re.compile(r"&(?=(?:lt|gt|quot|apos|amp);)")
_SAY_NAME_END = r"(?=[\s/>]|$)"
_PLAIN_SAY_ESCAPE_RE = re.compile(rf"<(?=/?say{_SAY_NAME_END})", re.IGNORECASE)
_SAY_TAG_RE = re.compile(
    rf"""<say\s+who\s*=\s*(?:"([^"]*)"|'([^']*)')\s*>((?:(?!</?say{_SAY_NAME_END})[^\n])*?)</say\s*>""",
    re.IGNORECASE,
)
_SAY_TOKEN_CHECK_RE = re.compile(rf"</?say{_SAY_NAME_END}|＜/?say", re.IGNORECASE)
_EMPTY_SAY_SPEAKER_RE = re.compile(
    rf"""<say\s+who\s*=\s*(?:"\s*"|'\s*')\s*>((?:(?!</?say{_SAY_NAME_END})[^\n])*?)</say\s*>""",
    re.IGNORECASE,
)


def normalize_prompt_source(text: str) -> str:
    """提示词文本的统一边界清洗：剥离非换行控制字节、规整换行符并收敛到 Unicode NFC。"""
    cleaned = _CONTROL_BYTES_RE.sub("", text)
    cleaned = _LINE_BREAK_RE.sub("\n", cleaned)
    return unicodedata.normalize("NFC", cleaned)


def split_prompt_lines(text: str) -> list[str]:
    normalized = normalize_prompt_source(text)
    return normalized.split("\n") if normalized else []


def unescape_speech_xml(value: str) -> str:
    if "&" not in value:
        return value
    return _XML_ENTITY_RE.sub(lambda m: _XML_ENTITIES[m.group(1)], value)


def escape_speech_attr(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def escape_speech_body(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def escape_plain_prompt_text(value: str) -> str:
    escaped = _PLAIN_ENTITY_ESCAPE_RE.sub("&amp;", value)
    return _PLAIN_SAY_ESCAPE_RE.sub("&lt;", escaped)


def normalize_speaker_name(who: str) -> str:
    cleaned = normalize_prompt_source(who).replace("\n", " ").strip()
    return asset_name_comparison_key(split_derivative_reference(cleaned)[0])


def format_say_tag(who: str, text: str) -> str:
    clean_who = normalize_speaker_name(who)
    single_line = _INLINE_LINE_BREAK_RE.sub(" ", normalize_prompt_source(text)).strip()
    return f'<say who="{escape_speech_attr(clean_who)}">{escape_speech_body(single_line)}</say>'


def has_say_tag(text: str) -> bool:
    return bool(_SAY_TOKEN_CHECK_RE.search(normalize_prompt_source(text)))


def inspect_say_residue(rest: str) -> tuple[Literal["empty_speaker", "parse_failed"], str] | None:
    normalized = normalize_prompt_source(rest)
    empty_match = _EMPTY_SAY_SPEAKER_RE.search(normalized)
    if empty_match is not None:
        spoken = unescape_speech_xml(empty_match.group(1))
        if spoken.strip():
            return ("empty_speaker", spoken)
        return ("parse_failed", "")
    if _SAY_TOKEN_CHECK_RE.search(normalized) is not None:
        return ("parse_failed", "")
    return None


def _is_ascii_word_char(ch: str) -> bool:
    return ch == "_" or (ch.isascii() and ch.isalnum())


def _is_legacy_mention_char(ch: str) -> bool:
    return ch == "_" or (ch.isascii() and ch.isalnum()) or ("\u4e00" <= ch <= "\u9fff")


def _find_or_end(text: str, target: str, start: int) -> int:
    pos = text.find(target, start)
    return len(text) if pos == -1 else pos


@dataclass(frozen=True, slots=True)
class _MentionSpan:
    start: int
    end: int
    name: str


def _iter_mentions(text: str) -> Iterator[_MentionSpan]:
    n = len(text)
    next_close = next_lf = -1
    i = text.find("@")
    while i != -1:
        if (i > 0 and _is_ascii_word_char(text[i - 1])) or i + 1 >= n:
            i = text.find("@", i + 1)
            continue

        if text[i + 1] == "[":
            start = i + 2
            if next_close < start:
                next_close = _find_or_end(text, "]", start)
            if next_lf < start:
                next_lf = _find_or_end(text, "\n", start)
            close = next_close
            if start < close < next_lf:
                yield _MentionSpan(start=i, end=close + 1, name=text[start:close])
                i = text.find("@", close + 1)
                continue
            i = text.find("@", i + 1)
            continue

        j = i + 1
        while j < n and _is_legacy_mention_char(text[j]):
            j += 1
        if j > i + 1:
            yield _MentionSpan(start=i, end=j, name=text[i + 1 : j])
            i = text.find("@", j)
            continue
        i = text.find("@", i + 1)


@dataclass(frozen=True, slots=True)
class SpeechMark:
    speaker: str
    text: str
    raw: str


def split_speech_line(line: str) -> list[str | SpeechMark]:
    text = normalize_prompt_source(line)
    mentions = list(_iter_mentions(text))
    parts: list[str | SpeechMark] = []
    cursor = 0
    scan = 0
    n = len(text)
    while scan < n:
        say_match = _SAY_TAG_RE.search(text, scan)
        while say_match is not None:
            enclosing = next((m for m in mentions if m.start < say_match.start() < m.end), None)
            if enclosing is None:
                break
            say_match = _SAY_TAG_RE.search(text, enclosing.end)
        if say_match is None:
            break
        raw_who = unescape_speech_xml(
            say_match.group(1) if say_match.group(1) is not None else (say_match.group(2) or "")
        )
        speaker = normalize_speaker_name(raw_who)
        spoken = unescape_speech_xml(say_match.group(3))
        if not speaker or not spoken.strip():
            scan = say_match.end()
            continue
        start = say_match.start()
        end = say_match.end()
        if start > cursor:
            parts.append(text[cursor:start])
        parts.append(
            SpeechMark(
                speaker=speaker,
                text=spoken,
                raw=text[start:end],
            )
        )
        cursor = end
        scan = end

    if cursor < n:
        parts.append(text[cursor:])
    return parts


def line_speech_marks(line: str) -> list[SpeechMark]:
    return [part for part in split_speech_line(line) if isinstance(part, SpeechMark)]


def speech_line_description(parts: Iterable[str | SpeechMark]) -> str:
    return "".join(part for part in parts if isinstance(part, str))


def strip_speech_marks(line: str) -> str:
    return speech_line_description(split_speech_line(line))


def find_malformed_mention(line: str) -> str | None:
    text = normalize_prompt_source(line)
    for index, char in enumerate(text):
        if char == "＠" or (char == "@" and text[index + 1 : index + 2] == "［"):
            return text[index : index + 20]
    starts = {span.start for span in _iter_mentions(text)}
    for index in range(len(text) - 1):
        if text[index] != "@" or text[index + 1] != "[" or index in starts:
            continue
        if index > 0 and _is_ascii_word_char(text[index - 1]):
            continue
        return text[index : index + 20]
    return None


def extract_mentions(text: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw_line in split_prompt_lines(text):
        for part in split_speech_line(raw_line):
            if isinstance(part, SpeechMark):
                continue
            for span in _iter_mentions(part):
                name = asset_name_comparison_key(span.name)
                if name not in seen:
                    seen.add(name)
                    result.append(name)
    return result


def referenced_asset_names(text: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw_line in split_prompt_lines(text):
        for part in split_speech_line(raw_line):
            if isinstance(part, SpeechMark):
                if part.speaker and part.speaker not in seen:
                    seen.add(part.speaker)
                    result.append(part.speaker)
                continue
            for span in _iter_mentions(part):
                name = asset_name_comparison_key(span.name)
                if name and name not in seen:
                    seen.add(name)
                    result.append(name)
    return result


def dialogue_speakers(text: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for line in split_prompt_lines(text):
        for mark in line_speech_marks(line):
            if mark.speaker and mark.speaker not in seen:
                seen.add(mark.speaker)
                result.append(mark.speaker)
    return result


def canonicalize_speech_tags(text: str) -> str:
    normalized = normalize_prompt_source(text)
    if "/" not in normalized or not has_say_tag(normalized):
        return text
    changed = False
    rebuilt_lines: list[str] = []
    for raw_line in normalized.splitlines(keepends=True):
        content = raw_line.rstrip("\n")
        ending = raw_line[len(content) :]
        line_parts: list[str] = []
        for part in split_speech_line(content):
            if not isinstance(part, SpeechMark):
                line_parts.append(part)
                continue
            m = _SAY_TAG_RE.fullmatch(part.raw)
            raw_who = unescape_speech_xml(m.group(1) if m and m.group(1) is not None else (m.group(2) if m else ""))
            if "/" in raw_who:
                line_parts.append(format_say_tag(part.speaker, part.text))
                changed = True
            else:
                line_parts.append(part.raw)
        rebuilt_lines.append("".join(line_parts) + ending)
    return "".join(rebuilt_lines) if changed else text


def _unwrap_mention_token(token: str) -> str:
    stripped = token.strip()
    if stripped.startswith("@[") and stripped.endswith("]"):
        return stripped[2:-1]
    if stripped.startswith("@"):
        return stripped[1:]
    return stripped


def rewrite_mentions(text: str, old_name: str, new_name: str) -> tuple[str, int]:
    normalized = normalize_prompt_source(text)
    is_derivative_rename = bool(split_derivative_reference(asset_name_comparison_key(old_name))[1])
    pieces: list[str] = []
    last = 0
    count = 0
    say_matches = list(_SAY_TAG_RE.finditer(normalized))
    say_full_spans = [match.span(0) for match in say_matches]
    token_spans: list[tuple[int, int, str, Literal["mention", "say"]]] = [
        (span.start, span.end, span.name, "mention")
        for span in _iter_mentions(normalized)
        if not any(span.start < say_end and span.end > say_start for say_start, say_end in say_full_spans)
    ]
    if not is_derivative_rename:
        for match in say_matches:
            raw_who = unescape_speech_xml(match.group(1) if match.group(1) is not None else (match.group(2) or ""))
            speaker_base = normalize_speaker_name(raw_who)
            who_span = match.span(1) if match.group(1) is not None else match.span(2)
            if who_span[0] > 0 and speaker_base:
                token_spans.append((who_span[0] - 1, who_span[1] + 1, speaker_base, "say"))
    token_spans.sort(key=lambda item: item[0])

    for start, end, name, token_kind in token_spans:
        if start < last:
            continue
        renamed = renamed_reference(name, old_name, new_name)
        if renamed is None:
            continue
        replacement = (
            f'"{escape_speech_attr(normalize_speaker_name(renamed))}"' if token_kind == "say" else f"@[{renamed}]"
        )
        if normalized[start:end] == replacement:
            continue
        pieces.append(normalized[last:start])
        pieces.append(replacement)
        last = end
        count += 1
    if not count:
        return text, 0
    pieces.append(normalized[last:])
    return "".join(pieces), count


def remap_mentions(text: str, remap: Callable[[str, bool], str | None]) -> str:
    pieces: list[str] = []
    for raw_line in normalize_prompt_source(text).splitlines(keepends=True):
        content = raw_line.rstrip("\n")
        ending = raw_line[len(content) :]
        rebuilt = _remap_line(content, remap)
        pieces.append((content if rebuilt is None else rebuilt) + ending)
    return "".join(pieces)


def _remap_line(line: str, remap: Callable[[str, bool], str | None]) -> str | None:
    changed = False
    out: list[str] = []
    for part in split_speech_line(line):
        if isinstance(part, SpeechMark):
            replacement = remap(part.speaker, True) if part.speaker else None
            if replacement is not None:
                unwrapped = normalize_speaker_name(_unwrap_mention_token(replacement))
                out.append(format_say_tag(unwrapped, part.text) if unwrapped else part.text)
                changed = True
            else:
                out.append(part.raw)
            continue
        last = 0
        for span in _iter_mentions(part):
            replacement = remap(asset_name_comparison_key(span.name), False)
            if replacement is None:
                continue
            out.append(part[last : span.start])
            out.append(replacement)
            last = span.end
            changed = True
        out.append(part[last:])
    return "".join(out) if changed else None


def derive_references_from_text(
    text: str, project: dict, *, catalog: ReferenceCatalog | None = None
) -> tuple[list[ReferenceResource], list[str]]:
    return resolve_references(extract_mentions(text), project, catalog=catalog)


def render_mentions(text: str, render: Callable[[str], str]) -> str:
    normalized = normalize_prompt_source(text)
    if "@" not in normalized:
        return text
    parts: list[str] = []
    last = 0
    for span in _iter_mentions(normalized):
        parts.append(normalized[last : span.start])
        parts.append(render(asset_name_comparison_key(span.name)))
        last = span.end
    if last == 0:
        return text
    parts.append(normalized[last:])
    return "".join(parts)


def render_matched_mentions(text: str, render: Callable[[str], str | None]) -> str:
    normalized = normalize_prompt_source(text)
    if "@" not in normalized:
        return text
    parts: list[str] = []
    last = 0
    for span in _iter_mentions(normalized):
        replacement = render(asset_name_comparison_key(span.name))
        if replacement is None:
            continue
        parts.append(normalized[last : span.start])
        parts.append(replacement)
        last = span.end
    if last == 0:
        return text
    parts.append(normalized[last:])
    return "".join(parts)


def strip_non_empty_mentions(text: str) -> str:
    return render_matched_mentions(
        text,
        lambda name: "" if split_derivative_reference(name)[0] else None,
    )


def render_mentions_as_subjects(text: str, names: Collection[str]) -> str:
    normalized_names = {asset_name_comparison_key(name) for name in names}
    normalized = normalize_prompt_source(text)
    parts: list[str] = []
    last = 0
    for span in _iter_mentions(normalized):
        parts.append(unescape_speech_xml(normalized[last : span.start]))
        canonical = asset_name_comparison_key(span.name)
        parts.append(f"<{canonical}>" if canonical in normalized_names else normalized[span.start : span.end])
        last = span.end

    parts.append(unescape_speech_xml(normalized[last:]))
    return "".join(parts)


def resolve_references(
    names: list[str],
    project: dict,
    *,
    catalog: ReferenceCatalog | None = None,
) -> tuple[list[ReferenceResource], list[str]]:
    if catalog is None:
        catalog = build_reference_catalog(project)
    refs: list[ReferenceResource] = []
    missing: list[str] = []
    seen: set[str] = set()
    for raw_name in names:
        name = asset_name_comparison_key(raw_name)
        if name in seen:
            continue
        seen.add(name)
        entry = catalog.resolve(name)
        if entry is not None and entry.asset_type in ("product", "character", "scene", "prop"):
            refs.append(ReferenceResource(type=entry.asset_type, name=name))
        else:
            missing.append(name)
    return refs, missing
