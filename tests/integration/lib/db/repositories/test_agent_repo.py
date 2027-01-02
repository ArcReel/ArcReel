import pytest

from lib.db.repositories.agent_repo import AgentRepository


async def test_agent_writes_are_scoped_to_owner(db_factory):
    async with db_factory() as session:
        repo = AgentRepository(session)
        own = await repo.create(display_name="local")
        other = await repo.create(display_name="remote", user_id="other")
        assert await repo.update(own.id, user_id="other", display_name="stolen") is None
        assert not await repo.delete(own.id, user_id="other")
        assert await repo.update(other.id, user_id="other", display_name="edited") is other
        assert other.display_name == "edited"
        assert await repo.delete(other.id, user_id="other")
        assert await repo.get(other.id, "other") is None
        assert await repo.get(own.id) is own
        assert own.display_name == "local"


@pytest.mark.parametrize("fields", [{"id": 123}, {"is_default": True}, {"source_kind": "local_acp"}])
async def test_cannot_patch_protected_agent_fields(db_factory, fields):
    async with db_factory() as session:
        repo = AgentRepository(session)
        agent = await repo.create(display_name="local")
        with pytest.raises(TypeError):
            await repo.update(agent.id, **fields)
