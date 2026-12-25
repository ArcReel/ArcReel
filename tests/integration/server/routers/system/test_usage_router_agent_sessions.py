"""使用记录的「生成调用」与「Agent 会话」两个视图：记录过滤、会话聚合、明细、汇总与供应商显示名。"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import null

from lib.backends.providers import CallPurpose, CallStatus
from lib.db.models.agent import Agent
from lib.db.models.api_call import ApiCall
from lib.db.models.session import AgentSession

T0 = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)

LIVE_PROVIDER = "agent-1"
DELETED_PROVIDER = "agent-101"


def generation_call(**overrides) -> ApiCall:
    fields: dict = {
        "project_name": "demo",
        "call_type": "image",
        "model": "imagen-4",
        "provider": "gemini-aistudio",
        "status": CallStatus.SUCCESS,
        "purpose": CallPurpose.GENERATION_TASK,
        "started_at": T0,
        "cost_amount": 1.0,
        "currency": "USD",
    }
    fields.update(overrides)
    return ApiCall(**fields)


def agent_call(session_id: str, minutes: int, model: str, provider: str, **overrides) -> ApiCall:
    """一轮里某个模型的一条 Agent 记录；同一轮的几条记录共用 session_id、提示词与写入时间。"""
    fields: dict = {
        "project_name": "demo",
        "call_type": "text",
        "model": model,
        "provider": provider,
        "status": CallStatus.SUCCESS,
        "purpose": CallPurpose.ASSISTANT_SESSION,
        "session_id": session_id,
        "prompt": f"第 {minutes} 分钟的提问",
        "started_at": T0 + timedelta(minutes=minutes),
        "cost_amount": 0.5,
        "currency": "USD",
        "input_tokens": 1000,
        "output_tokens": 200,
        "cache_read_tokens": 600,
        "cache_write_5m_tokens": 100,
        "cache_write_1h_tokens": 50,
    }
    fields.update(overrides)
    return ApiCall(**fields)


@pytest.fixture
async def agent_client(db_factory, usage_app):
    """同一时段内：生成调用、两个 Agent 会话（其中一个含未定价记录）、凭证已删除的会话、历史 anthropic 会话。"""
    async with db_factory() as session:
        connection = Agent(
            source_kind="oauth",
            billing_mode="subscription",
            engine_kind="claude_code",
            display_name="我的 DeepSeek",
        )
        session.add(connection)
        await session.flush()
        assert f"agent-{connection.id}" == LIVE_PROVIDER
        live = LIVE_PROVIDER
        deleted = DELETED_PROVIDER

        session.add_all(
            [
                AgentSession(id="a", sdk_session_id="sess-a", project_name="demo", title="分镜讨论"),
                AgentSession(id="b", sdk_session_id="sess-b", project_name="demo2", title=""),
                AgentSession(id="o", sdk_session_id="sess-old", project_name="demo", title="旧会话"),
            ]
        )
        session.add_all(
            [
                generation_call(segment_id="S1"),
                generation_call(segment_id="S2", status=CallStatus.FAILED, started_at=T0 + timedelta(minutes=1)),
                agent_call("sess-a", 1, "deepseek-chat", live, cost_amount=0.5),
                agent_call(
                    "sess-a", 1, "deepseek-reasoner", live, cost_amount=0.25, input_tokens=400, output_tokens=100
                ),
                agent_call("sess-a", 5, "deepseek-chat", live, cost_amount=1.0, prompt="x" * 400),
                agent_call(
                    "sess-b", 10, "glm-5", live, project_name="demo2", cost_amount=null(), unpriced_reason="no_entry"
                ),
                agent_call("sess-b", 11, "deepseek-chat", live, project_name="demo2", cost_amount=2.0, currency="CNY"),
                agent_call("sess-gone", 20, "kimi-k2", deleted, cost_amount=0.0),
                agent_call("sess-old", 30, "claude-sonnet-4-5", "anthropic", cost_amount=0.3),
                agent_call("sess-a", 6, "deepseek-chat", live, status=CallStatus.FAILED),
                agent_call("sess-a", 7, "deepseek-chat", live, status=CallStatus.FAILED),
                agent_call("sess-a", 8, "deepseek-chat", live, status=CallStatus.FAILED),
            ]
        )
        await session.commit()

    return TestClient(usage_app(db_factory))


class TestSessionList:
    def test_row_carries_title_models_tokens_and_priced_cost(self, agent_client):
        sessions = {item["session_id"]: item for item in agent_client.get("/api/v1/usage/sessions").json()["items"]}

        a = sessions["sess-a"]
        assert a["title"] == "分镜讨论"
        assert a["session_deleted"] is False
        assert a["project_name"] == "demo"
        assert a["models"] == ["deepseek-chat", "deepseek-reasoner"]
        assert a["calls"] == 6
        assert a["input_tokens"] == 1000 + 400 + 1000 + 3 * 1000
        assert a["output_tokens"] == 200 + 100 + 200 + 3 * 200
        assert a["cost"] == {"USD": pytest.approx(0.5 + 0.25 + 1.0 + 3 * 0.5)}
        assert a["unpriced_calls"] == 0
        assert a["first_started_at"] == "2026-03-01T12:01:00+00:00"
        assert a["last_started_at"] == "2026-03-01T12:08:00+00:00"

    def test_session_with_unpriced_record_is_flagged_and_excludes_it_from_cost(self, agent_client):
        b = next(
            item
            for item in agent_client.get("/api/v1/usage/sessions").json()["items"]
            if item["session_id"] == "sess-b"
        )

        assert b["unpriced_calls"] == 1
        assert b["cost"] == {"CNY": 2.0}
        assert b["models"] == ["glm-5", "deepseek-chat"]

    def test_cursor_pagination_walks_every_session_once(self, agent_client):
        seen: list[str] = []
        cursor = None
        for _ in range(4):
            params = {"limit": 3, **({"cursor": cursor} if cursor else {})}
            page = agent_client.get("/api/v1/usage/sessions", params=params).json()
            seen.extend(item["session_id"] for item in page["items"])
            cursor = page["next_cursor"]
            if cursor is None:
                break

        assert seen == ["sess-old", "sess-gone", "sess-b", "sess-a"]

    async def test_empty_ties_null_project_and_past_end_cursor(self, db_factory):
        """Consolidated list_agent_sessions handles empty DB, identical timestamp ties, project_name=None, and page>1."""
        from lib.db.repositories.usage_repo import UsageRepository, UsageSessionCursor

        async with db_factory() as session:
            repo = UsageRepository(session)
            empty = await repo.list_agent_sessions(limit=20)
            assert empty == {"items": [], "next_cursor": None, "total": 0}

            # Two sessions with identical last_started_at, and two models with identical started_at inside one session
            session.add_all(
                [
                    agent_call(
                        "sess-tie-a",
                        5,
                        "model-z",
                        LIVE_PROVIDER,
                        project_name=None,
                        cost_amount=0.0,
                        currency="USD",
                    ),
                    agent_call(
                        "sess-tie-a",
                        5,
                        "model-a",
                        LIVE_PROVIDER,
                        project_name=None,
                        cost_amount=null(),
                        billing_mode="subscription",
                        api_equivalent_cost=0.15,
                        currency="USD",
                    ),
                    agent_call("sess-tie-b", 5, "model-b", LIVE_PROVIDER, cost_amount=1.0, currency="CNY"),
                    agent_call("sess-early", 1, "model-c", LIVE_PROVIDER, cost_amount=2.0, currency="USD"),
                ]
            )
            await session.commit()

        async with db_factory() as session:
            repo = UsageRepository(session)
            p1 = await repo.list_agent_sessions(limit=2)
            assert p1["total"] == 3
            assert [i["session_id"] for i in p1["items"]] == ["sess-tie-b", "sess-tie-a"]
            assert p1["next_cursor"] is not None

            tie_a = p1["items"][1]
            assert tie_a["project_name"] is None
            assert tie_a["models"] == ["model-a", "model-z"]
            assert tie_a["cost"] == {"USD": 0.0}
            assert tie_a["api_equivalent_cost"] == {"USD": pytest.approx(0.15)}
            assert tie_a["subscription_calls"] == 1
            assert tie_a["unpriced_calls"] == 0

            p2 = await repo.list_agent_sessions(limit=2, cursor=UsageSessionCursor.decode(p1["next_cursor"]))
            assert p2["total"] == 3
            assert [i["session_id"] for i in p2["items"]] == ["sess-early"]
            assert p2["next_cursor"] is None

            past_end = await repo.list_agent_sessions(
                limit=2,
                cursor=UsageSessionCursor(last_started_at=T0 - timedelta(days=1), session_id="a"),
            )
            assert past_end == {"items": [], "next_cursor": None, "total": 3}


class TestSummary:
    async def test_daily_cost_only_lists_priced_primary_currency_media(self, db_factory, usage_app):
        async with db_factory() as session:
            session.add_all(
                [
                    agent_call("s", 1, "demo", LIVE_PROVIDER, billing_mode="subscription", cost_amount=null()),
                    generation_call(cost_amount=null(), unpriced_reason="no_entry"),
                    generation_call(currency="EUR", cost_amount=0.5),
                    generation_call(started_at=T0 + timedelta(days=1), cost_amount=0.0),
                    generation_call(started_at=T0 + timedelta(days=2), cost_amount=1.000012),
                ]
            )
            await session.commit()

        summary = TestClient(usage_app(db_factory)).get("/api/v1/usage/summary").json()

        assert summary["primary_currency"] == "USD"
        missing, zero, paid = summary["daily"]
        assert missing["cost_by_media_type"] == {}
        assert missing["subscription_calls"] == missing["unpriced_calls"] == 1
        assert zero["cost_by_media_type"] == {"image": 0}
        assert paid["cost_by_media_type"] == {"image": 1.000012}

    async def test_attention_counts_generation_calls_only(self, db_factory, usage_app):
        async with db_factory() as session:
            session.add_all(
                [
                    generation_call(segment_id=f"S{index}", started_at=T0 + timedelta(minutes=index))
                    for index in range(10)
                ]
                + [
                    agent_call(
                        "sess-x", 20 + index, "deepseek-chat", "agent-1", status=CallStatus.FAILED, segment_id="S1"
                    )
                    for index in range(6)
                ]
            )
            await session.commit()

        summary = TestClient(usage_app(db_factory)).get("/api/v1/usage/summary").json()

        assert summary["kpi"]["failed"] == 6
        assert summary["attention"] == []
