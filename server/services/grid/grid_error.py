"""宫格失败原因的持久化编码与公开投影清洗。

历史版本在 ``execute_grid_task`` 中曾将完整 ``traceback.format_exc()`` 落盘到
``GridGeneration.error_message``。本模块同时守住写入点与公开读取投影：
- 写入点复用 :func:`encode_task_failure_message`，不落盘 Python 堆栈；
- 公开投影剥离已持久化旧数据中的堆栈与宿主机路径，并复用
  :func:`redact_diagnostic_text` / :func:`sanitize_diagnostic_payload` 遮蔽凭据。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from lib.generation.generation_result import (
    decode_generation_problem,
    encode_generation_problem,
    problem_from_task_failure,
)
from lib.generation.task_failure import encode_failure, parse_failure, render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import render_message
from lib.i18n.display_names import DisplayNames
from lib.infra.logging_utils import redact_diagnostic_text, sanitize_diagnostic_payload
from lib.script.grid.models import GridGeneration

_TRACEBACK_HEADER_RE = re.compile(
    r"(?m)^[^\S\r\n]*(?:[+|]\s*)?(?:Exception Group )?Traceback \(most recent call last\):\s*$"
)
_STACK_FRAME_RE = re.compile(r'(?m)^[^\S\r\n]*(?:[+|]\s*)?File\s+"[^"]*",\s*line\s+\d+.*$')
_CHAIN_SEPARATOR_RE = re.compile(
    r"(?m)^(?:The above exception was the direct cause of the following exception:"
    r"|During handling of the above exception, another exception occurred:)\s*$"
)
_QUOTED_PATH_RE = re.compile(
    r"""(?P<quote>["'])(?:file://|[A-Za-z]:[\\/]|\\\\[^\\/\r\n]+\\|/(?:(?!(?P=quote))[^/\r\n])+/)(?:(?!(?P=quote))[^\r\n])*(?P=quote)""",
    re.IGNORECASE,
)
_FILE_OR_UNC_PATH_RE = re.compile(
    r"""(?:\bfile://(?:[A-Za-z]:)?|\\\\[^\\/\s'"<>|,;)}\]]+\\)[^\s'"<>|,;)}\]]+""",
    re.IGNORECASE,
)
_WINDOWS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:(?:\\|/)[^\s'\"<>|,:;)}\]]+")
_POSIX_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9._:/-])/(?:[^\s/'\"<>|,:;)}\]]+/)+[^\s/'\"<>|,:;)}\]]*")
_FALLBACK_SUMMARY = encode_failure("internal_server_error")


def _strip_python_traceback(text: str) -> str:
    if not _TRACEBACK_HEADER_RE.search(text) and not _STACK_FRAME_RE.search(text):
        return text

    matches = list(_TRACEBACK_HEADER_RE.finditer(text))
    segment = text[matches[-1].end() :] if matches else text

    kept: list[str] = []
    in_frames = bool(matches)
    for line in segment.splitlines():
        if _TRACEBACK_HEADER_RE.match(line) or _CHAIN_SEPARATOR_RE.match(line) or _STACK_FRAME_RE.match(line):
            in_frames = True
            continue
        if in_frames:
            if not line.strip() or line[0].isspace():
                continue
            in_frames = False
        kept.append(line)

    return "\n".join(kept).strip()


def _redact_host_paths(text: str) -> str:
    cleaned = _QUOTED_PATH_RE.sub(r"\g<quote><path>\g<quote>", text)
    cleaned = _FILE_OR_UNC_PATH_RE.sub("<path>", cleaned)
    cleaned = _WINDOWS_PATH_RE.sub("<path>", cleaned)
    return _POSIX_ABS_PATH_RE.sub("<path>", cleaned)


def _sanitize_diagnostic_fragment(value: object) -> str:
    rendered = str(value)
    if not rendered:
        return ""
    stripped = _strip_python_traceback(rendered)
    redacted = redact_diagnostic_text(stripped)
    return _redact_host_paths(redacted).strip()


def sanitize_grid_error_message(raw_error: str | None) -> str | None:
    """将宫格失败信息清洗为可对外返回的安全摘要或结构化失败编码。"""
    if not raw_error:
        return raw_error
    if (problem := decode_generation_problem(raw_error)) is not None:
        detail = _sanitize_diagnostic_fragment(problem.detail) or problem.code
        params = sanitize_diagnostic_payload(problem.params, redact_text=_sanitize_diagnostic_fragment)
        return encode_generation_problem(problem.model_copy(update={"detail": detail, "params": params}))
    if (parsed := parse_failure(raw_error)) is not None:
        code, params = parsed
        sanitized_params: dict[str, Any] = sanitize_diagnostic_payload(
            params, redact_text=_sanitize_diagnostic_fragment
        )
        return encode_failure(code, **sanitized_params)
    return _sanitize_diagnostic_fragment(raw_error) or _FALLBACK_SUMMARY


def encode_grid_task_failure(exc: Exception) -> str:
    """将宫格任务执行异常编码为不含堆栈、宿主机路径与凭据的持久化失败原因。"""
    encoded = encode_task_failure_message(exc)
    return sanitize_grid_error_message(encoded) or _FALLBACK_SUMMARY


def present_grid_for_agent(grid: GridGeneration) -> dict[str, Any]:
    item = grid.to_dict()
    raw_error = item.get("error_message")
    if isinstance(raw_error, str) and raw_error:
        item["error_message"] = problem_from_task_failure(sanitize_grid_error_message(raw_error)).detail
    return item


def present_grid_for_rest(grid: GridGeneration, translate: Callable[..., str], names: DisplayNames) -> dict[str, Any]:
    item = grid.to_dict()
    raw_error = item.get("error_message")
    if isinstance(raw_error, str) and raw_error:
        sanitized = sanitize_grid_error_message(raw_error)
        if problem := decode_generation_problem(sanitized):
            translated = render_message(problem.code, problem.params, translate, names)
            item["error_message"] = problem.detail if translated == problem.code else translated
        else:
            item["error_message"] = render_failure(sanitized, translate, names)
    return item
