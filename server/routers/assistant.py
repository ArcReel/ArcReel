"""
Assistant session APIs.
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Literal

logger = logging.getLogger(__name__)

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from lib import PROJECT_ROOT
from lib.agent.session_config import (
    InvalidAgentReasoningEffortError,
    MissingAgentCredentialError,
    UnsupportedAgentReasoningEffortError,
)
from lib.infra.api_errors import (
    BadRequestError,
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    UnprocessableError,
)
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
    SessionBusyError,
    SessionCapacityError,
    SessionConfigSwitchError,
    UnrecordedMessageError,
)
from server.i18n import Translator, get_locale

router = APIRouter()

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
    """把 runtime 启动异常映射为两个 Agent API 共用的结构化错误。"""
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
) -> "SessionMeta":
    """Validate session belongs to the specified project and return it."""
    session = await service.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail=_t("session_not_found", session_id=session_id))
    if session.project_name != project_name:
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
    credential_id: int | None = None
    model: str | None = Field(default=None, max_length=128)
    reasoning_effort: str | None = Field(default=None, max_length=32)


class UpdateSessionConfigRequest(BaseModel):
    credential_id: int | None = None
    model: str | None = Field(default=None, max_length=128)
    reasoning_effort: str | None = Field(default=None, max_length=32)


class RewriteRequest(ImageRequest):
    anchor_entry_uuid: str = Field(min_length=1, max_length=256)
    content: str = ""
    client_key: str | None = Field(default=None, max_length=128)


class AnswerQuestionRequest(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)


def _raise_unsupported_agent_effort(exc: UnsupportedAgentReasoningEffortError) -> None:
    if exc.allowed:
        raise UnprocessableError(
            "agent_reasoning_effort_unsupported_with_allowed",
            model=exc.model,
            effort=exc.effort,
            allowed=", ".join(exc.allowed),
        ) from exc
    raise UnprocessableError(
        "agent_reasoning_effort_unsupported_none",
        model=exc.model,
        effort=exc.effort,
    ) from exc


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
        if "credential_id" in req.model_fields_set:
            kwargs["credential_id_provided"] = True
            kwargs["credential_id"] = req.credential_id
        if "model" in req.model_fields_set:
            kwargs["model_provided"] = True
            kwargs["model"] = req.model
        if "reasoning_effort" in req.model_fields_set:
            kwargs["reasoning_effort_provided"] = True
            kwargs["reasoning_effort"] = req.reasoning_effort
        return await service.send_or_create(project_name, req.content, **kwargs)
    except MissingAgentCredentialError as exc:
        raise ConflictError("agent_session_credential_deleted") from exc
    except InvalidAgentReasoningEffortError as exc:
        raise UnprocessableError("reasoning_effort_invalid", value=exc.value) from exc
    except UnsupportedAgentReasoningEffortError as exc:
        _raise_unsupported_agent_effort(exc)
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
    """空闲串行切换会话的凭证、主对话模型或推理强度，并同步更新新会话默认配置。"""
    try:
        service = get_assistant_service()
        return await service.update_session_config(
            project_name,
            session_id,
            credential_id_provided="credential_id" in req.model_fields_set,
            credential_id=req.credential_id,
            model_provided="model" in req.model_fields_set,
            model=req.model,
            reasoning_effort_provided="reasoning_effort" in req.model_fields_set,
            reasoning_effort=req.reasoning_effort,
            locale=get_locale(request),
        )
    except SessionBusyError as exc:
        raise ConflictError("agent_session_busy_switch_blocked") from exc
    except MissingAgentCredentialError as exc:
        raise NotFoundError("agent_credential_not_found") from exc
    except InvalidAgentReasoningEffortError as exc:
        raise UnprocessableError("reasoning_effort_invalid", value=exc.value) from exc
    except UnsupportedAgentReasoningEffortError as exc:
        _raise_unsupported_agent_effort(exc)
    except SessionSupersededError as exc:
        raise ConflictError("session_already_superseded") from exc
    except SessionCapacityError as exc:
        raise ServiceUnavailableError("session_capacity_exceeded") from exc
    except FileNotFoundError as exc:
        raise NotFoundError("session_not_found", session_id=session_id) from exc
    except SessionConfigSwitchError as exc:
        detail = _t("agent_session_config_switch_failed")
        if str(exc):
            detail = f"{detail} ({exc})"
        raise HTTPException(status_code=502, detail=detail) from exc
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
    """改写会话中某条历史用户消息：分叉出新会话并在其上重跑。

    ``session_id`` 是被改写的原会话；响应里的 ``session_id`` 是承接改写的新会话，
    前端据此整体切换过去。运行中的会话由端点自动中断，调用方不必先停止。
    """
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
    except MissingAgentCredentialError as exc:
        raise ConflictError("agent_session_credential_deleted") from exc
    except RewriteAnchorError as exc:
        raise BadRequestError("rewrite_anchor_invalid") from exc
    except PendingQuestionError as exc:
        raise ConflictError("rewrite_blocked_by_question") from exc
    except QueuedMessagesPendingError as exc:
        raise ConflictError("rewrite_blocked_by_queued_messages") from exc
    except SessionSupersededError as exc:
        raise ConflictError("session_already_superseded") from exc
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
        return {"sessions": [s.model_dump() for s in sessions]}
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
        return session.model_dump()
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
    raise HTTPException(
        status_code=410,
        detail=_t("interface_offline"),
    )


@router.get("/sessions/{session_id}/snapshot")
async def get_snapshot(project_name: str, session_id: str, _t: Translator):
    raise HTTPException(
        status_code=410,
        detail=_t("interface_offline"),
    )


@router.get("/sessions/{session_id}/entries")
async def list_entries(
    project_name: str,
    session_id: str,
    _t: Translator,
    after: int = Query(default=-1, ge=-1),
):
    """冷读会话事件日志（历史回放；``after`` 为 seq 游标）。"""
    try:
        service = get_assistant_service()
        meta = await _validate_session_ownership(service, session_id, project_name, _t)
        return await service.list_session_entries(session_id, meta=meta, after_seq=after)
    except HTTPException:
        raise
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
    """SSE entry 流：事件 id 即 seq。

    游标优先级：前端流式客户端重连携带的 ``Last-Event-ID`` > ``?after=<seq>``
    （冷订阅）。
    """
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
    """排队消息操作（编辑、删除、重新发送、立即发送）共用的错误映射。

    重新发送与对「未发送」消息的立即发送会在 CLI 已退出时重建会话连接，可能遇到容量已满或启动失败。
    """
    try:
        return await action(get_assistant_service())
    except MissingAgentCredentialError as exc:
        raise ConflictError("agent_session_credential_deleted") from exc
    except QueuedMessageNotFoundError as exc:
        raise NotFoundError("queued_message_not_found") from exc
    except QueuedMessageWithdrawalPendingError as exc:
        raise ConflictError("queued_message_withdrawal_pending") from exc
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
    """把一条排队消息退回输入框：撤回成功时响应带回它的内容（``message``）。

    ``outcome`` 为 ``withdrawn`` 时消息已移出排队；为 ``accepted`` 时 Agent 已接收它，消息照常进入对话。
    """
    return await _withdraw_queued_message(project_name, session_id, message_id, "edit", _t)


@router.delete("/sessions/{session_id}/queued-messages/{message_id}")
async def delete_queued_message(project_name: str, session_id: str, message_id: str, _t: Translator):
    """删除一条排队消息：撤回成功即丢弃。响应形状同编辑端点，``message`` 恒为 null。"""
    return await _withdraw_queued_message(project_name, session_id, message_id, "delete", _t)


@router.post("/sessions/{session_id}/queued-messages/{message_id}/resend")
async def resend_queued_message(project_name: str, session_id: str, message_id: str, request: Request, _t: Translator):
    """把一条「未发送」消息重新交给 Agent，会话已中断时先重建连接。响应带回这条排队消息（``queued_message``）。"""
    return await _act_on_queued_message(
        project_name,
        session_id,
        lambda service: service.resend_queued_message(project_name, session_id, message_id, locale=get_locale(request)),
        _t,
    )


@router.post("/sessions/{session_id}/queued-messages/{message_id}/send-now")
async def send_queued_message_now(project_name: str, session_id: str, message_id: str, _t: Translator):
    """立即发送一条排队消息：Agent 打断当前轮先处理它。

    ``outcome`` 为 ``sent`` 时已重新送入，消息仍留在托盘里直到被接纳；为 ``accepted`` 时 Agent 已接收它，不再重发。
    """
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
    except FileNotFoundError as exc:
        raise NotFoundError("session_not_found", session_id=session_id) from exc
    except ValueError as exc:
        logger.warning("会话回答请求非法: %s", exc)
        raise BadRequestError("session_question_unavailable") from exc
    except Exception as exc:
        logger.exception("请求处理失败")
        raise HTTPException(status_code=500, detail=_t("internal_server_error")) from exc


@router.get("/sessions/{session_id}/stream")
async def stream_events(project_name: str, session_id: str, _t: Translator):
    raise HTTPException(
        status_code=410,
        detail=_t("interface_offline"),
    )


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
