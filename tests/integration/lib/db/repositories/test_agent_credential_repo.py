"""AgentConnectionRepository integration tests for oauth and local_acp direct connections."""

import pytest

from lib.db.repositories.agent_connection_repo import AgentConnectionRepository


@pytest.mark.asyncio
async def test_create_and_get_oauth_and_local_acp(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    oauth_conn = await repo.create(
        auth_mode="oauth",
        billing_mode="subscription",
        engine_kind="claude_code",
        display_name="Claude Subscription",
        account_ref="claude.ai:org-1:acct-1",
        account_label="user@example.com",
        plan_tier="max",
    )
    acp_conn = await repo.create(
        auth_mode="local_acp",
        billing_mode="subscription",
        engine_kind="acp",
        preset_id="gemini",
        display_name="Gemini CLI",
        cli_path="/usr/local/bin/gemini",
        cli_args=["--experimental-acp"],
    )
    await async_session.flush()

    fetched_oauth = await repo.get(oauth_conn.id)
    assert fetched_oauth is not None
    assert fetched_oauth.auth_mode == "oauth"
    assert fetched_oauth.billing_mode == "subscription"
    assert fetched_oauth.account_ref == "claude.ai:org-1:acct-1"
    assert fetched_oauth.is_active is False

    fetched_acp = await repo.get(acp_conn.id)
    assert fetched_acp is not None
    assert fetched_acp.auth_mode == "local_acp"
    assert fetched_acp.preset_id == "gemini"
    assert fetched_acp.cli_path == "/usr/local/bin/gemini"
    assert fetched_acp.cli_args == ["--experimental-acp"]


@pytest.mark.asyncio
async def test_list_orders_by_id(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    a = await repo.create(
        auth_mode="oauth",
        billing_mode="subscription",
        engine_kind="claude_code",
        display_name="A",
    )
    b = await repo.create(
        auth_mode="oauth",
        billing_mode="subscription",
        engine_kind="codex",
        display_name="B",
    )
    await async_session.flush()
    items = await repo.list_for_user()
    assert [c.id for c in items] == [a.id, b.id]


@pytest.mark.asyncio
async def test_set_active_makes_others_inactive(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    a = await repo.create(
        auth_mode="oauth",
        billing_mode="subscription",
        engine_kind="claude_code",
        display_name="A",
    )
    b = await repo.create(
        auth_mode="oauth",
        billing_mode="subscription",
        engine_kind="codex",
        display_name="B",
    )
    await async_session.flush()
    await repo.set_active(a.id)
    await async_session.flush()
    active = await repo.get_active()
    assert active is not None
    assert active.id == a.id

    await repo.set_active(b.id)
    await async_session.flush()
    active = await repo.get_active()
    assert active is not None
    assert active.id == b.id

    a_after = await repo.get(a.id)
    assert a_after is not None
    assert a_after.is_active is False


@pytest.mark.asyncio
async def test_delete_active_and_inactive_connections(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    a = await repo.create(
        auth_mode="oauth",
        billing_mode="subscription",
        engine_kind="claude_code",
        display_name="A",
    )
    await async_session.flush()
    await repo.set_active(a.id)
    await async_session.flush()
    assert await repo.delete(a.id) is True
    await async_session.flush()
    assert await repo.get(a.id) is None
    assert await repo.get_active() is None


@pytest.mark.asyncio
async def test_delete_nonexistent_returns_false(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    assert await repo.delete(9999) is False


@pytest.mark.asyncio
async def test_set_active_unknown_id_raises(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    with pytest.raises(ValueError, match="not found"):
        await repo.set_active(9999)


@pytest.mark.asyncio
async def test_update_partial(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    a = await repo.create(
        auth_mode="oauth",
        billing_mode="subscription",
        engine_kind="claude_code",
        display_name="A",
        plan_tier="pro",
    )
    await async_session.flush()
    updated = await repo.update(a.id, display_name="A2", model="claude-sonnet-4-6")
    assert updated is not None
    assert updated.display_name == "A2"
    assert updated.model == "claude-sonnet-4-6"
    assert updated.plan_tier == "pro"


@pytest.mark.asyncio
async def test_get_active_when_none(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    assert await repo.get_active() is None
