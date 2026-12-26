"""从异常类型和已有错误码提取生成诊断信息，不解析错误文案。"""

import errno
import json
from collections.abc import Sequence
from contextlib import suppress

import httpx2

from lib.backends.http_status_errors import (
    ArtifactDownloadError,
    InvalidProviderResponseError,
    PollTimeoutError,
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
from lib.telemetry.client import FailureFacts, FaultOrigin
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
    "poll_timeout": "poll",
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


_CONTENT_POLICY_CODES = CONTENT_POLICY_PROVIDER_CODES | {
    "content_policy",
    "datainspectionfailed",
    "inputvideosensitivecontentdetected",
    "outputvideosensitivecontentdetected",
    "inputimagesensitivecontentdetected",
    "outputimagesensitivecontentdetected",
    "inputtextsensitivecontentdetected",
    "sensitivecontentdetected",
    "moderationblocked",
    "safety",
    "rai_filtered",
}
_QUOTA_CODES = {
    "insufficient_quota",
    "quota_exceeded",
    "insufficient_balance",
    "accountoverdueerror",
    "arrearage",
}
_INVALID_PARAM_CODES = {
    "invalid_parameter",
    "invalidparameter",
    "invalid_argument",
    "invalid_request_error",
    "invalid_param",
    "badrequest",
    "bad_request",
}
_RATE_LIMIT_CODES = {
    "rate_limit_exceeded",
    "rate_limited",
    "ratelimitexceeded",
    "resource_exhausted",
    "throttling",
    "throttling.ratequota",
    "throttling.allocationquota",
    "serveroverloaded",
}
_AUTH_CODES = {
    "authentication_error",
    "invalid_api_key",
    "unauthorized",
    "unauthenticated",
}
_PERMISSION_CODES = {
    "permission_denied",
    "forbidden",
    "accessdenied",
}


def _provider_failure_code(exc: BaseException) -> str | None:
    code = exc.provider_code if isinstance(exc, ProviderResponseError) else getattr(exc, "code", None)
    if not isinstance(code, str):
        return None
    normalized = code.strip().lower()
    if normalized in _CONTENT_POLICY_CODES:
        return "content_policy"
    if normalized in _QUOTA_CODES:
        return "quota_exceeded"
    if normalized in _INVALID_PARAM_CODES:
        return "invalid_parameter"
    if normalized in _RATE_LIMIT_CODES:
        return "rate_limited"
    if normalized in _AUTH_CODES:
        return "authentication"
    if normalized in _PERMISSION_CODES:
        return "permission"
    return None


_INTERNAL_BUG_MODULES = ("lib.", "server.", "sqlalchemy.")
_LOCAL_FS_ERRNOS = frozenset(
    code
    for name in ("ENOSPC", "EROFS", "EACCES", "EPERM", "ENOENT", "ENOTDIR", "EISDIR", "EDQUOT", "EMFILE", "ENFILE")
    if (code := getattr(errno, name, None)) is not None
)
_UNAMBIGUOUS_STORAGE_ERRNOS = frozenset(
    code for name in ("ENOSPC", "EROFS", "EDQUOT") if (code := getattr(errno, name, None)) is not None
)


def _is_local_storage_error(chain: Sequence[BaseException], *, require_unambiguous: bool = False) -> bool:
    if require_unambiguous:
        return any(isinstance(e, OSError) and e.errno in _UNAMBIGUOUS_STORAGE_ERRNOS for e in chain)
    return any(
        isinstance(e, FileNotFoundError | PermissionError | IsADirectoryError | NotADirectoryError)
        or (isinstance(e, OSError) and e.errno in _LOCAL_FS_ERRNOS)
        for e in chain
    )


def _is_internal_bug_exception(exc: BaseException) -> bool:
    module = type(exc).__module__
    if module == "builtins":
        return getattr(exc, "code", None) is None
    return module.startswith(_INTERNAL_BUG_MODULES)


def _resolve_origin(
    *,
    code: str,
    stage: str,
    category: str,
    status: int | None,
    exc: BaseException | None,
    boundary_matched: bool,
    domain_matched: bool,
) -> FaultOrigin:
    if (
        code.endswith("_default_model_not_set")
        or code.startswith("comfyui_")
        or category
        in {"authentication", "payment_required", "permission", "invalid_workflow", "out_of_memory", "local_storage"}
    ):
        return "user_environment"
    if stage == "preflight":
        return "agent_contract"
    if (
        boundary_matched
        or status is not None
        or code in _STAGES
        or code
        in {
            "provider_rejected",
            "timeout",
            "network_error",
            "content_policy",
            "rate_limited",
            "quota_exceeded",
            "invalid_parameter",
        }
        or category
        in {
            "timeout",
            "network_error",
            "rate_limited",
            "content_policy",
            "quota_exceeded",
            "invalid_parameter",
            "invalid_request",
            "upstream_error",
        }
    ):
        return "upstream_provider"
    if exc is not None and not domain_matched and code == "unknown" and _is_internal_bug_exception(exc):
        return "arcreel_bug"
    return "unknown"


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
    origin: FaultOrigin = facts.failure_origin
    boundary_matched = origin == "upstream_provider"
    if exc is not None:
        with suppress(Exception):
            chain = list(exception_chain(exc))
            status = next((s for e in chain if (s := exception_http_status(e)) is not None), status)
            provider = next((c for e in chain if (c := _provider_failure_code(e))), None)
            poll_timed_out = any(isinstance(e, PollTimeoutError) for e in chain)
            transport = "timeout" if poll_timed_out else classify_transport_error(exc)
            if provider:
                category = provider
                boundary_matched = True
            elif transport in ("timeout", "network_error"):
                category = transport
                boundary_matched = True
            if any(isinstance(e, ArtifactDownloadError) for e in chain):
                code = "artifact_download_failed"
                if _is_local_storage_error(chain):
                    category = "local_storage"
                else:
                    boundary_matched = True
            elif _is_local_storage_error(chain, require_unambiguous=True):
                category = "local_storage"
            elif poll_timed_out:
                code = "poll_timeout"
                stage = "poll"
                category = "timeout"
                boundary_matched = True
            elif any(isinstance(e, ProviderTaskFailedError) for e in chain):
                code = provider or "provider_task_failed"
                stage = "poll"
                boundary_matched = True
            elif any(isinstance(e, ProviderRejectedError) for e in chain):
                code = "provider_rejected"
                boundary_matched = True
            elif reason := transport or provider:
                code = reason
                stage = "poll" if submitted else "submit"
                boundary_matched = True
            elif any(
                isinstance(e, InvalidProviderResponseError | json.JSONDecodeError | httpx2.DecodingError) for e in chain
            ):
                code = "invalid_response"
                boundary_matched = True
            if comfy := next((e for e in chain if isinstance(e, ComfyuiError)), None):
                if comfy.code in FAILURE_CODE_KEYS and code != "artifact_download_failed":
                    code = comfy.code
                node = normalize_error_type(comfy.node_type)
                exception = normalize_error_type(comfy.exception_type)

    parsed = parse_failure(message)
    domain_matched = bool(parsed or problem_code)
    if parsed:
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

    resolved_origin = _resolve_origin(
        code=code,
        stage=stage,
        category=category,
        status=status,
        exc=exc,
        boundary_matched=boundary_matched,
        domain_matched=domain_matched,
    )
    if origin == "arcreel_bug" and resolved_origin == "unknown":
        resolved_origin = "arcreel_bug"
    if resolved_origin == "arcreel_bug" and exc is not None and exception is None:
        exception = normalize_error_type(type(exc).__name__)
    return FailureFacts(code, stage, category, status, node, exception, resolved_origin)
