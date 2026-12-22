"""Async session metadata storage wrapping SessionRepository."""

import logging
from datetime import datetime
from typing import Any, NamedTuple, cast

from pydantic import ValidationError
from sqlalchemy import select, update

from arcreel_catalog_core import REASONING_EFFORTS, ReasoningEffort
from lib.agent.permissions import DEFAULT_PERMISSION_MODE, PermissionMode, normalize_permission_mode
from lib.agent.protocols import AgentCredentialType, AgentSourceKind, WireProtocol
from lib.agent.session_config import AgentSessionConfig, save_agent_session_defaults
from lib.db import safe_session_factory
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.session import AgentSession
from lib.db.repositories.session_repo import SessionRepository
from server.agent_runtime.models import ContextUsageSnapshot, SessionMeta, SessionStatus, turn_outcome

logger = logging.getLogger(__name__)


def _parse_reasoning_effort(raw: object) -> ReasoningEffort | None:
    if isinstance(raw, str) and raw in REASONING_EFFORTS:
        return cast(ReasoningEffort, raw)
    return None


def _parse_permission_mode(raw: object) -> PermissionMode:
    if isinstance(raw, str):
        try:
            return normalize_permission_mode(raw, default=DEFAULT_PERMISSION_MODE)
        except ValueError:
            return DEFAULT_PERMISSION_MODE
    return DEFAULT_PERMISSION_MODE


def _parse_context_usage(raw: object) -> ContextUsageSnapshot | None:
    if isinstance(raw, dict):
        try:
            return ContextUsageSnapshot.model_validate(raw)
        except ValidationError, ValueError:
            logger.warning("忽略无法解析的会话 context_usage_json 快照", exc_info=True)
            return None
    if isinstance(raw, str) and raw.strip():
        try:
            return ContextUsageSnapshot.model_validate_json(raw)
        except ValidationError, ValueError:
            logger.warning("忽略无法解析的会话 context_usage_json 快照", exc_info=True)
            return None
    return None


def _dict_to_session(d: dict[str, Any]) -> SessionMeta:
    return SessionMeta(
        id=d["sdk_session_id"],
        project_name=d["project_name"],
        user_id=d.get("user_id") or DEFAULT_USER_ID,
        title=d.get("title") or "",
        episode_id=(d.get("handoff_metadata_json") or {}).get("episode_id"),
        status=d["status"],
        last_outcome=turn_outcome(d["status"]),
        superseded_by=d.get("superseded_by"),
        fork_parent_session_id=d.get("fork_parent_session_id"),
        fork_anchor_uuid=d.get("fork_anchor_uuid"),
        source_kind=cast(AgentSourceKind, d.get("source_kind") or ("provider" if d.get("provider_id") else "direct")),
        engine_kind=d.get("engine_kind") or "claude_code",
        agent_id=d.get("agent_id"),
        provider_id=d.get("provider_id"),
        credential_type=cast(AgentCredentialType | None, d.get("credential_type")),
        credential_id=d.get("credential_id"),
        wire_protocol=cast(WireProtocol | None, d.get("wire_protocol")),
        state_namespace=d.get("state_namespace"),
        engine_thread_id=d.get("engine_thread_id"),
        account_ref=d.get("account_ref"),
        permission_mode=_parse_permission_mode(d.get("permission_mode")),
        archived_readonly=bool(d.get("archived_readonly", False)),
        migration_status=d.get("migration_status"),
        model=d.get("model"),
        reasoning_effort=_parse_reasoning_effort(d.get("reasoning_effort")),
        context_usage=_parse_context_usage(d.get("context_usage_json")),
        created_at=d["created_at"],
        updated_at=d["updated_at"],
    )


class SessionCandidate(NamedTuple):
    id: str
    project_name: str
    title: str
    updated_at: datetime


class SessionMetaStore:
    """Async session metadata store wrapping SessionRepository."""

    def __init__(self, *, session_factory=None) -> None:
        self._session_factory = session_factory or safe_session_factory

    async def create(
        self,
        project_name: str,
        session_id: str,
        *,
        user_id: str = DEFAULT_USER_ID,
        title: str = "",
        episode_id: int | None = None,
        fork_parent_session_id: str | None = None,
        fork_anchor_uuid: str | None = None,
        source_kind: AgentSourceKind = "direct",
        engine_kind: str = "claude_code",
        agent_id: int | None = None,
        provider_id: str | None = None,
        credential_type: AgentCredentialType | None = None,
        credential_id: int | None = None,
        wire_protocol: WireProtocol | None = None,
        state_namespace: str | None = None,
        engine_thread_id: str | None = None,
        account_ref: str | None = None,
        permission_mode: PermissionMode = DEFAULT_PERMISSION_MODE,
        archived_readonly: bool = False,
        model: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> SessionMeta:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            d = await repo.create(
                project_name=project_name,
                session_id=session_id,
                title=title,
                episode_id=episode_id,
                user_id=user_id,
                fork_parent_session_id=fork_parent_session_id,
                fork_anchor_uuid=fork_anchor_uuid,
                source_kind=source_kind,
                engine_kind=engine_kind,
                agent_id=agent_id,
                provider_id=provider_id,
                credential_type=credential_type,
                credential_id=credential_id,
                wire_protocol=wire_protocol,
                state_namespace=state_namespace,
                engine_thread_id=engine_thread_id,
                account_ref=account_ref,
                permission_mode=permission_mode,
                archived_readonly=archived_readonly,
                model=model,
                reasoning_effort=reasoning_effort,
            )
        return _dict_to_session(d)

    async def get(self, session_id: str) -> SessionMeta | None:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            d = await repo.get(session_id)
        if d is None:
            return None
        return _dict_to_session(d)

    async def active_candidates(self, user_id: str, session_ids: list[str]) -> list[SessionCandidate]:
        """仅在当前用户仍可继续的会话中查找驻留 ID，避免逐个读取或截断到历史列表首页。"""
        if not session_ids:
            return []
        async with self._session_factory() as session:
            rows = await session.execute(
                select(
                    AgentSession.sdk_session_id, AgentSession.project_name, AgentSession.title, AgentSession.updated_at
                )
                .where(
                    AgentSession.user_id == user_id,
                    AgentSession.sdk_session_id.in_(session_ids),
                    AgentSession.superseded_by.is_(None),
                    AgentSession.archived_readonly.is_(False),
                )
                .order_by(AgentSession.updated_at.desc())
            )
            return [SessionCandidate(*row) for row in rows]

    async def list(
        self,
        project_name: str | None = None,
        status: SessionStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[SessionMeta]:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            result = await repo.list(
                project_name=project_name,
                status=status,
                limit=limit,
                offset=offset,
            )
        return [_dict_to_session(d) for d in result]

    async def update_status(self, session_id: str, status: SessionStatus) -> bool:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            return await repo.update_status(session_id, status)

    async def update_title(self, session_id: str, title: str, *, expected: str | None = None) -> bool:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            return await repo.update_title(session_id, title, expected=expected)

    async def update_engine_binding(
        self,
        session_id: str,
        *,
        engine_thread_id: str | None = None,
        account_ref: str | None = None,
        engine_kind: str | None = None,
        permission_mode: PermissionMode | None = None,
    ) -> bool:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            return await repo.update_engine_binding(
                session_id,
                engine_thread_id=engine_thread_id,
                account_ref=account_ref,
                engine_kind=engine_kind,
                permission_mode=permission_mode,
            )

    async def update_config(
        self,
        session_id: str,
        *,
        source_kind: AgentSourceKind = "direct",
        agent_id: int | None = None,
        provider_id: str | None = None,
        credential_type: AgentCredentialType | None = None,
        credential_id: int | None = None,
        wire_protocol: WireProtocol | None = None,
        state_namespace: str | None = None,
        model: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        permission_mode: PermissionMode | None = None,
        engine_kind: str | None = None,
        account_ref: str | None = None,
        account_ref_provided: bool = False,
        engine_thread_id: str | None = None,
        only_if_uninitialized: bool = False,
        clear_context_usage: bool = False,
        defaults: AgentSessionConfig | None = None,
    ) -> bool:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            updated = await repo.update_config(
                session_id,
                source_kind=source_kind,
                agent_id=agent_id,
                provider_id=provider_id,
                credential_type=credential_type,
                credential_id=credential_id,
                wire_protocol=wire_protocol,
                state_namespace=state_namespace,
                model=model,
                reasoning_effort=reasoning_effort,
                permission_mode=permission_mode,
                engine_kind=engine_kind,
                account_ref=account_ref,
                account_ref_provided=account_ref_provided,
                only_if_uninitialized=only_if_uninitialized,
                clear_context_usage=clear_context_usage,
                commit=False,
            )
            if updated and engine_thread_id is not None:
                await session.execute(
                    update(AgentSession)
                    .where(AgentSession.sdk_session_id == session_id)
                    .values(engine_thread_id=engine_thread_id)
                )
            if defaults is not None:
                if not updated:
                    raise FileNotFoundError(session_id)
                await save_agent_session_defaults(session, defaults)
            await session.commit()
            return updated

    async def update_context_usage(
        self,
        session_id: str,
        snapshot: ContextUsageSnapshot | None,
    ) -> bool:
        payload = snapshot.model_dump(mode="json") if snapshot is not None else None
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            return await repo.update_context_usage(session_id, payload)

    async def mark_superseded(self, session_id: str, superseded_by: str) -> bool:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            return await repo.mark_superseded(session_id, superseded_by)

    async def clear_superseded(self, session_id: str, superseded_by: str) -> bool:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            return await repo.clear_superseded(session_id, superseded_by)

    async def interrupt_running_sessions(self) -> int:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            return await repo.interrupt_running()

    async def delete(self, session_id: str) -> bool:
        async with self._session_factory() as session:
            repo = SessionRepository(session)
            return await repo.delete(session_id)
