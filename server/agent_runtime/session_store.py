"""
Async session metadata storage.

Wraps SessionRepository with a convenience class.
"""

from __future__ import annotations

import logging
from typing import cast

from pydantic import ValidationError

from arcreel_catalog_core import REASONING_EFFORTS, ReasoningEffort
from lib.agent.session_config import AgentSessionConfig, save_agent_session_defaults
from lib.db import safe_session_factory
from lib.db.repositories.session_repo import SessionRepository
from server.agent_runtime.models import ContextUsageSnapshot, SessionMeta, SessionStatus

logger = logging.getLogger(__name__)


def _parse_reasoning_effort(raw: object) -> ReasoningEffort | None:
    if isinstance(raw, str) and raw in REASONING_EFFORTS:
        return cast(ReasoningEffort, raw)
    return None


def _parse_context_usage(raw: object) -> ContextUsageSnapshot | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return ContextUsageSnapshot.model_validate_json(raw)
    except (ValidationError, ValueError):
        logger.warning("忽略无法解析的会话 context_usage_json 快照", exc_info=True)
        return None


def _dict_to_session(d: dict) -> SessionMeta:
    """Convert a repository dict to a SessionMeta dataclass."""
    return SessionMeta(
        id=d["sdk_session_id"],
        project_name=d["project_name"],
        title=d.get("title") or "",
        status=d["status"],
        superseded_by=d.get("superseded_by"),
        fork_parent_session_id=d.get("fork_parent_session_id"),
        fork_anchor_uuid=d.get("fork_anchor_uuid"),
        credential_id=d.get("credential_id"),
        model=d.get("model"),
        reasoning_effort=_parse_reasoning_effort(d.get("reasoning_effort")),
        context_usage=_parse_context_usage(d.get("context_usage_json")),
        created_at=d["created_at"],
        updated_at=d["updated_at"],
    )


class SessionMetaStore:
    """Async session metadata store wrapping SessionRepository."""

    def __init__(self, *, session_factory=None):
        self._session_factory = session_factory or safe_session_factory

    async def create(
        self,
        project_name: str,
        sdk_session_id: str,
        *,
        fork_parent_session_id: str | None = None,
        fork_anchor_uuid: str | None = None,
        credential_id: int | None = None,
        model: str | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> SessionMeta:

        async with self._session_factory() as session:
            repo = SessionRepository(session)
            d = await repo.create(
                project_name=project_name,
                sdk_session_id=sdk_session_id,
                fork_parent_session_id=fork_parent_session_id,
                fork_anchor_uuid=fork_anchor_uuid,
                credential_id=credential_id,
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

    async def update_config(
        self,
        session_id: str,
        *,
        credential_id: int | None,
        model: str | None,
        reasoning_effort: ReasoningEffort | None,
        only_if_uninitialized: bool = False,
        clear_context_usage: bool = False,
        defaults: AgentSessionConfig | None = None,
    ) -> bool:

        async with self._session_factory() as session:
            repo = SessionRepository(session)
            updated = await repo.update_config(
                session_id,
                credential_id=credential_id,
                model=model,
                reasoning_effort=reasoning_effort,
                only_if_uninitialized=only_if_uninitialized,
                clear_context_usage=clear_context_usage,
                commit=False,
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
        payload = snapshot.model_dump_json() if snapshot is not None else None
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
