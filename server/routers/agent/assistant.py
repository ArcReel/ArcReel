"""Assistant session APIs."""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from lib import PROJECT_ROOT
from lib.agent.permissions import (
    ApprovalDecision,
    InvalidPermissionModeError,
    PermissionModeUnsupportedError,
)
from lib.agent.protocols import AgentSourceKind, WireProtocol
from lib.agent.session_config import (
    CrossEngineSwitchUnsupportedError,
    InvalidAgentConnectionSelectionError,
    InvalidAgentReasoningEffortError,
    MissingAgentConnectionError,
    UnsupportedAgentReasoningEffortError,
)
from lib.infra.api_errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    UnprocessableError,
)
from lib.infra.logging_utils import redact_diagnostic_text
from server.agent_runtime.driver import ApprovalResolution, CapabilityUnsupportedError, EngineAccountMismatchError
from server.agent_runtime.failure_observation import build_startup_failure_observation
from server.agent_runtime.models import SessionMeta, WithdrawalIntent
from server.agent_runtime.service import (
    AssistantService,
    InterruptSettleTimeoutError,
    PendingQuestionError,
    QueuedMessagesPendingError,
    RewriteAnchorError,
    RewriteUnavailableError,
    SessionSupersededError,
)
from server.agent_runtime.session_branch import SessionBranchError
from server.agent_runtime.session_manager import (
    AgentStartupError,
    QueuedMessageNotFoundError,
    QueuedMessageWithdrawalPendingError,
    SessionArchivedError,
    SessionBusyError,
    SessionCapacityError,
    SessionConfigSwitchError,
    SessionTranscriptTransferError,
    UnrecordedMessageError,
)
from server.http.auth import reject_embedded_agent
from server.http.i18n import Translator, get_locale
from server.routers.agent.agent_config import raise_unsupported_agent_effort

logger = logging.getLogger(__name__)


def _capability_unsupported(exc: CapabilityUnsupportedError) -> UnprocessableError:
    """按能力给出具体的产品文案；未登记的能力退回通用文案，不向用户展示内部标识。"""
    if exc.capability in _CAPABILITY_ERROR_KEYS:
        return UnprocessableError(f"agent_capability_unsupported_{exc.capability}", engine=exc.engine_kind)
    return UnprocessableError("agent_capability_unsupported", engine=exc.engine_kind)


_CAPABILITY_ERROR_KEYS = frozenset({"cold_resume", "native_fork", "queue_withdrawal", "interrupt"})


def _account_conflict(exc: EngineAccountMismatchError) -> ConflictError:
    if exc.actual_account_ref is None:
        return ConflictError("agent_session_account_unverified")
    return ConflictError("agent_session_account_changed")


router = APIRouter(dependencies=[Depends(reject_embedded_agent)])

assistant_service = AssistantService(project_root=PROJECT_ROOT)

MAX_IMAGE_SOURCE_BYTES = 5 * 1024 * 1024
MAX_RESIZED_IMAGE_SOURCE_BYTES = 3 * 1024 * 1024 // 2
MAX_IMAGE_BASE64_CHARS = 4 * ((MAX_IMAGE_SOURCE_BYTES + 2) // 3)
MAX_RESIZED_IMAGE_BASE64_CHARS = 4 * ((MAX_RESIZED_IMAGE_SOURCE_BYTES + 2) // 3)
MAX_IMAGES_PER_REQUEST = 5
MAX_IMAGES_TOTAL_BASE64_CHARS = MAX_IMAGES_PER_REQUEST * MAX_RESIZED_IMAGE_BASE64_CHARS


def get_assistant_service() -> AssistantService:
    return assistant_service


def agent_startup_failure_detail(
    exc: AgentStartupError,
    *,
    project_name: str,
    session_id: str | None,
    title: str,
) -> dict:
    original = exc.__cause__ or exc
    failure = exc.failure_observation or build_startup_failure_observation(
        original,
        project_name=project_name,
        session_id=session_id,
        sdk_stderr=exc.sdk_stderr,
    )
    return {"code": "agent_startup_failed", "message": title, "failure": failure}


async def _validate_session_ownership(
    service: AssistantService, session_id: str, project_name: str, _t: Callable[..., str]
) -> SessionMeta:
    session = await service.get_session(session_id)
    if session is None or session.project_name != project_name:
        raise HTTPException(status_code=404, detail=_t("session_not_found", session_id=session_id))
    return session


async def _assistant_service_for_stream(
    project_name: str,
    session_id: str,
    _t: Translator,
) -> tuple[AssistantService, SessionMeta]:
    service = get_assistant_service()
    meta = await _validate_session_ownership(service, session_id, project_name, _t)
    return service, meta


class ImageAttachment(BaseModel):
    data: str = Field(max_length=MAX_IMAGE_BASE64_CHARS)
    media_type: str

    @field_validator("data", mode="before")
    @classmethod
    def validate_data_size(cls, value: object) -> object:
        if isinstance(value, str) and len(value) > MAX_IMAGE_BASE64_CHARS:
            raise PydanticCustomError(
                "assistant_image_too_large", "assistant image exceeds the base64 character budget"
            )
        return value


class ImageRequest(BaseModel):
    images: list[ImageAttachment] = Field(default_factory=list, max_length=MAX_IMAGES_PER_REQUEST)

    @model_validator(mode="before")
    @classmethod
    def validate_total_image_size(cls, value: object) -> object:
        images = value.get("images", []) if isinstance(value, dict) else []
        total_chars = sum(
            len(image.get("data", ""))
            for image in images
            if isinstance(image, dict) and isinstance(image.get("data", ""), str)
        )
        if total_chars > MAX_IMAGES_TOTAL_BASE64_CHARS:
            raise PydanticCustomError(
                "assistant_images_total_too_large",
                "assistant images exceed the total base64 character budget",
            )
        return value


class SendRequest(ImageRequest):
    content: str = ""
    session_id: str | None = None
    client_key: str | None = Field(default=None, max_length=128)
    source_kind: AgentSourceKind | None = None
    connection_id: int | None = None
    provider_id: str | None = Field(default=None, max_length=128)
    wire_protocol: WireProtocol | None = None
    engine_kind: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)
    reasoning_effort: str | None = Field(default=None, max_length=32)
    permission_mode: str | None = Field(default=None, max_length=32)


class UpdateSessionConfigRequest(BaseModel):
    source_kind: AgentSourceKind | None = None
    connection_id: int | None = None
    provider_id: str | None = Field(default=None, max_length=128)
    wire_protocol: WireProtocol | None = None
    engine_kind: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)
    reasoning_effort: str | None = Field(default=None, max_length=32)
    permission_mode: str | None = Field(default=None, max_length=32)


class RewriteRequest(ImageRequest):
    anchor_entry_uuid: str = Field(min_length=1, max_length=256)
    content: str = ""
    client_key: str | None = Field(default=None, max_length=128)


class BranchFromSummaryRequest(ImageRequest):
    anchor_entry_uuid: str | None = Field(default=None, max_length=256)
    content: str = ""
    client_key: str | None = Field(default=None, max_length=128)


class AnswerQuestionRequest(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)


class RespondApprovalRequest(BaseModel):
    decision: ApprovalDecision
    feedback: str | None = Field(default=None, max_length=2000)


@router.post("/sessions/send")
async def send_message(
    project_name: str,
    req: SendRequest,
    request: Request,
    _t: Translator,
):
    try:
        service = get_assistant_service()
        kwargs: dict = {
            "session_id": req.session_id,
            "images": req.images,
            "locale": get_locale(request),
            "client_key": req.client_key,
        }
        if "source_kind" in req.model_fields_set:
            kwargs["source_kind_provided"] = True
            kwargs["source_kind"] = req.source_kind
        if "connection_id" in req.model_fields_set:
            kwargs["connection_id_provided"] = True
            kwargs["connection_id"] = req.connection_id
        if "provider_id" in req.model_fields_set:
            kwargs["provider_id_provided"] = True
            kwargs["provider_id"] = req.provider_id
        if "wire_protocol" in req.model_fields_set:
            kwargs["wire_protocol_provided"] = True
            kwargs["wire_protocol"] = req.wire_protocol
        if "engine_kind" in req.model_fields_set:
            kwargs["engine_kind_provided"] = True
            kwargs["engine_kind"] = req.engine_kind
        if "model" in req.model_fields_set:
            kwargs["model_provided"] = True
            kwargs["model"] = req.model
        if "reasoning_effort" in req.model_fields_set:
            kwargs["reasoning_effort_provided"] = True
            kwargs["reasoning_effort"] = req.reasoning_effort
        if "permission_mode" in req.model_fields_set:
            kwargs["permission_mode_provided"] = True
            kwargs["permission_mode"] = req.permission_mode
        return await service.send_or_create(project_name, req.content, **kwargs)
    except SessionArchivedError as exc:
        raise ConflictError("agent_session_archived_readonly") from exc
    except SessionBusyError as exc:
        raise ConflictError("agent_session_busy_credential_rotated") from exc
    except MissingAgentConnectionError as exc:
        raise ConflictError("agent_session_connection_deleted") from exc
    except EngineAccountMismatchError as exc:
        raise _account_conflict(exc) from exc
    except InvalidPermissionModeError as exc:
        raise UnprocessableError("agent_permission_mode_invalid", value=exc.value) from exc
    except PermissionModeUnsupportedError as exc:
        raise UnprocessableError("agent_permission_mode_unsupported", mode=exc.requested) from exc
    except CapabilityUnsupportedError as exc:
        raise _capability_unsupported(exc) from exc
    except InvalidAgentConnectionSelectionError as exc:
        raise UnprocessableError("request_invalid") from exc
    except InvalidAgentReasoningEffortError as exc:
        raise UnprocessableError("reasoning_effort_invalid", value=exc.value) from exc
    except UnsupportedAgentReasoningEffortError as exc:
        raise_unsupported_agent_effort(exc)
    except CrossEngineSwitchUnsupportedError as exc:
        raise UnprocessableError("agent_cross_engine_switch_unsupported") from exc
    except SessionSupersededError as exc:
        raise ConflictError("session_already_superseded") from exc
    except UnrecordedMessageError as exc:
        raise ConflictError("message_accepted_but_unrecorded") from exc
    except SessionCapacityError as exc:
        raise ServiceUnavailableError("session_capacity_exceeded") from exc
    except FileNotFoundError as exc:
        raise NotFoundError("session_or_project_not_found") from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=_t("sdk_session_timeout")) from exc
    except ValueError as exc:
        logger.warning("会话发送请求非法: %s", exc)
        raise BadRequestError("request_invalid") from exc
    except AgentStartupError as exc:
        raise HTTPException(
            status_code=502,
            detail=agent_startup_failure_detail(
                exc,
                project_name=project_name,
                session_id=req.session_id,
                title=_t("agent_startup_failed_title"),
            ),
        ) from exc
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.patch("/sessions/{session_id}/config")
async def update_session_config(
    project_name: str,
    session_id: str,
    req: UpdateSessionConfigRequest,
    request: Request,
    _t: Translator,
):
    try:
        service = get_assistant_service()
        return await service.update_session_config(
            project_name,
            session_id,
            source_kind_provided="source_kind" in req.model_fields_set,
            source_kind=req.source_kind,
            connection_id_provided="connection_id" in req.model_fields_set,
            connection_id=req.connection_id,
            provider_id_provided="provider_id" in req.model_fields_set,
            provider_id=req.provider_id,
            wire_protocol_provided="wire_protocol" in req.model_fields_set,
            wire_protocol=req.wire_protocol,
            engine_kind_provided="engine_kind" in req.model_fields_set,
            engine_kind=req.engine_kind,
            model_provided="model" in req.model_fields_set,
            model=req.model,
            reasoning_effort_provided="reasoning_effort" in req.model_fields_set,
            reasoning_effort=req.reasoning_effort,
            permission_mode_provided="permission_mode" in req.model_fields_set,
            permission_mode=req.permission_mode,
            locale=get_locale(request),
        )
    except SessionArchivedError as exc:
        raise ConflictError("agent_session_archived_readonly") from exc
    except SessionBusyError as exc:
        raise ConflictError("agent_session_busy_switch_blocked") from exc
    except MissingAgentConnectionError as exc:
        raise NotFoundError("agent_connection_not_found") from exc
    except EngineAccountMismatchError as exc:
        raise _account_conflict(exc) from exc
    except CrossEngineSwitchUnsupportedError as exc:
        raise UnprocessableError("agent_cross_engine_switch_unsupported") from exc
    except InvalidPermissionModeError as exc:
        raise UnprocessableError("agent_permission_mode_invalid", value=exc.value) from exc
    except PermissionModeUnsupportedError as exc:
        raise UnprocessableError("agent_permission_mode_unsupported", mode=exc.requested) from exc
    except CapabilityUnsupportedError as exc:
        raise _capability_unsupported(exc) from exc
    except InvalidAgentConnectionSelectionError as exc:
        raise BadRequestError("request_invalid") from exc
    except InvalidAgentReasoningEffortError as exc:
        raise UnprocessableError("reasoning_effort_invalid", value=exc.value) from exc
    except UnsupportedAgentReasoningEffortError as exc:
        raise_unsupported_agent_effort(exc)
    except SessionSupersededError as exc:
        raise ConflictError("session_already_superseded") from exc
    except SessionCapacityError as exc:
        raise ServiceUnavailableError("session_capacity_exceeded") from exc
    except FileNotFoundError as exc:
        raise NotFoundError("session_not_found", session_id=session_id) from exc
    except SessionTranscriptTransferError as exc:
        raise ConflictError("agent_session_history_transfer_unavailable") from exc
    except SessionConfigSwitchError as exc:
        code = "agent_session_config_switch_failed"
        raise HTTPException(
            status_code=502,
            detail={"code": code, "message": _t(code), "raw_detail": redact_diagnostic_text(exc) or None},
        ) from exc
    except AgentStartupError as exc:
        raise HTTPException(
            status_code=502,
            detail=agent_startup_failure_detail(
                exc,
                project_name=project_name,
                session_id=session_id,
                title=_t("agent_startup_failed_title"),
            ),
        ) from exc
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.post("/sessions/{session_id}/rewrite")
async def rewrite_message(
    project_name: str,
    session_id: str,
    req: RewriteRequest,
    request: Request,
    _t: Translator,
):
    try:
        service = get_assistant_service()
        return await service.rewrite_message(
            project_name,
            session_id,
            anchor_entry_uuid=req.anchor_entry_uuid,
            content=req.content,
            images=req.images,
            locale=get_locale(request),
            client_key=req.client_key,
        )
    except SessionArchivedError as exc:
        raise ConflictError("agent_session_archived_readonly") from exc
    except SessionBusyError as exc:
        raise ConflictError("agent_session_busy_credential_rotated") from exc
    except MissingAgentConnectionError as exc:
        raise ConflictError("agent_session_connection_deleted") from exc
    except EngineAccountMismatchError as exc:
        raise _account_conflict(exc) from exc
    except RewriteAnchorError as exc:
        raise BadRequestError("rewrite_anchor_invalid") from exc
    except PendingQuestionError as exc:
        raise ConflictError("rewrite_blocked_by_question") from exc
    except QueuedMessagesPendingError as exc:
        raise ConflictError("rewrite_blocked_by_queued_messages") from exc
    except SessionSupersededError as exc:
        raise ConflictError("session_already_superseded") from exc
    except CapabilityUnsupportedError as exc:
        raise _capability_unsupported(exc) from exc
    except CrossEngineSwitchUnsupportedError as exc:
        raise UnprocessableError("agent_cross_engine_switch_unsupported") from exc
    except RewriteUnavailableError as exc:
        raise ServiceUnavailableError("rewrite_unavailable") from exc
    except InterruptSettleTimeoutError as exc:
        raise HTTPException(status_code=504, detail=_t("rewrite_interrupt_timeout")) from exc
    except SessionBranchError as exc:
        logger.warning("分支会话建立失败: %s", exc)
        raise HTTPException(status_code=500, detail=_t("rewrite_failed")) from exc
    except SessionCapacityError as exc:
        raise ServiceUnavailableError("session_capacity_exceeded") from exc
    except FileNotFoundError as exc:
        raise NotFoundError("session_or_project_not_found") from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=_t("sdk_session_timeout")) from exc
    except ValueError as exc:
        logger.warning("会话改写请求非法: %s", exc)
        raise BadRequestError("request_invalid") from exc
    except AgentStartupError as exc:
        raise HTTPException(
            status_code=502,
            detail=agent_startup_failure_detail(
                exc,
                project_name=project_name,
                session_id=session_id,
                title=_t("agent_startup_failed_title"),
            ),
        ) from exc
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.post("/sessions/{session_id}/branch-from-summary")
async def branch_from_summary(
    project_name: str,
    session_id: str,
    req: BranchFromSummaryRequest,
    request: Request,
    _t: Translator,
):
    try:
        service = get_assistant_service()
        return await service.branch_session_from_summary(
            project_name,
            session_id,
            content=req.content,
            anchor_entry_uuid=req.anchor_entry_uuid,
            images=req.images,
            locale=get_locale(request),
            client_key=req.client_key,
        )
    except SessionArchivedError as exc:
        raise ConflictError("agent_session_archived_readonly") from exc
    except SessionBusyError as exc:
        raise ConflictError("agent_session_busy_credential_rotated") from exc
    except MissingAgentConnectionError as exc:
        raise ConflictError("agent_session_connection_deleted") from exc
    except EngineAccountMismatchError as exc:
        raise _account_conflict(exc) from exc
    except RewriteAnchorError as exc:
        raise BadRequestError("summary_branch_anchor_invalid") from exc
    except PermissionModeUnsupportedError as exc:
        raise UnprocessableError("agent_permission_mode_unsupported", mode=exc.requested) from exc
    except CapabilityUnsupportedError as exc:
        raise _capability_unsupported(exc) from exc
    except SessionCapacityError as exc:
        raise ServiceUnavailableError("session_capacity_exceeded") from exc
    except FileNotFoundError as exc:
        raise NotFoundError("session_or_project_not_found") from exc
    except ValueError as exc:
        raise BadRequestError("request_invalid") from exc
    except AgentStartupError as exc:
        raise HTTPException(
            status_code=502,
            detail=agent_startup_failure_detail(
                exc,
                project_name=project_name,
                session_id=session_id,
                title=_t("agent_startup_failed_title"),
            ),
        ) from exc
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.get("/sessions")
async def list_sessions(
    project_name: str,
    _t: Translator,
    status: Literal["idle", "running", "completed", "error", "interrupted"] | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
):
    try:
        sessions = await get_assistant_service().list_sessions(
            project_name=project_name, status=status, limit=limit, offset=offset
        )
        return {"sessions": [s.model_dump(mode="json") for s in sessions]}
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.get("/sessions/{session_id}")
async def get_session(project_name: str, session_id: str, _t: Translator):
    try:
        service = get_assistant_service()
        session = await _validate_session_ownership(service, session_id, project_name, _t)
        return session.model_dump(mode="json")
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.delete("/sessions/{session_id}")
async def delete_session(project_name: str, session_id: str, _t: Translator):
    try:
        service = get_assistant_service()
        await _validate_session_ownership(service, session_id, project_name, _t)
        deleted = await service.delete_session(session_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=_t("session_not_found", session_id=session_id))
        return {"success": True}
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.get("/sessions/{session_id}/messages")
async def list_messages(project_name: str, session_id: str, _t: Translator):
    raise HTTPException(status_code=410, detail=_t("interface_offline"))


@router.get("/sessions/{session_id}/snapshot")
async def get_snapshot(project_name: str, session_id: str, _t: Translator):
    raise HTTPException(status_code=410, detail=_t("interface_offline"))


@router.get("/sessions/{session_id}/entries")
async def list_entries(
    project_name: str,
    session_id: str,
    _t: Translator,
    after: int = Query(default=-1, ge=-1),
):
    try:
        service = get_assistant_service()
        meta = await _validate_session_ownership(service, session_id, project_name, _t)
        return await service.list_session_entries(session_id, meta=meta, after_seq=after)
    except HTTPException:
        raise
    except CapabilityUnsupportedError as exc:
        raise _capability_unsupported(exc) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("session_not_found", session_id=session_id) from exc
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.get("/sessions/{session_id}/entries/stream", response_class=EventSourceResponse)
async def stream_entries(
    project_name: str,
    session_id: str,
    request: Request,
    _t: Translator,
    after: int = Query(default=-1, ge=-1),
    deps: tuple[AssistantService, SessionMeta] = Depends(_assistant_service_for_stream),
) -> AsyncIterator[ServerSentEvent]:
    service, meta = deps
    cursor = after
    last_event_id = request.headers.get("last-event-id", "").strip()
    if last_event_id:
        try:
            cursor = int(last_event_id)
        except ValueError:
            logger.debug("忽略无效的 Last-Event-ID: %r，回退到游标 %s", last_event_id, cursor)
    try:
        async for event in service.stream_entry_events(session_id, meta=meta, request=request, after_seq=cursor):
            yield event
    except HTTPException:
        raise
    except AgentStartupError as exc:
        detail = agent_startup_failure_detail(
            exc,
            project_name=project_name,
            session_id=session_id,
            title=_t("agent_startup_failed_title"),
        )
        async for event in service.stream_startup_failure_events(session_id, detail["failure"]):
            yield event
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.post("/sessions/{session_id}/interrupt")
async def interrupt_session(project_name: str, session_id: str, _t: Translator):
    try:
        service = get_assistant_service()
        meta = await _validate_session_ownership(service, session_id, project_name, _t)
        return await service.interrupt_session(session_id, meta=meta)
    except HTTPException:
        raise
    except CapabilityUnsupportedError as exc:
        raise _capability_unsupported(exc) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("session_not_found", session_id=session_id) from exc
    except ValueError as exc:
        logger.warning("会话中断请求非法: %s", exc)
        raise BadRequestError("request_invalid") from exc
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


async def _act_on_queued_message(
    project_name: str, session_id: str, action: Callable[[AssistantService], Awaitable[dict]], _t: Translator
) -> dict:
    try:
        return await action(get_assistant_service())
    except SessionArchivedError as exc:
        raise ConflictError("agent_session_archived_readonly") from exc
    except SessionBusyError as exc:
        raise ConflictError("agent_session_busy_credential_rotated") from exc
    except MissingAgentConnectionError as exc:
        raise ConflictError("agent_session_connection_deleted") from exc
    except EngineAccountMismatchError as exc:
        raise _account_conflict(exc) from exc
    except CrossEngineSwitchUnsupportedError as exc:
        raise UnprocessableError("agent_cross_engine_switch_unsupported") from exc
    except QueuedMessageNotFoundError as exc:
        raise NotFoundError("queued_message_not_found") from exc
    except QueuedMessageWithdrawalPendingError as exc:
        raise ConflictError("queued_message_withdrawal_pending") from exc
    except CapabilityUnsupportedError as exc:
        raise _capability_unsupported(exc) from exc
    except SessionCapacityError as exc:
        raise ServiceUnavailableError("session_capacity_exceeded") from exc
    except FileNotFoundError as exc:
        raise NotFoundError("session_not_found", session_id=session_id) from exc
    except AgentStartupError as exc:
        raise HTTPException(
            status_code=502,
            detail=agent_startup_failure_detail(
                exc,
                project_name=project_name,
                session_id=session_id,
                title=_t("agent_startup_failed_title"),
            ),
        ) from exc
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


async def _withdraw_queued_message(
    project_name: str, session_id: str, message_id: str, intent: WithdrawalIntent, _t: Translator
) -> dict:
    return await _act_on_queued_message(
        project_name,
        session_id,
        lambda service: service.withdraw_queued_message(project_name, session_id, message_id, intent=intent),
        _t,
    )


@router.post("/sessions/{session_id}/queued-messages/{message_id}/edit")
async def edit_queued_message(project_name: str, session_id: str, message_id: str, _t: Translator):
    return await _withdraw_queued_message(project_name, session_id, message_id, "edit", _t)


@router.delete("/sessions/{session_id}/queued-messages/{message_id}")
async def delete_queued_message(project_name: str, session_id: str, message_id: str, _t: Translator):
    return await _withdraw_queued_message(project_name, session_id, message_id, "delete", _t)


@router.post("/sessions/{session_id}/queued-messages/{message_id}/resend")
async def resend_queued_message(project_name: str, session_id: str, message_id: str, request: Request, _t: Translator):
    return await _act_on_queued_message(
        project_name,
        session_id,
        lambda service: service.resend_queued_message(project_name, session_id, message_id, locale=get_locale(request)),
        _t,
    )


@router.post("/sessions/{session_id}/queued-messages/{message_id}/send-now")
async def send_queued_message_now(project_name: str, session_id: str, message_id: str, _t: Translator):
    return await _act_on_queued_message(
        project_name,
        session_id,
        lambda service: service.send_queued_message_now(project_name, session_id, message_id),
        _t,
    )


@router.post("/sessions/{session_id}/questions/{question_id}/answer")
async def answer_question(
    project_name: str,
    session_id: str,
    question_id: str,
    req: AnswerQuestionRequest,
    _t: Translator,
):
    if not req.answers:
        raise HTTPException(status_code=400, detail=_t("answers_required"))
    try:
        service = get_assistant_service()
        meta = await _validate_session_ownership(service, session_id, project_name, _t)
        return await service.answer_user_question(
            session_id=session_id,
            question_id=question_id,
            answers=req.answers,
            meta=meta,
        )
    except HTTPException:
        raise
    except CapabilityUnsupportedError as exc:
        raise _capability_unsupported(exc) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("session_not_found", session_id=session_id) from exc
    except ValueError as exc:
        logger.warning("会话回答请求非法: %s", exc)
        raise BadRequestError("session_question_unavailable") from exc
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.post("/sessions/{session_id}/approvals/{approval_id}/respond")
async def respond_approval(
    project_name: str,
    session_id: str,
    approval_id: str,
    req: RespondApprovalRequest,
    _t: Translator,
):
    try:
        service = get_assistant_service()
        meta = await _validate_session_ownership(service, session_id, project_name, _t)
        return await service.respond_approval(
            session_id=session_id,
            approval_id=approval_id,
            resolution=ApprovalResolution(decision=req.decision, feedback=req.feedback),
            meta=meta,
        )
    except HTTPException:
        raise
    except CapabilityUnsupportedError as exc:
        raise _capability_unsupported(exc) from exc
    except FileNotFoundError as exc:
        raise NotFoundError("session_not_found", session_id=session_id) from exc
    except ValueError as exc:
        raise BadRequestError("request_invalid") from exc
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.get("/sessions/{session_id}/stream")
async def stream_events(project_name: str, session_id: str, _t: Translator):
    raise HTTPException(status_code=410, detail=_t("interface_offline"))


@router.get("/skills")
async def list_skills(project_name: str, _t: Translator):
    try:
        skills = get_assistant_service().list_available_skills(project_name=project_name)
        return {"skills": skills}
    except FileNotFoundError as exc:
        raise NotFoundError("project_not_found", name=project_name) from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc
