"""`GET /usage/summary` 的路由缝：KPI 口径、时区切天、构成表、需要关注与筛选候选值。"""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from lib.backends.providers import CallStatus
from lib.db.models.api_call import ApiCall
from lib.db.repositories.usage_repo import SettlementInput, UsageRepository

DAY = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


async def seed_call(
    session,
    *,
    started_at: datetime = DAY,
    project_name: str = "alpha",
    media_type: str = "image",
    provider: str = "gemini",
    model: str = "flash",
    status: CallStatus = CallStatus.SUCCESS,
    cost: float = 0.0,
    currency: str = "USD",
    segment_id: str | None = None,
    error_code: str | None = None,
) -> int:
    """经仓储落一条真实调用行；``started_at`` 与 ``error_code`` 事后按行更新。"""
    repo = UsageRepository(session)
    call_id = await repo.start_call(
        project_name=project_name,
        call_type=media_type,
        model=model,
        provider=provider,
        segment_id=segment_id,
    )
    if status is not CallStatus.PENDING:
        await repo.finish_call(
            call_id,
            status=status,
            settlement=SettlementInput(cost_amount=cost, currency=currency),
        )
    await session.execute(
        update(ApiCall).where(ApiCall.id == call_id).values(started_at=started_at, error_code=error_code)
    )
    await session.commit()
    return call_id


@pytest.fixture
def summary_client(db_factory, usage_app) -> TestClient:
    return TestClient(usage_app(db_factory))


class TestSummaryKpi:
    async def test_kpi_counts_terminal_calls_and_skips_pending(self, summary_client, db_factory):
        """调用次数 = 成功 + 失败 + 已取消；pending 不进聚合，失败行的费用照样计入。"""
        async with db_factory() as session:
            await seed_call(session, status=CallStatus.SUCCESS, cost=1.0)
            await seed_call(session, status=CallStatus.FAILED, cost=0.5)
            await seed_call(session, status=CallStatus.CANCELLED)
            await seed_call(session, status=CallStatus.PENDING)

        kpi = summary_client.get("/api/v1/usage/summary").json()["kpi"]
        assert kpi == {
            "calls": 3,
            "success": 1,
            "failed": 1,
            "cancelled": 1,
            "success_rate": 0.5,
            "cost": {"USD": 1.5},
            "api_equivalent_cost": {},
            "unpriced_calls": 0,
            "subscription_calls": 0,
        }


class TestSummaryDailyBuckets:
    @pytest.mark.parametrize(
        ("tz", "expected"),
        [("UTC", "2026-03-01"), ("Asia/Shanghai", "2026-03-02"), ("America/New_York", "2026-03-01")],
    )
    async def test_local_day_follows_timezone(self, summary_client, db_factory, tz, expected):
        """跨 UTC 日界的调用按 tz 落在本地日。"""
        async with db_factory() as session:
            await seed_call(session, started_at=datetime(2026, 3, 1, 23, 30, tzinfo=UTC))

        body = summary_client.get(f"/api/v1/usage/summary?tz={tz}").json()
        assert [bucket["date"] for bucket in body["daily"]] == [expected]
        assert body["range"] == {"since": expected, "until": expected}

    async def test_unknown_timezone_is_rejected(self, summary_client):
        response = summary_client.get("/api/v1/usage/summary?tz=Mars/Olympus")
        assert response.status_code == 422
        assert response.json()["detail"] == "未知的 IANA 时区名，请检查 tz 参数"

    async def test_oversized_window_is_rejected(self, summary_client, db_factory):
        """since / until 展开的日桶超过上限时 422，而不是同步铺出几百万个零桶。"""
        async with db_factory() as session:
            await seed_call(session)

        response = summary_client.get("/api/v1/usage/summary?since=1900-01-01T00:00:00Z&until=2100-01-01T00:00:00Z")
        assert response.status_code == 422
        assert response.json()["detail"] == "统计时间范围过大，请缩小起止时刻后重试"

    def test_unrepresentable_instant_is_rejected(self, summary_client):
        """落在可表示区间之外的时刻 422：半开右端减一微秒不能在 datetime 的下界上溢出。"""
        response = summary_client.get("/api/v1/usage/summary?until=0001-01-01T00:00:00Z")
        assert response.status_code == 422
        assert response.json()["detail"] == "起止时刻超出可表示的时间范围，请检查后重试"
