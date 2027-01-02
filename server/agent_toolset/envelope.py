"""把一个 ``ToolOutcome`` 编码成两宿主共用的结果信封。

结构化结果只有一份：成功为 ``{domain_key: 值}``（声明带 ``projection`` 时由它给出），失败为
``{"problem": {code, detail, action?, params?}}``。
文本块为「摘要（如有）+ 这份结构化结果的 JSON」；内嵌宿主把文本块写进 content，远程宿主和声明了输出模型的内嵌工具另把
结构化结果写进 ``structuredContent``。两宿主都把图片和音频排在文本块之后。
"""

import json
from dataclasses import dataclass
from typing import Any

from lib.infra.logging_utils import redact_url_credentials
from lib.project.project_migration_failure import MIGRATION_FAILURE_CODE
from server.agent_toolset.declaration import (
    AgentToolDeclaration,
    ToolAudio,
    ToolDeclaration,
    ToolImage,
    validation_error_detail,
)
from server.services.runtime import ToolOutcome, ToolProblem, json_value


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


@dataclass(frozen=True, slots=True)
class ToolEnvelope:
    structured: dict[str, Any]
    texts: tuple[str, ...]
    is_error: bool
    images: tuple[ToolImage, ...] = ()
    audio: tuple[ToolAudio, ...] = ()
    error_code: str | None = None
    error_detail: str | None = None


def problem_summary(problem: ToolProblem) -> str | None:
    return _PROBLEM_SUMMARIES.get(problem.code)


def encode_outcome(declaration: AgentToolDeclaration, outcome: ToolOutcome[Any]) -> ToolEnvelope:
    images: tuple[ToolImage, ...] = ()
    audio: tuple[ToolAudio, ...] = ()
    error_code = None
    error_detail = None
    if outcome.problem is not None:
        structured = {"problem": outcome.problem.model_dump(mode="json")}
        summary = problem_summary(outcome.problem)
        is_error = True
        error_code = outcome.problem.code
        error_detail = validation_error_detail(declaration.request_model, outcome.problem)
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
        if is_error:
            error_code = (
                scoped.error_code(value) if scoped is not None and scoped.error_code is not None else None
            ) or "tool_error"
        if scoped is not None and scoped.images is not None:
            images = tuple(scoped.images(value))
        if scoped is not None and scoped.audio is not None:
            audio = tuple(scoped.audio(value))
    structured = _redact_urls_deep(structured)
    if summary is not None:
        summary = redact_url_credentials(summary)
    encoded = json.dumps(structured, ensure_ascii=False)
    return ToolEnvelope(
        structured=structured,
        texts=(summary, encoded) if summary else (encoded,),
        is_error=is_error,
        error_code=error_code,
        error_detail=error_detail,
        images=images,
        audio=audio,
    )


__all__ = ["ToolEnvelope", "encode_outcome", "json_value", "problem_summary"]
