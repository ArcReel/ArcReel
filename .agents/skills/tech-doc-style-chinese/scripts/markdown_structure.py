"""两个 Markdown 工具共用的结构判断。"""

import re


def front_matter_end(lines: list[str]) -> int:
    """仅识别闭合的映射型文档头，顶层列表按 Markdown 正文处理。"""
    if not lines or lines[0].removeprefix("\ufeff").rstrip() != "---":
        return 0
    started = False
    for index, line in enumerate(lines[1:], 1):
        if line.rstrip() in {"---", "..."}:
            return index + 1
        value = line.strip()
        if started or not value or value.startswith("#"):
            continue
        if value.startswith(("- ", "[", "* ", "+ ")) or value == "-":
            return 0
        if not (value.startswith("{") or re.match(r"[^:]+:(?:\s|$)", value)):
            return 0
        started = True
    return 0
