"""Branch at the selected message, using a native anchor only for an exact prefix."""

import logging
from dataclasses import dataclass
from uuid import uuid4

from server.agent_runtime.event_log import EventLogService
from server.agent_runtime.models import SessionMeta
from server.agent_runtime.session_store import SessionMetaStore

logger = logging.getLogger(__name__)


class SessionBranchError(RuntimeError):
    """Session branch cannot be created."""


class BranchAnchorError(SessionBranchError):
    """Anchor is not a forkable plain user message of the session."""


@dataclass(frozen=True, slots=True)
class BranchedSession:
    """Result of branching a session at an anchor user message."""

    session_id: str
    resumable: bool
    fork_from_thread_id: str | None = None
    fork_anchor_uuid: str | None = None


class SessionBranchService:
    """Create a forked session by cloning event-log prefix entries and binding native fork metadata."""

    def __init__(
        self,
        *,
        meta_store: SessionMetaStore,
        event_log: EventLogService,
    ) -> None:
        self._meta_store = meta_store
        self._event_log = event_log

    async def validate_rewrite_anchor(self, session_id: str, anchor_entry_uuid: str) -> tuple[SessionMeta, str | None]:
        meta = await self._meta_store.get(session_id)
        if meta is None:
            raise SessionBranchError(f"session {session_id} not found")
        if meta.archived_readonly:
            raise SessionBranchError(f"archived legacy session {session_id} cannot be branched")
        entries = await self._event_log.list_entries(session_id)
        for index, entry in enumerate(entries):
            if entry.get("uuid") != anchor_entry_uuid:
                continue
            if entry.get("type") != "user" or entry.get("subtype") or entry.get("parent_tool_use_id"):
                break
            if index == 0:
                return meta, None
            # Pi forks before the selected user entry. Claude resumes at the last entry to keep.
            if meta.engine_kind == "pi":
                anchor = await self._event_log.resolve_user_message_anchor(session_id, anchor_entry_uuid)
                if anchor == anchor_entry_uuid:
                    anchor = None
            else:
                anchor = await self._event_log.resolve_prefix_anchor(session_id, entries[:index])
            return meta, anchor if meta.engine_thread_id else None
        raise BranchAnchorError(f"anchor {anchor_entry_uuid} is not a user message of session {session_id}")

    async def branch(self, session_id: str, anchor_user_entry_uuid: str, *, native: bool = True) -> BranchedSession:
        meta, anchor_uuid = await self.validate_rewrite_anchor(session_id, anchor_user_entry_uuid)
        if not native:
            anchor_uuid = None
        new_session_id = str(uuid4())
        try:
            entries_copied = await self._event_log.store.copy_prefix_before_anchor(
                session_id,
                new_session_id,
                anchor_user_entry_uuid,
                native=bool(anchor_uuid),
            )
            if entries_copied < 0:
                raise BranchAnchorError(
                    f"anchor {anchor_user_entry_uuid} was not found in event log of session {session_id}"
                )

            await self._meta_store.create(
                meta.project_name,
                new_session_id,
                title=meta.title if entries_copied else "",
                fork_parent_session_id=session_id,
                fork_anchor_uuid=anchor_uuid,
                source_kind=meta.source_kind,
                engine_kind=meta.engine_kind,
                agent_id=meta.agent_id,
                provider_id=meta.provider_id,
                credential_type=meta.credential_type,
                credential_id=meta.credential_id,
                wire_protocol=meta.wire_protocol,
                state_namespace=meta.state_namespace,
                engine_thread_id=None,
                account_ref=meta.account_ref,
                permission_mode=meta.permission_mode,
                archived_readonly=False,
                model=meta.model,
                reasoning_effort=meta.reasoning_effort,
            )
            if not await self._meta_store.mark_superseded(session_id, new_session_id):
                raise SessionBranchError(f"session {session_id} has already been superseded by another branch")
        except BaseException:
            await self.discard(session_id, new_session_id)
            raise

        fork_from_thread_id = meta.engine_thread_id if anchor_uuid else None
        logger.info(
            "branch session: origin=%s new=%s entries=%d",
            session_id,
            new_session_id,
            entries_copied,
        )
        return BranchedSession(
            session_id=new_session_id,
            resumable=bool(fork_from_thread_id),
            fork_from_thread_id=fork_from_thread_id,
            fork_anchor_uuid=anchor_uuid if entries_copied > 0 else None,
        )

    async def discard(self, origin_session_id: str, new_session_id: str) -> None:
        """Roll back an incomplete branch so the origin session remains active."""
        try:
            await self._meta_store.clear_superseded(origin_session_id, new_session_id)
        except Exception:
            logger.exception("failed to discard superseded pointer of session %s", origin_session_id)
        try:
            await self._event_log.store.delete_session(new_session_id)
        except Exception:
            logger.exception("failed to discard event log of incomplete branch %s", new_session_id)
        try:
            await self._meta_store.delete(new_session_id)
        except Exception:
            logger.exception("failed to discard metadata of incomplete branch %s", new_session_id)
