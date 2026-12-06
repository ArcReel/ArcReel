"""把一个 ``ToolOutcome`` 编码成两宿主共用的结果信封。

结构化结果只有一份：成功为 ``{domain_key: 值}``（声明带 ``projection`` 时由它给出），失败为
``{"problem": {code, detail, action?, params?}}``。
文本块为「摘要（如有）+ 这份结构化结果的 JSON」；内嵌宿主把文本块写进 content，远程宿主和声明了输出模型的内嵌工具另把
结构化结果写进 ``structuredContent``。声明带 ``images`` 时，图片作为 MCP 图片内容块排在文本块之后，
两宿主相同。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, is_dataclass
from typing import Any

from lib.infra.logging_utils import redact_url_credentials
from lib.project.project_migration_failure import MIGRATION_FAILURE_CODE
from server.agent_toolset.declaration import AgentToolDeclaration, ToolDeclaration, ToolImage
from server.tool_runtime import ToolOutcome, ToolProblem


def _redact_urls_deep(value: Any) -> Any:
    """确保 Agent 工具输出（结构化与文本）绝不泄露预签名查询串或公网回源 token。"""
    if isinstance(value, str):
        return redact_url_credentials(value)
    if isinstance(value, dict):
        return {k: _redact_urls_deep(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_urls_deep(item) for item in value]
    return value


_PROBLEM_SUMMARIES: dict[str, str] = {
    MIGRATION_FAILURE_CODE: (
        "❌ 项目数据升级未完成，生成、正式写入与剧本 revision 签发均已关闭。"
        "请按 problem 明细修复后调用 retry_project_migration。"
    ),
}


def json_value(value: Any) -> Any:
    """把 typed 领域值投影成 JSON 安全值。"""
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return {key: json_value(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [json_value(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class ToolEnvelope:
    structured: dict[str, Any]
    texts: tuple[str, ...]
    is_error: bool
    images: tuple[ToolImage, ...] = ()


def problem_summary(problem: ToolProblem) -> str | None:
    return _PROBLEM_SUMMARIES.get(problem.code)


def encode_outcome(declaration: AgentToolDeclaration, outcome: ToolOutcome[Any]) -> ToolEnvelope:
    images: tuple[ToolImage, ...] = ()
    if outcome.problem is not None:
        structured = {"problem": outcome.problem.model_dump(mode="json")}
        summary = problem_summary(outcome.problem)
        is_error = True
    else:
        value = outcome.value
        scoped = declaration if isinstance(declaration, ToolDeclaration) else None
        structured = (
            scoped.projection(value)
            if scoped is not None and scoped.projection is not None
            else {declaration.domain_key: json_value(value)}
        )
        summary = declaration.summary(value) if declaration.summary is not None else None
        is_error = scoped.is_error(value) if scoped is not None and scoped.is_error is not None else False
        if scoped is not None and scoped.images is not None:
            images = tuple(scoped.images(value))
    structured = _redact_urls_deep(structured)
    if summary is not None:
        summary = redact_url_credentials(summary)
    encoded = json.dumps(structured, ensure_ascii=False)
    return ToolEnvelope(
        structured=structured,
        texts=(summary, encoded) if summary else (encoded,),
        is_error=is_error,
        images=images,
    )


__all__ = ["ToolEnvelope", "encode_outcome", "json_value", "problem_summary"]
