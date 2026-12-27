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

_BOM = "\ufeff"

_SPEAKER_SEPARATORS = "：:"
_LEGACY_NARRATOR_LABELS = ("旁白", "画外音")
_LEGACY_NARRATOR_BOUNDARY = frozenset("。！？；，、,.!?;")


def _legacy_narrator_label_start(text: str, cursor: int, head: int) -> int | None:
    segment = text[cursor:head]
    for label in _LEGACY_NARRATOR_LABELS:
        if not segment.endswith(label):
            continue
        pos = head - len(label)
        if pos == cursor or text[pos - 1].isspace() or text[pos - 1] in _LEGACY_NARRATOR_BOUNDARY:
            return pos
    return None


_XML_ENTITIES: dict[str, str] = {
    "lt": "<",
    "gt": ">",
    "quot": '"',
    "apos": "'",
    "amp": "&",
}
_XML_ENTITY_RE = re.compile(r"&(lt|gt|quot|apos|amp);")
_PLAIN_ENTITY_ESCAPE_RE = re.compile(r"&(?=(?:lt|gt|quot|apos|amp);)")
_PLAIN_SAY_ESCAPE_RE = re.compile(r"<(?=/?say\b)", re.IGNORECASE)
_SAY_TAG_RE = re.compile(
    r"""<say\s+who\s*=\s*(?:"([^"]*)"|'([^']*)')\s*>((?:(?!</?say\b)[^\r\n])*?)</say\s*>""",
    re.IGNORECASE,
)
_SAY_TOKEN_CHECK_RE = re.compile(r"</?say(?:\b|>|/)|＜/?say", re.IGNORECASE)
_EMPTY_SAY_SPEAKER_RE = re.compile(
    r"""<say\s+who\s*=\s*(?:"\s*"|'\s*')\s*>((?:(?!</?say\b)[^\r\n])*?)</say\s*>""",
    re.IGNORECASE,
)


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


_SPEECH_LINE_BREAK_RE = re.compile(r"[\r\n\x0b\x0c\x1c-\x1e\x85\u2028\u2029]+")


def format_say_tag(who: str, text: str) -> str:
    single_line = _SPEECH_LINE_BREAK_RE.sub(" ", text)
    return f'<say who="{escape_speech_attr(who)}">{escape_speech_body(single_line)}</say>'


def has_say_tag(text: str) -> bool:
    return bool(_SAY_TOKEN_CHECK_RE.search(text))


def inspect_say_residue(rest: str) -> tuple[Literal["empty_speaker", "parse_failed"], str] | None:
    empty_match = _EMPTY_SAY_SPEAKER_RE.search(rest)
    if empty_match is not None:
        spoken = unescape_speech_xml(empty_match.group(1))
        if spoken.strip():
            return ("empty_speaker", spoken)
        return ("parse_failed", "")
    if _SAY_TOKEN_CHECK_RE.search(rest) is not None:
        return ("parse_failed", "")
    return None


def _normalize_source(text: str) -> str:
    """引用语法文本的入口归一：去掉全部 U+FEFF，并把编码形式收敛到 Unicode NFC。

    两者同一性质——屏幕上看不见的字节差异，却让按字节走的判定分叉，故合并在一个入口处理。
    BOM 不止出现在文档开头：粘贴拼接会把它带到任意行首，而分叉是按行发生的。NFC 则是
    资产名比对的坐标系（见 :func:`lib.project.asset_types.asset_name_comparison_key`）：说话人位与
    ``@[名称]`` 引用都要与资产表的 key 判等，正文以 NFD 落盘、资产表以 NFC 登记时两者
    肉眼同字却判不相等。

    归一落在三个行级原语（``split_speech_line`` / ``leading_mention_before_colon`` /
    ``find_malformed_mention``）上——它们各自与前端同名函数互为镜像，单独调用时也须同判。
    名字提取出口再经比对 helper 去除两端空白；因此说话人名与 mention 名一律已 strip + NFC，
    台词文本已是 NFC。
    """
    stripped = text.replace(_BOM, "") if _BOM in text else text
    return unicodedata.normalize("NFC", stripped)


def _is_ascii_word_char(ch: str) -> bool:
    return ch == "_" or (ch.isascii() and ch.isalnum())


def _is_legacy_mention_char(ch: str) -> bool:
    return ch == "_" or (ch.isascii() and ch.isalnum()) or ("\u4e00" <= ch <= "\u9fff")


def _find_or_end(text: str, target: str, start: int) -> int:
    """``text`` 中 ``start`` 起第一个 ``target`` 的位置；没有时返回 ``len(text)``。"""
    pos = text.find(target, start)
    return len(text) if pos == -1 else pos


def _iter_mentions(text: str) -> Iterator[tuple[int, int, str]]:
    """Yield (start, end, name) for @名称 / @[名称] mentions.

    The left side of `@` must not be an ASCII word character, otherwise the text
    is treated as an email/id fragment. Wrapped mentions may contain punctuation
    but cannot cross line breaks. Curly-brace wrapping is intentionally excluded
    because the editor only writes `@[名称]` and the runtime contract stays on a
    single wrapped form.
    """
    n = len(text)
    next_close = next_lf = next_cr = -1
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
            if next_cr < start:
                next_cr = _find_or_end(text, "\r", start)
            close = next_close
            if start < close < min(next_lf, next_cr):
                yield i, close + 1, text[start:close]
                i = text.find("@", close + 1)
                continue
            i = text.find("@", i + 1)
            continue

        j = i + 1
        while j < n and _is_legacy_mention_char(text[j]):
            j += 1
        if j > i + 1:
            yield i, j, text[i + 1 : j]
            i = text.find("@", j)
            continue
        i = text.find("@", i + 1)


@dataclass(frozen=True)
class SpeechMark:
    speaker: str
    text: str
    raw: str
    derivative: str = ""
    syntax: Literal["say", "legacy"] = "say"

    @property
    def speaker_reference(self) -> str:
        return f"{self.speaker}/{self.derivative}" if self.derivative else self.speaker


def _find_legacy_brace_mark(
    text: str,
    mentions: list[tuple[int, int, str]],
    cursor: int,
    scan: int,
    limit: int,
) -> tuple[int, int, SpeechMark] | None:
    while True:
        open_index = text.find("{", scan, limit)
        if open_index < 0:
            return None
        enclosing = next((m for m in mentions if m[0] < open_index < m[1]), None)
        if enclosing is not None:
            scan = enclosing[1]
            continue
        close_index = text.find("}", open_index + 1, limit)
        while close_index >= 0 and any(m[0] < close_index < m[1] for m in mentions):
            close_index = text.find("}", close_index + 1, limit)
        if close_index < 0:
            return None
        inner = text[open_index + 1 : close_index]
        if "{" in inner:
            scan = open_index + 1
            continue
        if not inner.strip():
            scan = close_index + 1
            continue

        head = open_index
        while head > cursor and text[head - 1].isspace():
            head -= 1
        separator_colon = False
        if head > cursor and text[head - 1] in _SPEAKER_SEPARATORS:
            head -= 1
            separator_colon = True
            while head > cursor and text[head - 1].isspace():
                head -= 1

        speaker = ""
        derivative = ""
        start = open_index
        mention = next((m for m in mentions if m[1] == head and m[0] >= cursor), None)
        if mention is not None:
            speaker, derivative = split_derivative_reference(asset_name_comparison_key(mention[2]))
            if not speaker:
                scan = close_index + 1
                continue
            start = mention[0]
        elif separator_colon:
            narrator_start = _legacy_narrator_label_start(text, cursor, head)
            if narrator_start is None:
                scan = close_index + 1
                continue
            start = narrator_start
        elif head > cursor and text[head - 1] == "]":
            scan = close_index + 1
            continue

        return (
            start,
            close_index + 1,
            SpeechMark(
                speaker=speaker,
                text=unescape_speech_xml(inner),
                raw=text[start : close_index + 1],
                derivative=derivative,
                syntax="legacy",
            ),
        )


def split_speech_line(line: str) -> list[str | SpeechMark]:
    text = _normalize_source(line)
    mentions = list(_iter_mentions(text))
    parts: list[str | SpeechMark] = []
    cursor = 0
    scan = 0
    n = len(text)
    while scan < n:
        say_match = _SAY_TAG_RE.search(text, scan)
        while say_match is not None:
            enclosing_say = next((m for m in mentions if m[0] < say_match.start() < m[1]), None)
            if enclosing_say is None:
                break
            say_match = _SAY_TAG_RE.search(text, enclosing_say[1])
        say_limit = say_match.start() if say_match is not None else n
        legacy = _find_legacy_brace_mark(text, mentions, cursor, scan, say_limit)
        if legacy is not None:
            start, end, mark = legacy
            if start > cursor:
                parts.append(text[cursor:start])
            parts.append(mark)
            cursor = end
            scan = end
            continue
        if say_match is None:
            break
        raw_who = unescape_speech_xml(
            say_match.group(1) if say_match.group(1) is not None else (say_match.group(2) or "")
        )
        speaker, derivative = split_derivative_reference(asset_name_comparison_key(raw_who))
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
                derivative=derivative,
                syntax="say",
            )
        )
        cursor = end
        scan = end

    if cursor < n:
        parts.append(text[cursor:])
    return parts


def line_speech_marks(line: str) -> list[SpeechMark]:
    """一行里按出现顺序排列的发声记号。"""
    return [part for part in split_speech_line(line) if isinstance(part, SpeechMark)]


def speech_line_description(parts: Iterable[str | SpeechMark]) -> str:
    """``split_speech_line`` 结果里记号之外的残余文本，即这一行的画面描述。

    收在此处而不是各调用侧就地 join：同时要记号与残余的调用方（预览派生、发声准入、草稿
    校验）只能切一次再各取一半，否则「什么算描述」会在三处各写一遍、日后随记号语法一起漂移。
    """
    return "".join(part for part in parts if isinstance(part, str))


def strip_speech_marks(line: str) -> str:
    """去掉全部发声记号后剩下的画面描述文本（归一形）。

    参考图派生与产物依据都按此文本判定：只在花括号前出现的角色只绑声音、不进画面参考，
    而同一行里写在记号之外的 ``@[名称]`` 照常进参考图。
    """
    return speech_line_description(split_speech_line(line))


def leading_mention_before_colon(line: str) -> str | None:
    """行首为 ``@[名称]：`` 形态时返回该名称，否则返回 ``None``（只看名称与冒号，不判花括号）。

    与「这行首是不是一个发声记号」的严判之差即「本想写台词但写坏了」：漏花括号、花括号不
    成对、说话人位空白。机器产物校验据此把这类行判违约，而不是让它以画面描述的身份放行
    （说话人会被派生成参考图、台词则整句消失）。返回名称而不是布尔，是因为这一形态还要看
    名称是不是角色——场景 / 道具做小标题（``@[酒馆]：木门被风吹开``）是合法的画面描述写法，
    不能与漏花括号的台词混为一谈。
    """
    stripped = _normalize_source(line).strip()
    if not stripped.startswith("@"):
        return None
    first = next(_iter_mentions(stripped), None)
    if first is None or first[0] != 0:
        return None
    rest = stripped[first[1] :].lstrip()
    if not rest or rest[0] not in "：:":
        return None
    return asset_name_comparison_key(first[2])


def find_malformed_mention(line: str) -> str | None:
    """返回行内首个写坏的 ``@[`` 引用片段（如 ``@[李明`` / ``@[]``）；没有则返回 ``None``。

    ``_iter_mentions`` 对这类 token 静默不产出 mention，正文里的坏 token 因此既不进
    references，又会被 ``render_mentions_as_subjects`` 原样带进供应商请求（它只替换认得的
    mention、从不删字）。左侧是 ASCII 词字符时按邮箱 / id 片段跳过，与 ``_iter_mentions`` 同口径。

    全角形（``＠[李明]`` / ``@［李明］``）一并算坏 token：中文输入法下模型很容易写出，而语法只认
    半角，静默放行的后果同样是那张参考图从视频请求里消失。
    """
    text = _normalize_source(line)
    for index, char in enumerate(text):
        if char == "＠" or (char == "@" and text[index + 1 : index + 2] == "［"):
            return text[index : index + 20]
    starts = {start for start, _end, _name in _iter_mentions(text)}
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
    for raw_line in text.splitlines():
        for part in split_speech_line(raw_line):
            if isinstance(part, SpeechMark):
                continue
            for _start, _end, raw_name in _iter_mentions(part):
                name = asset_name_comparison_key(raw_name)
                if name not in seen:
                    seen.add(name)
                    result.append(name)
    return result


def referenced_asset_names(text: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw_line in text.splitlines():
        for part in split_speech_line(raw_line):
            if isinstance(part, SpeechMark):
                reference = part.speaker_reference
                if reference and reference not in seen:
                    seen.add(reference)
                    result.append(reference)
                continue
            for _start, _end, raw_name in _iter_mentions(part):
                name = asset_name_comparison_key(raw_name)
                if name and name not in seen:
                    seen.add(name)
                    result.append(name)
    return result


def speech_speaker_references(text: str) -> list[str]:
    """台词记号的说话人位写下的引用名（保持首现顺序、去重），可能是 ``本体名/衍生名``。

    与 ``dialogue_speakers`` 的本体名列表互补：那一份回答「这句台词绑谁的声音」，本函数
    回答「作者在说话人位写下的是哪套外观」，衍生是否登记据此判定。
    """
    seen: set[str] = set()
    result: list[str] = []
    for line in text.splitlines():
        for mark in line_speech_marks(line):
            reference = mark.speaker_reference
            if reference and reference not in seen:
                seen.add(reference)
                result.append(reference)
    return result


def _unwrap_mention_token(token: str) -> str:
    stripped = token.strip()
    if stripped.startswith("@[") and stripped.endswith("]"):
        return stripped[2:-1]
    if stripped.startswith("@"):
        return stripped[1:]
    return stripped


def rewrite_mentions(text: str, old_name: str, new_name: str) -> tuple[str, int]:
    pieces: list[str] = []
    last = 0
    count = 0
    say_matches = list(_SAY_TAG_RE.finditer(text))
    say_full_spans = [match.span(0) for match in say_matches]
    token_spans: list[tuple[int, int, str, Literal["mention", "say"]]] = [
        (start, end, name, "mention")
        for start, end, name in _iter_mentions(text)
        if not any(start < say_end and end > say_start for say_start, say_end in say_full_spans)
    ]
    for match in say_matches:
        raw_who = unescape_speech_xml(match.group(1) if match.group(1) is not None else (match.group(2) or ""))
        who_span = match.span(1) if match.group(1) is not None else match.span(2)
        if who_span[0] > 0:
            token_spans.append((who_span[0] - 1, who_span[1] + 1, raw_who, "say"))
    token_spans.sort(key=lambda item: item[0])

    for start, end, name, token_kind in token_spans:
        if start < last:
            continue
        renamed = renamed_reference(name, old_name, new_name)
        if renamed is None:
            continue
        replacement = f'"{escape_speech_attr(renamed)}"' if token_kind == "say" else f"@[{renamed}]"
        if text[start:end] == replacement:
            continue
        pieces.append(text[last:start])
        pieces.append(replacement)
        last = end
        count += 1
    if not count:
        return text, 0
    pieces.append(text[last:])
    return "".join(pieces), count


def remap_mentions(text: str, remap: Callable[[str, bool], str | None]) -> str:
    """按 *remap* 一次改写正文里的 ``@`` 引用，返回新正文。

    *remap* 收到引用名（比对坐标系）与「是否在发声记号的说话人位」，返回替换这个引用的整段文本
    （如 ``@[新名]``，或退为纯文本的名字），返回 ``None`` 保持原样。多个名字在一次遍历里同时改写，
    互不串改。只重建有改动的行：重建的行经解析器入口归一，未改动的行逐字保留。
    """
    pieces: list[str] = []
    for raw_line in text.splitlines(keepends=True):
        content = raw_line.rstrip("\r\n")
        ending = raw_line[len(content) :]
        rebuilt = _remap_line(content, remap)
        pieces.append((content if rebuilt is None else rebuilt) + ending)
    return "".join(pieces)


def _remap_line(line: str, remap: Callable[[str, bool], str | None]) -> str | None:
    changed = False
    out: list[str] = []
    for part in split_speech_line(line):
        if isinstance(part, SpeechMark):
            if part.syntax == "say":
                replacement = remap(part.speaker_reference, True) if part.speaker else None
                if replacement is not None:
                    unwrapped = _unwrap_mention_token(replacement)
                    out.append(format_say_tag(unwrapped, part.text) if unwrapped else part.text)
                    changed = True
                else:
                    out.append(part.raw)
                continue
            raw = part.raw
            first = next(_iter_mentions(raw), None) if part.speaker else None
            replacement = remap(asset_name_comparison_key(first[2]), True) if first and first[0] == 0 else None
            if first is not None and replacement is not None:
                raw = replacement + raw[first[1] :]
                changed = True
            out.append(raw)
            continue
        last = 0
        for start, end, name in _iter_mentions(part):
            replacement = remap(asset_name_comparison_key(name), False)
            if replacement is None:
                continue
            out.append(part[last:start])
            out.append(replacement)
            last = end
            changed = True
        out.append(part[last:])
    return "".join(out) if changed else None


def derive_references_from_text(
    text: str, project: dict, *, catalog: ReferenceCatalog | None = None
) -> tuple[list[ReferenceResource], list[str]]:
    """引用语法正文 → ``(references, missing)`` 的唯一派生入口。

    参考图是纯派生物、不落盘：机器产物校验（``lib.script.reference_video.draft_validation
    .validate_unit_text``）、编辑器预览与执行期请求投影都经本函数从同一份正文派生。三者的
    **严格度**按「产物来源是否有作者意图可保护」分流——机器产物对 ``missing`` 与能力上限一律拒，
    人写产物只警告、照常生成——但**派生本身**必须同一套：分成多处各自 ``extract_mentions`` +
    ``resolve_references`` 时，任一侧的口径调整（如台词记号的说话人位不计入参考图）都会让同一份
    正文在编辑器与生成侧派生出不同的 ``图N`` 编号。

    ``catalog`` 是调用方已从同一份 ``project`` 构造的引用目录，批量派生时传入以免逐条重建。
    """
    return resolve_references(extract_mentions(text), project, catalog=catalog)


def render_mentions(text: str, render: Callable[[str], str]) -> str:
    """把正文中每个 ``@[X]`` / ``@X`` 就地换成 ``render(X)`` 的返回值。

    名字先归一到比对坐标系再交给 ``render``（NFD 落盘的 ``@[名称]`` 与 NFC 登记的同一个
    名字因此同判）；mention 之外的文本一个字节都不动——没有记号的正文原样返回，格式写坏而
    解析不出的记号也原样保留。分镜图 / 宫格图路线用它把 ``@[名称]`` 换成参考图编号，
    :func:`render_mentions_as_subjects` 则是参考生视频路线的主体记号形态。
    """
    if "@" not in text:
        return text
    parts: list[str] = []
    last = 0
    for start, end, name in _iter_mentions(text):
        parts.append(text[last:start])
        parts.append(render(asset_name_comparison_key(name)))
        last = end
    if last == 0:
        return text
    parts.append(text[last:])
    return "".join(parts)


def render_matched_mentions(text: str, render: Callable[[str], str | None]) -> str:
    """同 :func:`render_mentions`，但 ``render`` 返回 ``None`` 的 mention 原样保留（含 ``@`` 与括号）。"""
    if "@" not in text:
        return text
    parts: list[str] = []
    last = 0
    for start, end, name in _iter_mentions(text):
        replacement = render(asset_name_comparison_key(name))
        if replacement is None:
            continue
        parts.append(text[last:start])
        parts.append(replacement)
        last = end
    if last == 0:
        return text
    parts.append(text[last:])
    return "".join(parts)


def strip_non_empty_mentions(text: str) -> str:
    return render_matched_mentions(
        text,
        lambda name: "" if split_derivative_reference(name)[0] else None,
    )


def render_mentions_as_subjects(text: str, names: Collection[str]) -> str:
    normalized_names = {asset_name_comparison_key(name) for name in names}
    text = _normalize_source(text)
    parts: list[str] = []
    last = 0
    for start, end, name in _iter_mentions(text):
        parts.append(unescape_speech_xml(text[last:start]))
        canonical = asset_name_comparison_key(name)
        parts.append(f"<{canonical}>" if canonical in normalized_names else text[start:end])
        last = end

    parts.append(unescape_speech_xml(text[last:]))
    return "".join(parts)


def resolve_references(
    names: list[str],
    project: dict,
    *,
    catalog: ReferenceCatalog | None = None,
) -> tuple[list[ReferenceResource], list[str]]:
    """按引用目录把 mention 名字分派成 ReferenceResource。

    已登记判定与归属决议（含新项目共享名称空间之前的存量重复名，按商品→角色→场景→道具）
    都由 :func:`lib.references.reference_catalog.build_reference_catalog` 定义，本函数只做顺序与去重。

    产出的 ``ReferenceResource.name`` 与 ``missing`` 一律是比对坐标系
    （:func:`lib.project.asset_types.asset_name_comparison_key`）下的形式：下游拿它回查资产表、
    与说话人判等、在正文里替换成主体记号 ``<X>``，三处都要与这里的判定同形，否则「这里判已
    登记、下游查不到」。入参 ``names`` 通常已出自本模块的解析器（已归一），归一是幂等的补齐，
    覆盖直接传外部名字的调用方。

    Returns:
        (refs, missing): refs 保持入参顺序；missing 是目录里没有的名字
    """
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
        if entry is not None:
            refs.append(ReferenceResource(type=entry.asset_type, name=name))  # type: ignore[arg-type]  # 目录条目的 asset_type 取自 ASSET_SPECS 的键，恒为四种资产类型之一，但以 str 承载
        else:
            missing.append(name)
    return refs, missing
