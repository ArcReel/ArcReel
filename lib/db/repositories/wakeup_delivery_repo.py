"""Async repository for per-session completion wakeup deliveries."""

from __future__ import annotations

import json
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Literal, cast

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from lib.db.base import DEFAULT_USER_ID, dt_to_iso, utc_now
from lib.db.models.wakeup_delivery import AgentWakeupDelivery
from lib.db.repositories.base import BaseRepository, rowcount

WakeupDeliveryStatus = Literal["pending", "dispatched", "acknowledged", "suppressed"]
WakeupSourceKind = Literal["generation_batch", "delegated_task"]


@dataclass(frozen=True, slots=True)
class WakeupDeliveryRecord:
    delivery_id: str
    origin_session_id: str
    project_name: str
    user_id: str
    tool_call_id: str | None
    source_kind: WakeupSourceKind
    batch_id: str | None
    delegated_session_id: str | None
    operation: str
    status: WakeupDeliveryStatus
    suppression_reason: str | None
    terminal_payload: dict[str, Any] | None
    dispatch_attempt_count: int
    dispatched_at: str | None
    acknowledged_at: str | None
    suppressed_at: str | None
    created_at: str
    updated_at: str


def _row_to_record(row: AgentWakeupDelivery) -> WakeupDeliveryRecord:
    payload: dict[str, Any] | None = None
    if row.terminal_payload_json:
        try:
            loaded = json.loads(row.terminal_payload_json)
            if isinstance(loaded, dict):
                payload = loaded
        except ValueError:
            payload = None
    return WakeupDeliveryRecord(
        delivery_id=row.delivery_id,
        origin_session_id=row.origin_session_id,
        project_name=row.project_name,
        user_id=row.user_id,
        tool_call_id=row.tool_call_id,
        source_kind=cast(WakeupSourceKind, row.source_kind),
        batch_id=row.batch_id,
        delegated_session_id=row.delegated_session_id,
        operation=row.operation,
        status=cast(WakeupDeliveryStatus, row.status),
        suppression_reason=row.suppression_reason,
        terminal_payload=payload,
        dispatch_attempt_count=int(row.dispatch_attempt_count),
        dispatched_at=dt_to_iso(row.dispatched_at),
        acknowledged_at=dt_to_iso(row.acknowledged_at),
        suppressed_at=dt_to_iso(row.suppressed_at),
        created_at=dt_to_iso(row.created_at) or "",
        updated_at=dt_to_iso(row.updated_at) or "",
    )


class WakeupDeliveryRepository(BaseRepository):
    """CRUD and atomic state transitions for ``agent_wakeup_deliveries``."""

    async def create(
        self,
        *,
        origin_session_id: str,
        project_name: str,
        operation: str,
        source_kind: WakeupSourceKind,
        tool_call_id: str | None = None,
        batch_id: str | None = None,
        delegated_session_id: str | None = None,
        user_id: str = DEFAULT_USER_ID,
        delivery_id: str | None = None,
    ) -> WakeupDeliveryRecord:
        if source_kind == "generation_batch" and not batch_id:
            raise ValueError("generation_batch wakeup delivery requires batch_id")
        if source_kind == "delegated_task" and not delegated_session_id:
            raise ValueError("delegated_task wakeup delivery requires delegated_session_id")
        row = AgentWakeupDelivery(
            delivery_id=delivery_id or uuid.uuid4().hex,
            origin_session_id=origin_session_id,
            project_name=project_name,
            user_id=user_id,
            tool_call_id=tool_call_id,
            source_kind=source_kind,
            batch_id=batch_id,
            delegated_session_id=delegated_session_id,
            operation=operation,
            status="pending",
            dispatch_attempt_count=0,
        )
        self.session.add(row)
        try:
            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            existing = await self._find_duplicate(
                origin_session_id=origin_session_id,
                batch_id=batch_id,
                delegated_session_id=delegated_session_id,
            )
            if existing is not None:
                return existing
            raise
        await self.session.refresh(row)
        return _row_to_record(row)

    async def _find_duplicate(
        self,
        *,
        origin_session_id: str,
        batch_id: str | None,
        delegated_session_id: str | None,
    ) -> WakeupDeliveryRecord | None:
        if batch_id is not None:
            result = await self.session.execute(
                select(AgentWakeupDelivery).where(
                    AgentWakeupDelivery.origin_session_id == origin_session_id,
                    AgentWakeupDelivery.batch_id == batch_id,
                )
            )
            found = result.scalar_one_or_none()
            if found is not None:
                return _row_to_record(found)
        if delegated_session_id is not None:
            result = await self.session.execute(
                select(AgentWakeupDelivery).where(
                    AgentWakeupDelivery.origin_session_id == origin_session_id,
                    AgentWakeupDelivery.delegated_session_id == delegated_session_id,
                )
            )
            found = result.scalar_one_or_none()
            if found is not None:
                return _row_to_record(found)
        return None

    async def get(self, delivery_id: str) -> WakeupDeliveryRecord | None:
        result = await self.session.execute(
            select(AgentWakeupDelivery).where(AgentWakeupDelivery.delivery_id == delivery_id)
        )
        row = result.scalar_one_or_none()
        return _row_to_record(row) if row is not None else None

    async def list_by_batch(self, batch_id: str) -> list[WakeupDeliveryRecord]:
        result = await self.session.execute(
            select(AgentWakeupDelivery)
            .where(AgentWakeupDelivery.batch_id == batch_id)
            .order_by(AgentWakeupDelivery.created_at.asc())
        )
        return [_row_to_record(row) for row in result.scalars().all()]

    async def list_for_session(
        self,
        origin_session_id: str,
        *,
        statuses: Collection[WakeupDeliveryStatus] | None = None,
    ) -> list[WakeupDeliveryRecord]:
        stmt = select(AgentWakeupDelivery).where(AgentWakeupDelivery.origin_session_id == origin_session_id)
        if statuses is not None:
            stmt = stmt.where(AgentWakeupDelivery.status.in_(tuple(statuses)))
        stmt = stmt.order_by(AgentWakeupDelivery.created_at.asc())
        result = await self.session.execute(stmt)
        return [_row_to_record(row) for row in result.scalars().all()]

    async def list_by_statuses(self, statuses: Collection[WakeupDeliveryStatus]) -> list[WakeupDeliveryRecord]:
        if not statuses:
            return []
        result = await self.session.execute(
            select(AgentWakeupDelivery)
            .where(AgentWakeupDelivery.status.in_(tuple(statuses)))
            .order_by(AgentWakeupDelivery.created_at.asc())
        )
        return [_row_to_record(row) for row in result.scalars().all()]

    async def save_terminal_payload(self, delivery_id: str, terminal_payload: dict[str, Any]) -> bool:
        encoded = json.dumps(terminal_payload, ensure_ascii=False)
        result = await self.session.execute(
            update(AgentWakeupDelivery)
            .where(AgentWakeupDelivery.delivery_id == delivery_id)
            .values(terminal_payload_json=encoded, updated_at=utc_now())
        )
        await self.session.commit()
        return rowcount(result) == 1

    async def claim_for_dispatch(self, delivery_id: str, *, terminal_payload: dict[str, Any]) -> bool:
        """Atomically transition ``pending`` -> ``dispatched``; only one caller wins."""
        now = utc_now()
        encoded = json.dumps(terminal_payload, ensure_ascii=False)
        result = await self.session.execute(
            update(AgentWakeupDelivery)
            .where(
                AgentWakeupDelivery.delivery_id == delivery_id,
                AgentWakeupDelivery.status == "pending",
            )
            .values(
                status="dispatched",
                terminal_payload_json=encoded,
                dispatch_attempt_count=AgentWakeupDelivery.dispatch_attempt_count + 1,
                dispatched_at=now,
                updated_at=now,
            )
        )
        await self.session.commit()
        return rowcount(result) == 1

    async def mark_acknowledged(self, delivery_id: str) -> bool:
        """Transition ``dispatched`` -> ``acknowledged``."""
        now = utc_now()
        result = await self.session.execute(
            update(AgentWakeupDelivery)
            .where(
                AgentWakeupDelivery.delivery_id == delivery_id,
                AgentWakeupDelivery.status == "dispatched",
            )
            .values(status="acknowledged", acknowledged_at=now, updated_at=now)
        )
        await self.session.commit()
        return rowcount(result) == 1

    async def mark_suppressed(
        self,
        delivery_id: str,
        *,
        reason: str,
        terminal_payload: dict[str, Any] | None = None,
    ) -> bool:
        """Transition ``pending`` or ``dispatched`` -> ``suppressed``."""
        now = utc_now()
        values: dict[str, Any] = {
            "status": "suppressed",
            "suppression_reason": reason,
            "suppressed_at": now,
            "updated_at": now,
        }
        if terminal_payload is not None:
            values["terminal_payload_json"] = json.dumps(terminal_payload, ensure_ascii=False)
        result = await self.session.execute(
            update(AgentWakeupDelivery)
            .where(
                AgentWakeupDelivery.delivery_id == delivery_id,
                AgentWakeupDelivery.status.in_(("pending", "dispatched")),
            )
            .values(**values)
        )
        await self.session.commit()
        return rowcount(result) == 1

    async def suppress_for_session(self, origin_session_id: str, *, reason: str) -> int:
        """Suppress all pending deliveries belonging to a deleted or superseded session."""
        now = utc_now()
        result = await self.session.execute(
            update(AgentWakeupDelivery)
            .where(
                AgentWakeupDelivery.origin_session_id == origin_session_id,
                AgentWakeupDelivery.status == "pending",
            )
            .values(
                status="suppressed",
                suppression_reason=reason,
                suppressed_at=now,
                updated_at=now,
            )
        )
        await self.session.commit()
        return rowcount(result)
