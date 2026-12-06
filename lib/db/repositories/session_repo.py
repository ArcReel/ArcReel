"""Async repository for agent sessions."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import select, update

from lib.db.base import DEFAULT_USER_ID, dt_to_iso, utc_now
from lib.db.models.session import AgentSession
from lib.db.repositories.base import BaseRepository, rowcount


def _row_to_dict(row: AgentSession) -> dict[str, Any]:
    return {
        "id": row.id,
        "sdk_session_id": row.sdk_session_id,
        "project_name": row.project_name,
        "title": row.title or "",
        "status": row.status,
        "superseded_by": row.superseded_by,
        "fork_parent_session_id": row.fork_parent_session_id,
        "fork_anchor_uuid": row.fork_anchor_uuid,
        "credential_id": row.credential_id,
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
        sdk_session_id: str,
        title: str = "",
        user_id: str = DEFAULT_USER_ID,
        *,
        fork_parent_session_id: str | None = None,
        fork_anchor_uuid: str | None = None,
        credential_id: int | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        row = AgentSession(
            id=uuid.uuid4().hex,
            sdk_session_id=sdk_session_id,
            project_name=project_name,
            title=title,
            status="idle",
            fork_parent_session_id=fork_parent_session_id,
            fork_anchor_uuid=fork_anchor_uuid,
            credential_id=credential_id,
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
    ) -> list[dict[str, Any]]:
        stmt = select(AgentSession).where(AgentSession.superseded_by.is_(None))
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

    async def update_config(
        self,
        session_id: str,
        *,
        credential_id: int | None,
        model: str | None,
        reasoning_effort: str | None,
        only_if_uninitialized: bool = False,
        clear_context_usage: bool = False,
        commit: bool = True,
    ) -> bool:
        """持久化会话的凭证、主对话模型与推理强度。

        ``only_if_uninitialized=True`` 仅在三列均为 ``NULL`` 时一次性写入（历史老会话首次恢复初始化），
        且不改动 ``updated_at`` 以免打乱历史排序。``clear_context_usage=True`` 在模型或凭证切换时
        原子清空旧上下文快照，避免旧分子与新窗口错配。
        """
        stmt = update(AgentSession).where(AgentSession.sdk_session_id == session_id)
        values: dict[str, Any] = {
            "credential_id": credential_id,
            "model": model,
            "reasoning_effort": reasoning_effort,
        }
        if clear_context_usage:
            values["context_usage_json"] = None
        if only_if_uninitialized:
            values["updated_at"] = AgentSession.updated_at
            stmt = stmt.where(
                AgentSession.credential_id.is_(None),
                AgentSession.model.is_(None),
                AgentSession.reasoning_effort.is_(None),
            )
        else:
            values["updated_at"] = utc_now()
        result = await self.session.execute(stmt.values(**values))
        if commit:
            await self.session.commit()
        return rowcount(result) > 0

    async def update_context_usage(self, session_id: str, context_usage_json: str | None) -> bool:
        """原子写入或清空会话的上下文窗口快照 JSON（不刷新 ``updated_at`` 以保持会话列表顺序）。"""
        result = await self.session.execute(
            update(AgentSession)
            .where(AgentSession.sdk_session_id == session_id)
            .values(context_usage_json=context_usage_json, updated_at=AgentSession.updated_at)
        )
        await self.session.commit()
        return rowcount(result) > 0

    async def mark_superseded(self, session_id: str, superseded_by: str) -> bool:
        """标记会话已被取代；已有指针时不改写，返回 False 让调用方按分叉冲突处理。"""
        now = utc_now()
        result = await self.session.execute(
            update(AgentSession)
            .where(AgentSession.sdk_session_id == session_id, AgentSession.superseded_by.is_(None))
            .values(superseded_by=superseded_by, updated_at=now)
        )
        await self.session.commit()
        return rowcount(result) > 0

    async def clear_superseded(self, session_id: str, superseded_by: str) -> bool:
        """撤回指向 ``superseded_by`` 的取代指针；指针已指向别的会话时不动。"""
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
            .values(superseded_by=successor, updated_at=utc_now())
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
