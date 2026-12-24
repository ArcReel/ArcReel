"""从异常类型和已有错误码提取生成诊断信息，不解析错误文案。"""

import json
from contextlib import suppress

import httpx2

from lib.backends.http_status_errors import (
    ArtifactDownloadError,
    InvalidProviderResponseError,
    ProviderRejectedError,
    ProviderResponseError,
    ProviderTaskFailedError,
)
from lib.billing.call_failure import CONTENT_POLICY_PROVIDER_CODES
from lib.custom_provider.comfyui.failures import ComfyuiError
from lib.generation.task_failure import (
    CAPABILITY_FAILURE_CODES,
    FAILURE_CODE_KEYS,
    GENERATION_INPUT_FAILURE_CODES,
    REFERENCE_PROJECTION_FAILURE_CODES,
    VIDEO_REQUEST_FACTS_FAILURE_CODES,
    parse_failure,
)
from lib.telemetry.client import FailureFacts
from lib.telemetry.normalize import (
    classify_transport_error,
    exception_chain,
    exception_http_status,
    normalize_error_type,
)

_PREFLIGHT = (
    CAPABILITY_FAILURE_CODES
    | GENERATION_INPUT_FAILURE_CODES
    | REFERENCE_PROJECTION_FAILURE_CODES
    | VIDEO_REQUEST_FACTS_FAILURE_CODES
)
_STAGES = {
    "artifact_download_failed": "download",
    "comfyui_upload_failed": "upload",
    "comfyui_node_errors": "submit",
    "comfyui_execution_error": "execution",
    "comfyui_interrupted": "execution",
    "comfyui_job_lost": "poll",
    "comfyui_output_missing": "parse",
    "comfyui_output_type_mismatch": "parse",
    "comfyui_output_container_mismatch": "parse",
    "invalid_response": "parse",
    "provider_task_failed": "poll",
    "submit_ambiguous": "submit",
    "submit_gateway_ambiguous": "submit",
    "resume_expired_detail": "poll",
    "declarative_response_extract_failed": "parse",
    "image_output_missing": "parse",
}
_HTTP_CATEGORIES = {
    400: "invalid_request",
    401: "authentication",
    402: "payment_required",
    403: "permission",
    408: "timeout",
    422: "invalid_request",
    429: "rate_limited",
    504: "timeout",
}


def _provider_failure_code(exc: BaseException) -> str | None:
    # 只复用记账层的策略码白名单。记账结果本身还包含原文、参数和任意领域码。
    code = exc.provider_code if isinstance(exc, ProviderResponseError) else getattr(exc, "code", None)
    if not isinstance(code, str):
        return None
    code = code.lower()
    if code in CONTENT_POLICY_PROVIDER_CODES or code == "content_policy":
        return "content_policy"
    if code in {"insufficient_quota", "quota_exceeded", "insufficient_balance"}:
        return "quota_exceeded"
    if code in {"invalid_parameter", "invalid_argument", "invalid_request_error", "invalid_param"}:
        return "invalid_parameter"
    if code in {"rate_limit_exceeded", "rate_limited"}:
        return "rate_limited"
    return None


def observe_failure(
    exc: BaseException | None,
    *,
    message: str | None = None,
    submitted: bool = False,
    hint: FailureFacts | None = None,
    problem_code: str | None = None,
) -> FailureFacts:
    """保留错误现场的协议事实。任务提交后再以落库业务码和作业状态补全。"""
    facts = hint or FailureFacts()
    code, status = facts.failure_code, facts.http_status
    node, exception = facts.node_type, facts.exception_type
    category = facts.failure_category
    stage = facts.failure_stage
    if exc is not None:
        with suppress(Exception):
            chain = list(exception_chain(exc))
            status = next((s for e in chain if (s := exception_http_status(e)) is not None), None)
            provider = next((c for e in chain if (c := _provider_failure_code(e))), None)
            transport = classify_transport_error(exc)
            if provider:
                category = provider
            elif transport in ("timeout", "network_error"):
                category = transport
            if any(isinstance(e, ArtifactDownloadError) for e in chain):
                code = "artifact_download_failed"
            elif any(isinstance(e, ProviderTaskFailedError) for e in chain):
                code = provider or "provider_task_failed"
                stage = "poll"
            elif any(isinstance(e, ProviderRejectedError) for e in chain):
                code = "provider_rejected"
            elif reason := transport or provider:
                code = reason
                stage = "poll" if submitted else "submit"
            elif any(
                isinstance(e, InvalidProviderResponseError | json.JSONDecodeError | httpx2.DecodingError) for e in chain
            ):
                code = "invalid_response"
            if comfy := next((e for e in chain if isinstance(e, ComfyuiError)), None):
                if comfy.code in FAILURE_CODE_KEYS and code != "artifact_download_failed":
                    code = comfy.code
                node = normalize_error_type(comfy.node_type)
                exception = normalize_error_type(comfy.exception_type)

    if parsed := parse_failure(message):
        code, params = parsed
        raw = params.get("status")
        if code == "provider_rejected" and status is None and type(raw) is int and 100 <= raw <= 599:
            status = raw
    elif problem_code:
        code = problem_code

    stage = _STAGES.get(code, stage)
    if code in _PREFLIGHT or code.endswith("_default_model_not_set"):
        stage, category = "preflight", "invalid_input"
    elif code == "provider_rejected":
        stage = "poll" if submitted else "submit"
    elif submitted and stage == "submit" and code not in _STAGES:
        stage = "poll"
    if code == "comfyui_node_errors":
        category = "invalid_workflow"
    elif exception and exception.rsplit(".", 1)[-1] in ("OutOfMemoryError", "CUDAOutOfMemoryError"):
        category = "out_of_memory"
    elif category == "unknown" and status is not None:
        category = _HTTP_CATEGORIES.get(status, "upstream_error" if status >= 500 else "unknown")
    return FailureFacts(code, stage, category, status, node, exception)
