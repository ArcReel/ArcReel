"""对可识别的 Markdown 正文做保守排版。只改词元之间的 ASCII 空格。"""
from __future__ import annotations

import re
from dataclasses import dataclass

if __package__:
    from .unwrap_md_paragraphs import KIND_TEXT, KIND_LIST_ITEM, multiline_code_lines, scan_structure
else:
    from unwrap_md_paragraphs import KIND_TEXT, KIND_LIST_ITEM, multiline_code_lines, scan_structure

HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
PUNCT = "，。！？；：、（）「」『』《》【】……"
UNITS = set("B KB MB GB TB PB KiB MiB GiB TiB ms ns μs Hz kHz MHz GHz mm cm km kg °C Mbps Gbps".split())
MESSAGES = {
    "T001": "中文与英文之间留一个半角空格",
    "T002": "中文与数字之间留一个半角空格",
    "T003": "中文与行内代码之间留一个半角空格",
    "T004": "去掉中文全角标点旁的多余空格",
    "T005": "合并正文中的重复空格",
    "T006": "数字与计量单位之间留一个半角空格",
    "T007": "百分号或角度符号紧跟数字",
    "T008": "确认中文引号是否应改为「」",
    "T009": "确认中文省略号是否应改为……",
    "T010": "确认是否应使用中文全角标点",
    "T011": "疑似命令参数，已跳过整行。请核对参数并用行内代码标记命令",
}
OPTION = re.compile(r"(?<![A-Za-z0-9_.-])(?:--[A-Za-z][\w-]*|-[A-Za-z])(?=[ \t=]|\d)")
# 裸 URL 中的中文标点可能属于路径或查询串。边界不明时保留到空白处。
# 复杂链接、转义、模板和无法配对的标记整行跳过。
TOKEN = re.compile(
    r"(?P<code>(?P<ticks>\x60+)(?!\x60).+?(?<!\x60)(?P=ticks)(?!\x60))"
    r"|(?P<link>\[(?P<label>[^\[\]\x60]+)\]\([^()\n]*\))"
    r"|(?P<brand>豆瓣FM|哔哩哔哩HD|Node\.js)"
    r"|(?P<literal>(?:[a-zA-Z][a-zA-Z0-9+.-]*://|www\.)\S+"
    r"|(?:/|\.{1,2}/|~/)"
    r"[^\s，。；：！？、（）「」『』【】]+"
    r"|(?<![\w.-])[\w.+-]+[/@][^\s，。；：！？、（）「」『』【】]+"
    r"|(?<![\w.-])(?!\w*Node\.js)[\w.+-]+\.[a-zA-Z]{2,}(?![a-zA-Z]))"
    r"|(?P<unit>°C|μs)|(?P<number>[+-]?\d+(?:[.,]\d+)*)"
    r"|(?P<latin>[A-Za-z][A-Za-z0-9]*(?:[.-][A-Za-z0-9]+)*[+#]*)"
    r"|(?P<space> +)|(?P<char>.)"
)
ADVICE = re.compile(r'(?P<T008>["“”])|(?P<T009>(?<!\.)\.{3}(?!\.))|(?P<T010>[(,;:!?)](?=[\u3400-\u9fff])|(?<=[\u3400-\u9fff])[,;:!?()])')
IGNORE = "<!-- copy-lint-disable-line -->"


@dataclass(frozen=True)
class Issue:
    line: int
    col: int
    rule: str


def edge(token, first):
    if token.lastgroup == "code":
        return "code"
    if token.lastgroup == "unit":
        return "latin"
    value = token.group("label") or token.group()
    ch = value[0 if first else -1]
    if HAN.fullmatch(ch):
        return "han"
    if ch in PUNCT:
        return "punct"
    if token.lastgroup == "number" or ch.isdigit() or ch in "%°":
        return "number"
    if (ch.isascii() and ch.isalpha()) or ch in "+#":
        return "latin"
    return "other"


def spacing(left, right, gap):
    if "literal" in (left.lastgroup, right.lastgroup):
        return None
    a, b = edge(left, False), edge(right, True)
    if "other" in (a, b):
        return None
    if "punct" in (a, b):
        return "T004", ""
    if left.lastgroup == "number":
        if right.group() in UNITS:
            return "T006", " "
        if right.group() in ("%", "°"):
            return "T007", ""
    if "han" in (a, b) and a != b:
        kind = b if a == "han" else a
        return {"latin": "T001", "number": "T002", "code": "T003"}[kind], " "
    if len(gap) > 1 and "han" in (a, b):
        return "T005", " "
    return None


def format_line(body, line, offset, issues):
    if not HAN.search(body) or IGNORE in body or "\\" in body.rstrip("\\"):
        return body
    if body.lstrip().startswith(('"', "'")) and re.match(r"""^\s*["'][^"']+["']\s*:""", body):
        return body
    tokens = [m for m in TOKEN.finditer(body) if m.lastgroup != "space"]
    # 不拆改代码、链接目标或路径中的内容。链接只参与两侧边界判断。
    plain = list(body)
    for token in tokens:
        if token.lastgroup in {"literal", "code", "link"}:
            plain[token.start():token.end()] = " " * len(token.group())
    visible = "".join(plain)
    option = OPTION.search(visible)
    if option:
        issues.append(Issue(line, offset + option.start() + 1, "T011"))
        return body
    if any(t.lastgroup == "char" and t.group() in "\x60[]<>\\{}$|_=/@*" for t in tokens):
        return body
    for match in ADVICE.finditer(visible):
        issues.append(Issue(line, offset + match.start() + 1, match.lastgroup))
    parts = []
    cursor = 0
    for i, (left, right) in enumerate(zip(tokens, tokens[1:])):
        # 数字之间的 % 可能是取模运算符，保留原有间距。
        if (right.group() == "%" and i + 2 < len(tokens)
                and tokens[i + 2].lastgroup == "number"):
            continue
        gap = body[left.end():right.start()]
        change = spacing(left, right, gap)
        if change and gap != change[1]:
            issues.append(Issue(line, offset + left.end() + 1, change[0]))
            parts.extend((body[cursor:left.end()], change[1]))
            cursor = right.start()
    return "".join(parts) + body[cursor:]


def format_markdown(text, keep=()):
    """返回候选文本及原始行列位置，保留 BOM、行尾和显式换行。"""
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    source = text[len(bom):]
    scan = scan_structure(source)
    protected = multiline_code_lines(scan)
    output = source.splitlines(keepends=True)
    issues = []
    # 无法逐行解析的链接、HTML 和模板可能包含跨行字面量，保守跳过整段。
    group_start = 1
    uncertain = False
    for item in scan.lines:
        if not item.raw.strip():
            group_start = item.line + 1
            uncertain = False
        elif uncertain:
            protected.add(item.line)
        elif re.search(r"\]\(\s*$|<\w+[^>]*$|<(?:code|pre)\b(?!.*</(?:code|pre)>)", item.raw, re.I):
            protected.update(range(group_start, item.line + 1))
            uncertain = True
    for item in scan.lines:
        if item.kind not in (KIND_TEXT, KIND_LIST_ITEM) or item.line in protected:
            continue
        raw = item.raw
        start = len(item.prefix)
        body = raw[start:]
        if (body.startswith((">", "#")) or re.search(r"[ぁ-ヿ가-힣]", body)
                or any(term in body for term in keep)):
            continue
        formatted = format_line(body, item.line, start, issues)
        output[item.line - 1] = raw[:start] + formatted + output[item.line - 1][len(raw):]
    return bom + "".join(output), issues
