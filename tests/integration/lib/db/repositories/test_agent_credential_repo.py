"""AgentConnectionRepository 集成测试。"""

from __future__ import annotations

import pytest

from lib.db.repositories.agent_connection_repo import AgentConnectionRepository


@pytest.mark.asyncio
async def test_create_and_get(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    conn = await repo.create(
        auth_mode="api_key",
        billing_mode="metered",
        protocol="anthropic",
        engine_kind="claude_code",
        preset_id="deepseek",
        display_name="My DeepSeek",
        base_url="https://api.deepseek.com/anthropic",
        api_key="sk-test",
        model="deepseek-chat",
    )
    await async_session.flush()
    fetched = await repo.get(conn.id)
    assert fetched is not None
    assert fetched.preset_id == "deepseek"
    assert fetched.api_key == "sk-test"
    assert fetched.auth_mode == "api_key"
    assert fetched.billing_mode == "metered"
    assert fetched.is_active is False


@pytest.mark.asyncio
async def test_create_subscription_connection(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    conn = await repo.create(
        auth_mode="subscription",
        billing_mode="subscription",
        protocol=None,
        engine_kind="claude_code",
        display_name="Claude Subscription",
        account_ref="claude.ai:org-1:acct-1",
    )
    await async_session.flush()
    fetched = await repo.get(conn.id)
    assert fetched is not None
    assert fetched.auth_mode == "subscription"
    assert fetched.billing_mode == "subscription"
    assert fetched.api_key is None
    assert fetched.account_ref == "claude.ai:org-1:acct-1"


@pytest.mark.asyncio
async def test_list_orders_by_id(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    a = await repo.create(
        auth_mode="api_key",
        billing_mode="metered",
        protocol="anthropic",
        engine_kind="claude_code",
        preset_id="deepseek",
        display_name="A",
        base_url="https://a.test",
        api_key="k1",
    )
    b = await repo.create(
        auth_mode="api_key",
        billing_mode="metered",
        protocol="anthropic",
        engine_kind="claude_code",
        preset_id="kimi",
        display_name="B",
        base_url="https://b.test",
        api_key="k2",
    )
    await async_session.flush()
    items = await repo.list_for_user()
    ids = [c.id for c in items]
    assert ids == [a.id, b.id]


@pytest.mark.asyncio
async def test_set_active_makes_others_inactive(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    a = await repo.create(
        auth_mode="api_key",
        billing_mode="metered",
        protocol="anthropic",
        engine_kind="claude_code",
        preset_id="x",
        display_name="A",
        base_url="https://a.test",
        api_key="k1",
    )
    b = await repo.create(
        auth_mode="api_key",
        billing_mode="metered",
        protocol="anthropic",
        engine_kind="claude_code",
        preset_id="y",
        display_name="B",
        base_url="https://b.test",
        api_key="k2",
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
async def test_delete_active_raises(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    a = await repo.create(
        auth_mode="api_key",
        billing_mode="metered",
        protocol="anthropic",
        engine_kind="claude_code",
        preset_id="x",
        display_name="A",
        base_url="https://a.test",
        api_key="k",
    )
    await async_session.flush()
    await repo.set_active(a.id)
    await async_session.flush()
    with pytest.raises(ValueError, match="active"):
        await repo.delete(a.id)


@pytest.mark.asyncio
async def test_delete_inactive_works(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    a = await repo.create(
        auth_mode="api_key",
        billing_mode="metered",
        protocol="anthropic",
        engine_kind="claude_code",
        preset_id="x",
        display_name="A",
        base_url="https://a.test",
        api_key="k",
    )
    await async_session.flush()
    assert await repo.delete(a.id) is True
    await async_session.flush()
    assert await repo.get(a.id) is None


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
        auth_mode="api_key",
        billing_mode="metered",
        protocol="anthropic",
        engine_kind="claude_code",
        preset_id="x",
        display_name="A",
        base_url="https://a.test",
        api_key="k",
    )
    await async_session.flush()
    updated = await repo.update(a.id, display_name="A2", model="m1")
    assert updated is not None
    assert updated.display_name == "A2"
    assert updated.model == "m1"
    assert updated.api_key == "k"


@pytest.mark.asyncio
async def test_get_active_when_none(async_session) -> None:
    repo = AgentConnectionRepository(async_session)
    assert await repo.get_active() is None
