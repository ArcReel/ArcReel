"""Async repository for agent sessions."""

import builtins
import uuid
from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import select, update

from lib.agent.permissions import DEFAULT_PERMISSION_MODE
from lib.db.base import DEFAULT_USER_ID, dt_to_iso, utc_now
from lib.db.models.session import AgentSession
from lib.db.repositories.base import BaseRepository, rowcount


def _row_to_dict(row: AgentSession) -> dict[str, Any]:
    return {
        "id": row.id,
        "sdk_session_id": row.sdk_session_id,
        "project_name": row.project_name,
        "user_id": row.user_id,
        "title": row.title or "",
        "status": row.status,
        "superseded_by": row.superseded_by,
        "fork_parent_session_id": row.fork_parent_session_id,
        "fork_anchor_uuid": row.fork_anchor_uuid,
        "source_kind": row.source_kind or ("provider" if row.provider_id else "direct"),
        "engine_kind": row.engine_kind,
        "agent_id": row.agent_id,
        "provider_id": row.provider_id,
        "credential_type": row.credential_type,
        "credential_id": row.credential_id,
        "wire_protocol": row.wire_protocol,
        "state_namespace": row.state_namespace,
        "engine_thread_id": row.engine_thread_id,
        "account_ref": row.account_ref,
        "permission_mode": row.permission_mode or DEFAULT_PERMISSION_MODE,
        "archived_readonly": bool(row.archived_readonly),
        "migration_status": row.migration_status,
        "handoff_metadata_json": row.handoff_metadata_json,
        "model": row.model,
        "reasoning_effort": row.reasoning_effort,
        "context_usage_json": row.context_usage_json,
        "created_at": dt_to_iso(row.created_at),
        "updated_at": dt_to_iso(row.updated_at),
    }


class SessionRepository(BaseRepository):
    async def create(
        self,
        project_name: str,
        session_id: str,
        title: str = "",
        user_id: str = DEFAULT_USER_ID,
        *,
        episode_id: int | None = None,
        fork_parent_session_id: str | None = None,
        fork_anchor_uuid: str | None = None,
        source_kind: str = "direct",
        engine_kind: str = "claude_code",
        agent_id: int | None = None,
        provider_id: str | None = None,
        credential_type: str | None = None,
        credential_id: int | None = None,
        wire_protocol: str | None = None,
        state_namespace: str | None = None,
        engine_thread_id: str | None = None,
        account_ref: str | None = None,
        permission_mode: str = DEFAULT_PERMISSION_MODE,
        archived_readonly: bool = False,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        row = AgentSession(
            id=uuid.uuid4().hex,
            sdk_session_id=session_id,
            project_name=project_name,
            title=title,
            status="idle",
            handoff_metadata_json={"episode_id": episode_id} if episode_id is not None else None,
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
            created_at=now,
            updated_at=now,
            user_id=user_id,
        )
        self.session.add(row)
        await self.session.commit()
        await self.session.refresh(row)
        return _row_to_dict(row)

    async def get(self, session_id: str) -> dict[str, Any] | None:
        stmt = select(AgentSession).where(AgentSession.sdk_session_id == session_id)
        stmt = self._scope_query(stmt, AgentSession)
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        return _row_to_dict(row) if row else None

    async def list(
        self,
        *,
        project_name: str | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> builtins.list[dict[str, Any]]:
        stmt = select(AgentSession)
        if project_name:
            stmt = stmt.where(AgentSession.project_name == project_name)
        if status:
            stmt = stmt.where(AgentSession.status == status)
        stmt = stmt.order_by(AgentSession.updated_at.desc())
        stmt = stmt.limit(max(1, limit)).offset(max(0, offset))
        stmt = self._scope_query(stmt, AgentSession)

        result = await self.session.execute(stmt)
        return [_row_to_dict(row) for row in result.scalars().all()]

    async def update_status(self, session_id: str, status: str) -> bool:
        now = utc_now()
        result = await self.session.execute(
            update(AgentSession).where(AgentSession.sdk_session_id == session_id).values(status=status, updated_at=now)
        )
        await self.session.commit()
        return rowcount(result) > 0

    async def update_title(self, session_id: str, title: str, *, expected: str | None = None) -> bool:
        stmt = update(AgentSession).where(AgentSession.sdk_session_id == session_id)
        if expected is not None:
            stmt = stmt.where(AgentSession.title == expected)
        result = await self.session.execute(stmt.values(title=title, updated_at=AgentSession.updated_at))
        await self.session.commit()
        return rowcount(result) > 0

    async def update_engine_binding(
        self,
        session_id: str,
        *,
        engine_thread_id: str | None = None,
        account_ref: str | None = None,
        engine_kind: str | None = None,
        permission_mode: str | None = None,
    ) -> bool:
        values: dict[str, Any] = {"updated_at": AgentSession.updated_at}
        if engine_thread_id is not None:
            values["engine_thread_id"] = engine_thread_id
        if account_ref is not None:
            values["account_ref"] = account_ref
        if engine_kind is not None:
            values["engine_kind"] = engine_kind
        if permission_mode is not None:
            values["permission_mode"] = permission_mode
        result = await self.session.execute(
            update(AgentSession).where(AgentSession.sdk_session_id == session_id).values(**values)
        )
        await self.session.commit()
        return rowcount(result) > 0

    async def update_config(
        self,
        session_id: str,
        *,
        source_kind: str = "direct",
        agent_id: int | None = None,
        provider_id: str | None = None,
        credential_type: str | None = None,
        credential_id: int | None = None,
        wire_protocol: str | None = None,
        state_namespace: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        permission_mode: str | None = None,
        engine_kind: str | None = None,
        account_ref: str | None = None,
        account_ref_provided: bool = False,
        only_if_uninitialized: bool = False,
        clear_context_usage: bool = False,
        commit: bool = True,
    ) -> bool:
        stmt = update(AgentSession).where(AgentSession.sdk_session_id == session_id)
        values: dict[str, Any] = {
            "source_kind": source_kind,
            "agent_id": agent_id,
            "provider_id": provider_id,
            "credential_type": credential_type,
            "credential_id": credential_id,
            "wire_protocol": wire_protocol,
            "state_namespace": state_namespace,
            "model": model,
            "reasoning_effort": reasoning_effort,
        }
        if permission_mode is not None:
            values["permission_mode"] = permission_mode
        if engine_kind is not None:
            values["engine_kind"] = engine_kind
        if account_ref_provided:
            values["account_ref"] = account_ref
        if clear_context_usage:
            values["context_usage_json"] = None
        if only_if_uninitialized:
            values["updated_at"] = AgentSession.updated_at
            stmt = stmt.where(
                AgentSession.agent_id.is_(None),
                AgentSession.provider_id.is_(None),
                AgentSession.model.is_(None),
                AgentSession.reasoning_effort.is_(None),
            )
        else:
            values["updated_at"] = utc_now()
        result = await self.session.execute(stmt.values(**values))
        if commit:
            await self.session.commit()
        return rowcount(result) > 0

    async def update_context_usage(self, session_id: str, context_usage_json: dict[str, Any] | None) -> bool:
        result = await self.session.execute(
            update(AgentSession)
            .where(AgentSession.sdk_session_id == session_id)
            .values(context_usage_json=context_usage_json, updated_at=AgentSession.updated_at)
        )
        await self.session.commit()
        return rowcount(result) > 0

    async def mark_superseded(self, session_id: str, superseded_by: str) -> bool:
        now = utc_now()
        result = await self.session.execute(
            update(AgentSession)
            .where(AgentSession.sdk_session_id == session_id, AgentSession.superseded_by.is_(None))
            .values(superseded_by=superseded_by, updated_at=now)
        )
        await self.session.commit()
        return rowcount(result) > 0

    async def clear_superseded(self, session_id: str, superseded_by: str) -> bool:
        now = utc_now()
        result = await self.session.execute(
            update(AgentSession)
            .where(AgentSession.sdk_session_id == session_id, AgentSession.superseded_by == superseded_by)
            .values(superseded_by=None, updated_at=now)
        )
        await self.session.commit()
        return rowcount(result) > 0

    async def delete(self, session_id: str) -> bool:
        successor = await self.session.scalar(
            select(AgentSession.superseded_by).where(AgentSession.sdk_session_id == session_id)
        )
        await self.session.execute(
            update(AgentSession)
            .where(AgentSession.superseded_by == session_id)
            .values(superseded_by=successor, archived_readonly=True, updated_at=utc_now())
        )
        result = await self.session.execute(sa_delete(AgentSession).where(AgentSession.sdk_session_id == session_id))
        await self.session.commit()
        return rowcount(result) > 0

    async def interrupt_running(self) -> int:
        now = utc_now()
        result = await self.session.execute(
            update(AgentSession).where(AgentSession.status == "running").values(status="interrupted", updated_at=now)
        )
        await self.session.commit()
        return rowcount(result)
