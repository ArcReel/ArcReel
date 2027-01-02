"""`GET /usage/summary` 的路由缝：KPI 口径、时区切天、构成表、需要关注与筛选候选值。"""

import random
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import null, update

from lib.backends.providers import CallPurpose, CallStatus
from lib.billing.usage_summary import (
    MAX_BREAKDOWN_ROWS,
    MAX_DAILY_BUCKETS,
    UsageFilterOptions,
    UsageWindowTooWideError,
    build_summary,
    build_summary_from_aggregates,
)
from lib.db.models.api_call import ApiCall
from lib.db.repositories.usage_repo import SettlementInput, UsageFilters, UsageRepository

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
    async def test_subscription_decision_calls(self, summary_client, db_factory):
        async with db_factory() as session:
            call_id = await seed_call(session, media_type="decision")
            await session.execute(update(ApiCall).where(ApiCall.id == call_id).values(billing_mode="subscription"))
            await session.commit()

        subscription = summary_client.get("/api/v1/usage/summary").json()["subscription"]
        assert subscription["decision_calls"] == 1
        assert subscription["media_calls"] == 1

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

    async def test_fetch_usage_totals_sql_matches_python_aggregate_usage(self, db_factory):
        """SQL GROUP BY totals match aggregate_usage(fetch_summary_rows) across currencies, zeros, nulls, and billing modes."""
        from sqlalchemy import null

        from lib.billing.usage_summary import aggregate_usage
        from lib.db.repositories.usage_repo import UsageFilters

        async with db_factory() as session:
            session.add_all(
                [
                    ApiCall(
                        project_name="alpha",
                        call_type="image",
                        model="m1",
                        provider="gemini",
                        status=CallStatus.SUCCESS,
                        started_at=DAY,
                        cost_amount=1.25,
                        currency="USD",
                        billing_mode="metered",
                    ),
                    ApiCall(
                        project_name="alpha",
                        call_type="video",
                        model="m2",
                        provider="ark",
                        status=CallStatus.FAILED,
                        started_at=DAY,
                        cost_amount=3.5,
                        currency="CNY",
                        billing_mode="metered",
                    ),
                    ApiCall(
                        project_name="alpha",
                        call_type="image",
                        model="m1",
                        provider="gemini",
                        status=CallStatus.SUCCESS,
                        started_at=DAY,
                        cost_amount=0.0,
                        currency="EUR",
                        billing_mode="metered",
                    ),
                    ApiCall(
                        project_name="alpha",
                        call_type="image",
                        model="m1",
                        provider="gemini",
                        status=CallStatus.CANCELLED,
                        started_at=DAY,
                        cost_amount=null(),
                        currency="USD",
                        billing_mode="metered",
                    ),
                    ApiCall(
                        project_name="alpha",
                        call_type="text",
                        model="claude",
                        provider="agent-1",
                        status=CallStatus.SUCCESS,
                        started_at=DAY,
                        cost_amount=null(),
                        api_equivalent_cost=0.42,
                        currency="USD",
                        billing_mode="subscription",
                    ),
                    ApiCall(
                        project_name="alpha",
                        call_type="image",
                        model="m1",
                        provider="gemini",
                        status=CallStatus.PENDING,
                        started_at=DAY,
                        cost_amount=99.0,
                        currency="USD",
                        billing_mode="metered",
                    ),
                    ApiCall(
                        project_name="other",
                        call_type="image",
                        model="m1",
                        provider="gemini",
                        status=CallStatus.SUCCESS,
                        started_at=DAY,
                        cost_amount=50.0,
                        currency="USD",
                        billing_mode="metered",
                    ),
                ]
            )
            await session.commit()

        async with db_factory() as session:
            repo = UsageRepository(session)
            flt = UsageFilters(project_name="alpha")
            sql_totals = await repo.fetch_usage_totals(filters=flt)
            py_totals = aggregate_usage(await repo.fetch_summary_rows(filters=flt)).to_dict()
            assert sql_totals == py_totals
            assert sql_totals == {
                "calls": 5,
                "success": 3,
                "failed": 1,
                "cancelled": 1,
                "unpriced_calls": 1,
                "subscription_calls": 1,
                "success_rate": 0.75,
                "cost": {"CNY": 3.5, "USD": 1.25},
                "api_equivalent_cost": {"USD": 0.42},
            }

            empty_totals = await repo.fetch_usage_totals(filters=UsageFilters(project_name="nonexistent"))
            assert empty_totals == aggregate_usage([]).to_dict()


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


class TestSummarySqlPushdownParity:
    """差分一致性：SQL 下推聚合与逐行拉回 Python 聚合必须在所有维度、时区、筛选与边界上完全一致。"""

    async def test_edge_cases_and_timezones_match_python_reference(self, db_factory):
        no_opts = UsageFilterOptions(projects=[], providers=[], models=[])
        # Spanning DST spring-forward (2026-03-08 07:00 UTC) and fall-back (2026-11-01 06:00 UTC),
        # half-hour/45-min midnight boundaries, >50 projects (overflow), multiple currencies,
        # subscription vs metered, unpriced vs zero, global/endpoint_trial scopes,
        # agent sessions, pending rows, and consecutive failure streaks (with cancelled + timestamp ties).
        tie_ts = datetime(2026, 3, 8, 6, 59, 59, 999999, tzinfo=UTC)
        calls: list[ApiCall] = [
            # 1. DST boundary microsecond precision (America/New_York spring forward at 2026-03-08 07:00:00Z)
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="m-img",
                provider="gemini",
                status=CallStatus.SUCCESS,
                started_at=datetime(2026, 3, 8, 4, 59, 59, 999999, tzinfo=UTC),
                cost_amount=0.1234567,
                currency="USD",
                billing_mode="metered",
            ),
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="m-img",
                provider="gemini",
                status=CallStatus.SUCCESS,
                started_at=datetime(2026, 3, 8, 5, 0, 0, 0, tzinfo=UTC),
                cost_amount=0.0,
                currency="USD",
                billing_mode="metered",
            ),
            # Asia/Kolkata (+05:30) midnight boundary: 18:29:59.999999Z vs 18:30:00Z
            ApiCall(
                project_name="alpha",
                call_type="video",
                model="m-vid",
                provider="ark",
                status=CallStatus.SUCCESS,
                started_at=datetime(2026, 3, 10, 18, 29, 59, 999999, tzinfo=UTC),
                cost_amount=1.5,
                currency="CNY",
                billing_mode="metered",
            ),
            ApiCall(
                project_name="alpha",
                call_type="video",
                model="m-vid",
                provider="ark",
                status=CallStatus.SUCCESS,
                started_at=datetime(2026, 3, 10, 18, 30, 0, 0, tzinfo=UTC),
                cost_amount=null(),
                currency="USD",
                billing_mode="metered",
            ),
            # Fall-back boundary (America/New_York fall-back at 2026-11-01 06:00:00Z)
            ApiCall(
                project_name="alpha",
                call_type="audio",
                model="m-aud",
                provider="openai",
                status=CallStatus.SUCCESS,
                started_at=datetime(2026, 11, 1, 3, 59, 59, 999999, tzinfo=UTC),
                cost_amount=0.4,
                currency="USD",
                billing_mode="metered",
            ),
            ApiCall(
                project_name="alpha",
                call_type="audio",
                model="m-aud",
                provider="openai",
                status=CallStatus.SUCCESS,
                started_at=datetime(2026, 11, 1, 4, 0, 0, 0, tzinfo=UTC),
                cost_amount=0.6,
                currency="EUR",
                billing_mode="metered",
            ),
            # 2. Global & endpoint_trial scopes (project_name=None)
            ApiCall(
                scope_kind="global",
                project_name=None,
                call_type="text",
                model="m-txt",
                provider="gemini",
                status=CallStatus.SUCCESS,
                started_at=datetime(2026, 4, 1, 12, 0, tzinfo=UTC),
                cost_amount=0.2,
                currency="USD",
                billing_mode="metered",
            ),
            ApiCall(
                scope_kind="endpoint_trial",
                project_name=None,
                call_type="image",
                model="m-img",
                provider="gemini",
                status=CallStatus.FAILED,
                started_at=datetime(2026, 4, 1, 12, 1, tzinfo=UTC),
                cost_amount=null(),
                currency="USD",
                billing_mode="metered",
            ),
            # 3. Subscription plane across all 5 media types + agent providers (merged in provider/model breakdown)
            *[
                ApiCall(
                    project_name="alpha",
                    call_type=mt,
                    model=f"sub-{mt}",
                    provider="agent-1" if mt == "text" else "gemini",
                    purpose=CallPurpose.ASSISTANT_SESSION if mt == "text" else CallPurpose.GENERATION_TASK,
                    status=CallStatus.SUCCESS,
                    started_at=datetime(2026, 5, 1, 10, idx, tzinfo=UTC),
                    cost_amount=null(),
                    api_equivalent_cost=0.15 * (idx + 1),
                    currency="USD" if idx % 2 == 0 else "EUR",
                    billing_mode="subscription",
                    input_tokens=100 * (idx + 1),
                    output_tokens=20 * (idx + 1),
                    cache_read_tokens=50 if idx % 2 == 0 else None,
                    cache_write_5m_tokens=10,
                    cache_write_1h_tokens=5 if idx % 2 == 1 else None,
                )
                for idx, mt in enumerate(("text", "image", "video", "audio", "decision"))
            ],
            # Second agent provider + failed agent calls with segment_id (must stay out of attention!)
            *[
                ApiCall(
                    project_name="alpha",
                    call_type="text",
                    model="sub-text",
                    provider="agent-2",
                    purpose=CallPurpose.ASSISTANT_SESSION,
                    segment_id="seg-agent",
                    status=CallStatus.FAILED,
                    error_code="rate_limited",
                    started_at=datetime(2026, 5, 2, 10, idx, tzinfo=UTC),
                    cost_amount=0.1,
                    currency="USD",
                    billing_mode="metered",
                )
                for idx in range(5)
            ],
            # 4. Pending rows (must be completely excluded)
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="m-img",
                provider="gemini",
                segment_id="seg-streak",
                status=CallStatus.PENDING,
                started_at=datetime(2026, 6, 1, 12, 0, tzinfo=UTC),
                cost_amount=999.0,
                currency="USD",
                billing_mode="metered",
            ),
            # 5. Consecutive failures:
            # 5a. Trailing streak with CANCELLED in middle & at end (must NOT break or count)
            ApiCall(
                project_name="alpha",
                call_type="video",
                model="bad-model",
                provider="bad-prov",
                segment_id="seg-streak",
                status=CallStatus.SUCCESS,
                started_at=datetime(2026, 5, 10, 10, 0, tzinfo=UTC),
                cost_amount=0.5,
                currency="USD",
            ),
            ApiCall(
                project_name="alpha",
                call_type="video",
                model="bad-model",
                provider="bad-prov",
                segment_id="seg-streak",
                status=CallStatus.FAILED,
                error_code="timeout",
                started_at=datetime(2026, 5, 10, 10, 1, tzinfo=UTC),
                cost_amount=0.0,
                currency="USD",
            ),
            ApiCall(
                project_name="alpha",
                call_type="video",
                model="bad-model",
                provider="bad-prov",
                segment_id="seg-streak",
                status=CallStatus.CANCELLED,
                started_at=datetime(2026, 5, 10, 10, 2, tzinfo=UTC),
                cost_amount=0.0,
                currency="USD",
            ),
            ApiCall(
                project_name="alpha",
                call_type="video",
                model="bad-model",
                provider="bad-prov",
                segment_id="seg-streak",
                status=CallStatus.FAILED,
                error_code="quota_exceeded",
                started_at=datetime(2026, 5, 10, 10, 3, tzinfo=UTC),
                cost_amount=0.0,
                currency="USD",
            ),
            ApiCall(
                project_name="alpha",
                call_type="video",
                model="bad-model",
                provider="bad-prov",
                segment_id="seg-streak",
                status=CallStatus.CANCELLED,
                started_at=datetime(2026, 5, 10, 10, 4, tzinfo=UTC),
                cost_amount=0.0,
                currency="USD",
            ),
            # 5b. Streak broken by later SUCCESS (must NOT appear)
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="m-img",
                provider="gemini",
                segment_id="seg-recovered",
                status=CallStatus.FAILED,
                error_code="err1",
                started_at=datetime(2026, 5, 11, 10, 0, tzinfo=UTC),
                cost_amount=0.0,
                currency="USD",
            ),
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="m-img",
                provider="gemini",
                segment_id="seg-recovered",
                status=CallStatus.FAILED,
                error_code="err2",
                started_at=datetime(2026, 5, 11, 10, 1, tzinfo=UTC),
                cost_amount=0.0,
                currency="USD",
            ),
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="m-img",
                provider="gemini",
                segment_id="seg-recovered",
                status=CallStatus.SUCCESS,
                started_at=datetime(2026, 5, 11, 10, 2, tzinfo=UTC),
                cost_amount=0.1,
                currency="USD",
            ),
            # 5c. Timestamp tie broken by id; latest id has error_code=None (must stay None, not fallback to older code)
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="bad-model",
                provider="bad-prov",
                segment_id="seg-tie",
                status=CallStatus.FAILED,
                error_code="older_err",
                started_at=tie_ts,
                cost_amount=0.0,
                currency="USD",
            ),
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="bad-model",
                provider="bad-prov",
                segment_id="seg-tie",
                status=CallStatus.FAILED,
                error_code=None,
                started_at=tie_ts,
                cost_amount=0.0,
                currency="USD",
            ),
            # 5d. Same-timestamp SUCCESS with higher id breaks preceding FAILEDs
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="m-img",
                provider="gemini",
                segment_id="seg-tie-ok",
                status=CallStatus.FAILED,
                error_code="e1",
                started_at=tie_ts,
                cost_amount=0.0,
                currency="USD",
            ),
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="m-img",
                provider="gemini",
                segment_id="seg-tie-ok",
                status=CallStatus.FAILED,
                error_code="e2",
                started_at=tie_ts,
                cost_amount=0.0,
                currency="USD",
            ),
            ApiCall(
                project_name="alpha",
                call_type="image",
                model="m-img",
                provider="gemini",
                segment_id="seg-tie-ok",
                status=CallStatus.SUCCESS,
                started_at=tie_ts,
                cost_amount=0.0,
                currency="USD",
            ),
            # 6. > MAX_BREAKDOWN_ROWS distinct projects to exercise overflow merging
            *[
                ApiCall(
                    project_name=f"proj-{idx:03d}",
                    call_type="image",
                    model="m-img",
                    provider="gemini",
                    status=CallStatus.SUCCESS,
                    started_at=datetime(2026, 4, 15, 8, 0, tzinfo=UTC) + timedelta(minutes=idx),
                    cost_amount=None if idx % 3 == 0 else 0.05,
                    currency="USD" if idx % 2 == 0 else "CNY",
                    billing_mode="subscription" if idx % 5 == 0 else "metered",
                    api_equivalent_cost=0.03 if idx % 5 == 0 else None,
                )
                for idx in range(MAX_BREAKDOWN_ROWS + 8)
            ],
        ]
        async with db_factory() as session:
            session.add_all(calls)
            await session.commit()

        timezones = [
            UTC,
            ZoneInfo("Asia/Shanghai"),
            ZoneInfo("Asia/Kolkata"),
            ZoneInfo("America/New_York"),
            ZoneInfo("Australia/Lord_Howe"),
            ZoneInfo("Pacific/Chatham"),
        ]
        filter_cases = [
            UsageFilters(),
            UsageFilters(project_name="alpha"),
            UsageFilters(scope_kind="global"),
            UsageFilters(providers=("bad-prov",)),
            UsageFilters(models=("m-vid",)),
            UsageFilters(media_types=("video",)),
            UsageFilters(
                since=datetime(2026, 3, 8, 5, 0, tzinfo=UTC),
                until=datetime(2026, 5, 15, 0, 0, tzinfo=UTC),
            ),
            UsageFilters(since=datetime(2026, 5, 1, 0, 0, tzinfo=UTC)),
            UsageFilters(until=datetime(2026, 4, 2, 0, 0, tzinfo=UTC)),
            UsageFilters(
                since=datetime(2026, 6, 1, 0, 0, tzinfo=UTC),
                until=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
            ),
            UsageFilters(project_name="nonexistent"),
            UsageFilters(agent=True),
            UsageFilters(agent=False),
        ]

        async with db_factory() as session:
            repo = UsageRepository(session)
            for tz in timezones:
                agg = await repo.fetch_summary_aggregates(filters=UsageFilters(), tz=tz)
                sql_res = build_summary_from_aggregates(agg, tz=tz, since=None, until=None, filter_options=no_opts)
                py_rows = await repo.fetch_summary_rows(filters=UsageFilters())
                py_res = build_summary(py_rows, tz=tz, since=None, until=None, filter_options=no_opts)
                assert sql_res == py_res, f"Mismatch for tz={tz}"

            ny = ZoneInfo("America/New_York")
            for flt in filter_cases:
                agg = await repo.fetch_summary_aggregates(filters=flt, tz=ny)
                sql_res = build_summary_from_aggregates(
                    agg, tz=ny, since=flt.since, until=flt.until, filter_options=no_opts
                )
                py_rows = await repo.fetch_summary_rows(filters=flt)
                py_res = build_summary(py_rows, tz=ny, since=flt.since, until=flt.until, filter_options=no_opts)
                assert sql_res == py_res, f"Mismatch for filters={flt}"

    async def test_randomized_dataset_parity(self, db_factory):
        """随机多币种、多状态、多时区数据集的 SQL 聚合与 Python 基准逐字段一致。"""
        rng = random.Random(20260308)
        base = datetime(2026, 3, 1, 0, 0, tzinfo=UTC)
        statuses = (CallStatus.SUCCESS, CallStatus.FAILED, CallStatus.CANCELLED, CallStatus.PENDING)
        currencies = ("USD", "CNY", "EUR")
        media_types = ("text", "image", "video", "audio", "decision")
        providers = ("gemini", "ark", "openai", "agent-1", "agent-2")
        models = ("m1", "m2", "m3", "m4")

        rows: list[ApiCall] = []
        for _ in range(300):
            provider = rng.choice(providers)
            is_agent = provider.startswith("agent-")
            bmode = "subscription" if rng.random() < 0.25 else "metered"
            cost_pick = rng.random()
            cost_val = (
                None
                if bmode == "subscription" or cost_pick < 0.2
                else (0.0 if cost_pick < 0.4 else round(rng.uniform(0.01, 2.5), 4))
            )
            equiv_val = round(rng.uniform(0.01, 1.0), 4) if bmode == "subscription" and rng.random() < 0.7 else None
            scope_kind = rng.choice(("project", "project", "project", "global", "endpoint_trial"))
            project_name = f"p-{rng.randint(0, 12)}" if scope_kind == "project" else None
            segment_id = f"s-{rng.randint(0, 20)}" if scope_kind == "project" and rng.random() < 0.75 else None
            rows.append(
                ApiCall(
                    scope_kind=scope_kind,
                    project_name=project_name,
                    call_type=rng.choice(media_types),
                    model=rng.choice(models),
                    provider=provider,
                    purpose=CallPurpose.ASSISTANT_SESSION if is_agent else CallPurpose.GENERATION_TASK,
                    segment_id=segment_id,
                    status=rng.choices(statuses, weights=(55, 25, 10, 10))[0],
                    error_code=rng.choice((None, "timeout", "rate_limited")),
                    started_at=base + timedelta(seconds=rng.randint(0, 20 * 86400)),
                    cost_amount=null() if cost_val is None else cost_val,
                    api_equivalent_cost=equiv_val,
                    currency=rng.choice(currencies),
                    billing_mode=bmode,
                    input_tokens=rng.randint(0, 5000) if bmode == "subscription" else None,
                    output_tokens=rng.randint(0, 1000) if bmode == "subscription" else None,
                    cache_read_tokens=rng.randint(0, 500) if bmode == "subscription" else None,
                    cache_write_5m_tokens=rng.randint(0, 200) if bmode == "subscription" else None,
                    cache_write_1h_tokens=rng.randint(0, 200) if bmode == "subscription" else None,
                )
            )

        async with db_factory() as session:
            session.add_all(rows)
            await session.commit()

        no_opts = UsageFilterOptions(projects=[], providers=[], models=[])
        async with db_factory() as session:
            repo = UsageRepository(session)
            for tz in (UTC, ZoneInfo("America/New_York"), ZoneInfo("Asia/Kolkata")):
                agg = await repo.fetch_summary_aggregates(filters=UsageFilters(), tz=tz)
                sql_res = build_summary_from_aggregates(agg, tz=tz, since=None, until=None, filter_options=no_opts)
                py_res = build_summary(
                    await repo.fetch_summary_rows(filters=UsageFilters()),
                    tz=tz,
                    since=None,
                    until=None,
                    filter_options=no_opts,
                )
                assert sql_res == py_res

    async def test_window_cap_boundary_on_sql_pushdown(self, db_factory):
        """数据跨度恰好等于 MAX_DAILY_BUCKETS 时放行，超过 1 天即拒绝。"""
        no_opts = UsageFilterOptions(projects=[], providers=[], models=[])
        anchor = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
        async with db_factory() as session:
            await seed_call(session, started_at=anchor)

        async with db_factory() as session:
            repo = UsageRepository(session)
            ok_since = anchor - timedelta(days=MAX_DAILY_BUCKETS - 1)
            agg = await repo.fetch_summary_aggregates(filters=UsageFilters(since=ok_since), tz=UTC)
            body = build_summary_from_aggregates(agg, tz=UTC, since=ok_since, until=None, filter_options=no_opts)
            assert len(body["daily"]) == MAX_DAILY_BUCKETS

            too_wide_since = anchor - timedelta(days=MAX_DAILY_BUCKETS)
            agg2 = await repo.fetch_summary_aggregates(filters=UsageFilters(since=too_wide_since), tz=UTC)
            with pytest.raises(UsageWindowTooWideError):
                build_summary_from_aggregates(agg2, tz=UTC, since=too_wide_since, until=None, filter_options=no_opts)

            # Half-open data span >> MAX_DAILY_BUCKETS rejected early before daily query
            very_old_since = anchor - timedelta(days=MAX_DAILY_BUCKETS + 500)
            with pytest.raises(UsageWindowTooWideError):
                await repo.fetch_summary_aggregates(filters=UsageFilters(since=very_old_since), tz=UTC)

    async def test_only_unpriced_and_only_pending_parity(self, db_factory):
        """全部未定价（primary_currency=None）与全部 pending 场景下 SQL 聚合与 Python 基准完全一致。"""
        no_opts = UsageFilterOptions(projects=[], providers=[], models=[])
        async with db_factory() as session:
            session.add_all(
                [
                    ApiCall(
                        project_name="unpriced-only",
                        call_type="image",
                        model="m1",
                        provider="gemini",
                        status=CallStatus.SUCCESS,
                        started_at=DAY,
                        cost_amount=null(),
                        currency="USD",
                        billing_mode="metered",
                    ),
                    ApiCall(
                        project_name="unpriced-only",
                        call_type="text",
                        model="m2",
                        provider="agent-1",
                        purpose=CallPurpose.ASSISTANT_SESSION,
                        status=CallStatus.SUCCESS,
                        started_at=DAY + timedelta(hours=1),
                        cost_amount=null(),
                        currency="USD",
                        billing_mode="subscription",
                    ),
                    ApiCall(
                        project_name="pending-only",
                        call_type="image",
                        model="m1",
                        provider="gemini",
                        status=CallStatus.PENDING,
                        started_at=DAY,
                        cost_amount=10.0,
                        currency="USD",
                        billing_mode="metered",
                    ),
                ]
            )
            await session.commit()

        async with db_factory() as session:
            repo = UsageRepository(session)
            for project in ("unpriced-only", "pending-only"):
                flt = UsageFilters(project_name=project)
                agg = await repo.fetch_summary_aggregates(filters=flt, tz=UTC)
                sql_res = build_summary_from_aggregates(agg, tz=UTC, since=None, until=None, filter_options=no_opts)
                py_res = build_summary(
                    await repo.fetch_summary_rows(filters=flt), tz=UTC, since=None, until=None, filter_options=no_opts
                )
                assert sql_res == py_res
                assert sql_res["primary_currency"] is None
