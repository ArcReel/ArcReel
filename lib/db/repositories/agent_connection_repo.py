"""Repository for direct ``AgentConnection`` records (``oauth`` and ``local_acp``)."""

from collections.abc import Sequence

from sqlalchemy import delete, select, update

from lib.db.base import DEFAULT_USER_ID
from lib.db.models.agent_connection import AgentConnection
from lib.db.repositories.base import BaseRepository


class AgentConnectionRepository(BaseRepository):
    """CRUD and active-pointer management for direct agent connections.

    Callers own transaction boundaries; methods flush without committing.
    """

    async def create(
        self,
        *,
        display_name: str,
        engine_kind: str = "claude_code",
        auth_mode: str = "oauth",
        billing_mode: str = "subscription",
        preset_id: str | None = None,
        model: str | None = None,
        models: Sequence[str] | None = None,
        cli_path: str | None = None,
        cli_args: Sequence[str] | None = None,
        state_dir: str | None = None,
        account_ref: str | None = None,
        account_label: str | None = None,
        plan_tier: str | None = None,
        user_id: str = DEFAULT_USER_ID,
    ) -> AgentConnection:
        conn = AgentConnection(
            user_id=user_id,
            engine_kind=engine_kind,
            auth_mode=auth_mode,
            billing_mode=billing_mode,
            preset_id=preset_id,
            display_name=display_name,
            model=model,
            models=list(models) if models else None,
            cli_path=cli_path,
            cli_args=list(cli_args) if cli_args is not None else None,
            state_dir=state_dir,
            account_ref=account_ref,
            account_label=account_label,
            plan_tier=plan_tier,
            is_active=False,
        )
        self.session.add(conn)
        await self.session.flush()
        return conn

    async def get(self, connection_id: int) -> AgentConnection | None:
        stmt = select(AgentConnection).where(AgentConnection.id == connection_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_for_user(self, user_id: str = DEFAULT_USER_ID) -> list[AgentConnection]:
        stmt = select(AgentConnection).where(AgentConnection.user_id == user_id).order_by(AgentConnection.id)
        result = await self.session.execute(stmt)
        return list(result.scalars())

    async def get_active(self, user_id: str = DEFAULT_USER_ID) -> AgentConnection | None:
        stmt = select(AgentConnection).where(
            AgentConnection.user_id == user_id,
            AgentConnection.is_active.is_(True),
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def update(self, connection_id: int, **kwargs) -> AgentConnection | None:
        conn = await self.get(connection_id)
        if conn is None:
            return None
        for key, value in kwargs.items():
            setattr(conn, key, value)
        await self.session.flush()
        return conn

    async def set_active(self, connection_id: int, user_id: str = DEFAULT_USER_ID) -> None:
        conn = await self.get(connection_id)
        if conn is None or conn.user_id != user_id:
            raise ValueError(f"connection id={connection_id} not found")
        await self.session.execute(
            update(AgentConnection)
            .where(
                AgentConnection.user_id == user_id,
                AgentConnection.is_active.is_(True),
            )
            .values(is_active=False)
        )
        await self.session.flush()
        conn.is_active = True
        await self.session.flush()

    async def delete(self, connection_id: int) -> bool:
        conn = await self.get(connection_id)
        if conn is None:
            return False
        await self.session.execute(delete(AgentConnection).where(AgentConnection.id == connection_id))
        await self.session.flush()
        return True
