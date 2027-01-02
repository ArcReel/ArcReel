"""Pending user inputs. The event log takes ownership after confirmed acceptance."""

import asyncio
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import delete, func, select, update

from lib.db.models.session import AgentSession, SessionInput
from lib.db.models.session_event import AgentSessionEventLogEntry
from lib.db.models.task import BatchTask, GenerationBatch
from lib.infra.async_thread import settle_transaction
from server.agent_runtime.session_models import QueuedMessageNotFoundError


def payload(row: SessionInput) -> dict[str, Any]:
    return {
        "id": row.id,
        "content": row.entry["content"],
        **({"skill_refs": row.entry["skill_refs"]} if row.entry.get("skill_refs") else {}),
        "timestamp": row.entry["timestamp"],
        "state": row.state,
        "revision": row.revision,
    }


class SessionInputs:
    def __init__(self, session_factory):
        self._factory = session_factory

    async def pending(self, sid: str) -> list[SessionInput]:
        async with self._factory() as db:
            return list(
                await db.scalars(
                    select(SessionInput).filter_by(session_id=sid).order_by(SessionInput.position, SessionInput.id)
                )
            )

    @staticmethod
    def _with_history():
        # A failed DELETE can outlive the engine handle. Match the session and key in
        # one read, then check the UUID before yielding ownership to the log.
        log = AgentSessionEventLogEntry
        return select(SessionInput, log.payload).outerjoin(
            log, (log.session_id == SessionInput.session_id) & (log.client_key == SessionInput.client_key)
        )

    async def unrecorded(self, sid: str) -> list[SessionInput]:
        query = (
            self._with_history().where(SessionInput.session_id == sid).order_by(SessionInput.position, SessionInput.id)
        )
        async with self._factory() as db:
            return [row for row, entry in await db.execute(query) if not entry or entry.get("uuid") != row.id]

    async def find(self, sid: str, key: str) -> SessionInput | None:
        async with self._factory() as db:
            return await db.scalar(select(SessionInput).filter_by(session_id=sid, client_key=key))

    async def persisted_session(self, sid: str | None, entry: dict[str, Any]) -> str | None:
        """Recover an interrupted send, including a queue edit that reused its message ID."""
        log = AgentSessionEventLogEntry
        history = select(log.session_id, log.payload).where(
            log.entry_type == "user",
            log.payload["uuid"].as_string() == entry["uuid"],
            log.session_id == sid if sid is not None else log.seq == 0,
        )
        queued = select(SessionInput.session_id, SessionInput.entry).where(
            SessionInput.session_id == sid, SessionInput.id == entry["uuid"]
        )
        async with self._factory() as db:
            for owner, stored in await db.execute(history.union_all(queued)):
                if stored["content"] == entry["content"]:
                    return owner
        return None

    async def enqueue(self, sid: str, entry: dict[str, Any], key: str | None) -> SessionInput:
        async with self._factory() as db, db.begin():
            last = await db.scalar(
                select(func.max(SessionInput.position))
                .filter_by(session_id=sid)
                .where(SessionInput.state != "accepted")
            )
            row = SessionInput(
                id=entry["uuid"], session_id=sid, client_key=key or str(uuid4()), entry=entry, position=(last or 0) + 1
            )
            db.add(row)
        return row

    async def change(
        self,
        sid: str,
        mid: str,
        *,
        blocks: list[dict[str, Any]] | None = None,
        skill_refs: list[dict[str, Any]] | None = None,
        position: int | None = None,
        remove: bool = False,
        revision: int | None = None,
    ) -> None:
        # First write locks the row on PostgreSQL and the writer on SQLite. Claim and
        # edit both compare the revision, so neither can consume a stale snapshot.
        async with self._factory() as db, db.begin():
            stmt = update(SessionInput).filter_by(session_id=sid, id=mid, state="queued")
            if revision is not None:
                stmt = stmt.filter_by(revision=revision)
            row = await db.scalar(stmt.values(revision=SessionInput.revision + 1).returning(SessionInput))
            if row is None:
                raise QueuedMessageNotFoundError(mid)
            if remove:
                await db.delete(row)
                return
            if blocks is not None:
                row.entry = {**row.entry, "content": blocks, "skill_refs": skill_refs or []}
            if position is not None:
                rows = list(
                    await db.scalars(
                        select(SessionInput)
                        .filter_by(session_id=sid, state="queued")
                        .order_by(SessionInput.position, SessionInput.id)
                    )
                )
                rows.remove(row)
                rows.insert(position, row)
                for index, item in enumerate(rows, 1):
                    if item.position != index:
                        item.position = index
                        if item is not row:
                            item.revision += 1

    async def claim(self, row: SessionInput) -> str | None:
        command = str(uuid4())
        try:
            return await settle_transaction(self._claim_revision(row, command))
        except asyncio.CancelledError:
            # Cancellation can arrive after COMMIT but before the caller receives the command ID.
            await settle_transaction(self.settle(row.session_id, command, "queued"))
            raise

    async def _claim_revision(self, row: SessionInput, command: str) -> str | None:
        async with self._factory() as db, db.begin():
            return await db.scalar(
                update(SessionInput)
                .filter_by(session_id=row.session_id, id=row.id, state="queued", revision=row.revision)
                .values(state="delivering", command_id=command)
                .returning(SessionInput.command_id)
            )

    async def settle(self, sid: str, command: str, state: Literal["recorded", "queued", "accepted", "unknown"]) -> None:
        async with self._factory() as db, db.begin():
            if state == "recorded":
                await db.execute(delete(SessionInput).filter_by(session_id=sid, command_id=command))
            elif state == "accepted":
                # Accepted rows can no longer be edited. Persist receipt order with the
                # state so a fresh handle can replay them even if the log was unavailable.
                # Serialize even the first receipt per session. SQLite locks the writer at UPDATE.
                if db.get_bind().dialect.name == "postgresql":
                    await db.execute(select(AgentSession.id).filter_by(sdk_session_id=sid).with_for_update())
                next_position = (
                    select(func.coalesce(func.max(SessionInput.position), 0) + 1)
                    .filter_by(session_id=sid, state="accepted")
                    .scalar_subquery()
                )
                await db.execute(
                    update(SessionInput)
                    .filter_by(session_id=sid, command_id=command)
                    .where(SessionInput.state != "accepted")
                    .values(state=state, position=next_position)
                )
            else:
                await db.execute(
                    update(SessionInput)
                    .filter_by(session_id=sid, command_id=command)
                    .values(state=state, command_id=None if state == "queued" else command)
                )

    async def unsettled(self, sid: str | None) -> list[tuple[SessionInput, dict[str, Any] | None]]:
        query = (
            self._with_history()
            .where(SessionInput.state != "queued")
            .order_by(SessionInput.session_id, SessionInput.position, SessionInput.id)
        )
        if sid is not None:
            query = query.where(SessionInput.session_id == sid)
        async with self._factory() as db:
            return [(row, entry) for row, entry in await db.execute(query)]

    async def has_task_receipt(self, row: SessionInput) -> bool:
        if not row.command_id:
            return False
        async with self._factory() as db:
            return bool(
                await db.scalar(
                    select(BatchTask.task_id)
                    .join(GenerationBatch)
                    .where(
                        GenerationBatch.origin_session_id == row.session_id,
                        GenerationBatch.origin_input_command == row.command_id,
                    )
                    .limit(1)
                )
            )
