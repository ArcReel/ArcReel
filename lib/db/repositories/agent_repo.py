from collections.abc import Sequence

from sqlalchemy import delete, select, update

from lib.backends.providers import agent_provider_id, parse_agent_provider_id
from lib.db.base import DEFAULT_USER_ID
from lib.db.models.agent import Agent
from lib.db.models.api_call import ApiCall
from lib.db.read_cache import mark_session_dirty
from lib.db.repositories.base import BaseRepository

_UPDATABLE_FIELDS = frozenset(
    {
        "display_name",
        "engine_kind",
        "billing_mode",
        "provider_id",
        "wire_protocol",
        "models",
        "cli_path",
        "cli_args",
        "state_dir",
        "account_ref",
        "account_label",
        "plan_tier",
    }
)


class AgentRepository(BaseRepository):
    """CRUD and default-pointer management for Agents.

    Callers own transaction boundaries; methods flush without committing.
    """

    async def create(
        self,
        *,
        display_name: str,
        engine_kind: str = "claude_code",
        source_kind: str = "oauth",
        billing_mode: str = "subscription",
        provider_id: str | None = None,
        wire_protocol: str | None = None,
        preset_id: str | None = None,
        models: Sequence[str] | None = None,
        cli_path: str | None = None,
        cli_args: Sequence[str] | None = None,
        state_dir: str | None = None,
        account_ref: str | None = None,
        account_label: str | None = None,
        plan_tier: str | None = None,
        is_default: bool = False,
        user_id: str = DEFAULT_USER_ID,
    ) -> Agent:
        agent = Agent(
            user_id=user_id,
            engine_kind=engine_kind,
            source_kind=source_kind,
            billing_mode=billing_mode,
            provider_id=provider_id,
            wire_protocol=wire_protocol,
            preset_id=preset_id,
            display_name=display_name,
            models=list(models) if models is not None else None,
            cli_path=cli_path,
            cli_args=list(cli_args) if cli_args is not None else None,
            state_dir=state_dir,
            account_ref=account_ref,
            account_label=account_label,
            plan_tier=plan_tier,
            is_default=is_default,
        )
        self.session.add(agent)
        await self.session.flush()
        return agent

    async def get(self, agent_id: int, user_id: str = DEFAULT_USER_ID) -> Agent | None:
        stmt = select(Agent).where(Agent.id == agent_id, Agent.user_id == user_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def provider_billing_mode(self, provider_id: str) -> str:
        agent = await self.get(parse_agent_provider_id(provider_id))
        return (
            "subscription"
            if agent and agent.source_kind == "oauth" and agent.billing_mode == "subscription"
            else "metered"
        )

    async def list_for_user(self, user_id: str = DEFAULT_USER_ID) -> list[Agent]:
        stmt = select(Agent).where(Agent.user_id == user_id).order_by(Agent.id)
        result = await self.session.execute(stmt)
        return list(result.scalars())

    async def get_default(self, user_id: str = DEFAULT_USER_ID) -> Agent | None:
        stmt = select(Agent).where(
            Agent.user_id == user_id,
            Agent.is_default.is_(True),
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def update(self, agent_id: int, *, user_id: str = DEFAULT_USER_ID, **fields: object) -> Agent | None:
        if invalid := fields.keys() - _UPDATABLE_FIELDS:
            raise TypeError(f"Unsupported Agent fields: {sorted(invalid)}")
        agent = await self.get(agent_id, user_id)
        if agent is None:
            return None
        for key, value in fields.items():
            setattr(agent, key, value)
        await self.session.flush()
        return agent

    async def set_default(self, agent_id: int, user_id: str = DEFAULT_USER_ID) -> None:
        agent = await self.get(agent_id, user_id)
        if agent is None:
            raise ValueError(f"Agent id={agent_id} not found")
        await self.session.execute(
            update(Agent)
            .where(
                Agent.user_id == user_id,
                Agent.is_default.is_(True),
            )
            .values(is_default=False)
        )
        await self.session.flush()
        agent.is_default = True
        await self.session.flush()

    async def delete(self, agent_id: int, user_id: str = DEFAULT_USER_ID) -> bool:
        agent = await self.get(agent_id, user_id)
        if agent is None:
            return False
        if agent.source_kind != "provider":
            await self.session.execute(
                update(ApiCall)
                .where(ApiCall.provider == agent_provider_id(agent.id))
                .values(provider_display_name=agent.display_name[:128])
            )
        await self.session.execute(delete(Agent).where(Agent.id == agent_id, Agent.user_id == user_id))
        await self.session.flush()
        mark_session_dirty(self.session, "display_names")
        return True
