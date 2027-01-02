"""`lib.billing.usage_summary` 的聚合边界：Wilson 下界、桶窗口的半开右端、需要关注的排序与上限。

契约判据在路由缝（`tests/unit/server/routers/test_usage_router_summary.py`），这里只补
那些用 HTTP 造数据代价过高、或需要精确数值锚点的边界。
"""

from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite

from lib.backends.providers import CallStatus
from lib.billing.usage_summary import (
    MAX_ATTENTION_ITEMS,
    MAX_BREAKDOWN_ROWS,
    MAX_DAILY_BUCKETS,
    UsageFilterOptions,
    UsageSummaryRow,
    UsageWindowTooWideError,
    build_summary,
    utc_offset_segments,
    wilson_lower_bound,
)

NO_OPTIONS = UsageFilterOptions(projects=[], providers=[], models=[])
BASE = datetime(2026, 3, 1, 6, 0, tzinfo=UTC)


def row(
    *,
    index: int = 0,
    status: CallStatus = CallStatus.SUCCESS,
    started_at: datetime = BASE,
    project_name: str = "alpha",
    media_type: str = "image",
    provider: str = "gemini",
    model: str = "flash",
    cost_amount: float | None = 0.0,
    currency: str = "USD",
    segment_id: str | None = None,
) -> UsageSummaryRow:
    return UsageSummaryRow(
        id=index,
        project_name=project_name,
        media_type=media_type,
        provider=provider,
        model=model,
        status=status,
        started_at=started_at,
        cost_amount=cost_amount,
        currency=currency,
        segment_id=segment_id,
        error_code=None,
    )


def summarize(rows, *, tz=UTC, since=None, until=None) -> dict[str, Any]:
    return build_summary(rows, tz=tz, since=since, until=until, filter_options=NO_OPTIONS)


class TestWilsonLowerBound:
    @pytest.mark.parametrize(
        ("failures", "total", "expected"),
        [(0, 0, 0.0), (0, 10, 0.0), (5, 5, 0.5655), (8, 10, 0.4902), (1, 2, 0.0945), (50, 100, 0.4038)],
    )
    def test_known_anchors(self, failures, total, expected):
        """小样本上的下界远低于裸失败率，样本变大后向裸失败率收敛。"""
        assert wilson_lower_bound(failures, total) == pytest.approx(expected, abs=5e-4)


class TestWindow:
    def test_until_at_local_midnight_excludes_that_day(self):
        """右端是半开的：正好落在本地日零点时不为当天开桶。"""
        body = summarize([row(started_at=BASE)], until=datetime(2026, 3, 2, tzinfo=UTC))
        assert body["range"] == {"since": "2026-03-01", "until": "2026-03-01"}

    def test_until_inside_a_day_keeps_that_day(self):
        body = summarize([row(started_at=BASE)], until=datetime(2026, 3, 2, 9, 0, tzinfo=UTC))
        assert body["range"] == {"since": "2026-03-01", "until": "2026-03-02"}

    def test_since_is_cut_in_the_requested_timezone(self):
        body = summarize(
            [row(started_at=BASE)],
            tz=ZoneInfo("America/New_York"),
            since=datetime(2026, 3, 1, 3, 0, tzinfo=UTC),
        )
        assert body["range"] == {"since": "2026-02-28", "until": "2026-03-01"}
        assert [bucket["date"] for bucket in body["daily"]] == ["2026-02-28", "2026-03-01"]

    def test_naive_started_at_is_read_as_utc(self):
        """SQLite 取回的时刻不带 tzinfo，按 UTC 解释而不是本地时钟。"""
        body = summarize([row(started_at=datetime(2026, 3, 1, 23, 30))], tz=ZoneInfo("Asia/Shanghai"))
        assert body["range"] == {"since": "2026-03-02", "until": "2026-03-02"}

    def test_window_at_the_bucket_cap_is_still_served(self):
        since = BASE - timedelta(days=MAX_DAILY_BUCKETS - 1)
        body = summarize([row(started_at=BASE)], since=since)
        assert len(body["daily"]) == MAX_DAILY_BUCKETS

    def test_window_beyond_the_bucket_cap_is_rejected(self):
        """桶数由调用方的两个时刻直接决定，超过上限拒绝而不是同步铺出海量零桶。"""
        since = BASE - timedelta(days=MAX_DAILY_BUCKETS)
        with pytest.raises(UsageWindowTooWideError):
            summarize([row(started_at=BASE)], since=since)

    def test_explicit_window_beyond_the_cap_is_rejected_even_without_rows(self):
        """两端显式给定的超宽窗口不随数据有无而变：没有行也一样拒绝。"""
        with pytest.raises(UsageWindowTooWideError):
            summarize([], since=datetime(1900, 1, 1, tzinfo=UTC), until=datetime(2100, 1, 1, tzinfo=UTC))

    def test_half_open_window_without_rows_is_empty(self):
        """只给一端时窗口由数据补齐；没有行就没有窗口，range 为 null。"""
        body = summarize([], since=datetime(1900, 1, 1, tzinfo=UTC))
        assert body["range"] is None
        assert body["daily"] == []


class TestAttentionOrdering:
    def test_capped_at_twenty_by_failure_count(self):
        """需要关注按失败次数降序截断，留下的是最严重的那些。"""
        rows = [
            row(
                index=segment * 100 + occurrence,
                status=CallStatus.FAILED,
                segment_id=f"seg-{segment:02d}",
                started_at=BASE + timedelta(minutes=occurrence),
            )
            for segment in range(25)
            for occurrence in range(2 + segment % 5)
        ]
        attention = summarize(rows)["attention"]
        assert len(attention) == MAX_ATTENTION_ITEMS
        counts = [item["count"] for item in attention if item["type"] == "consecutive_failures"]
        assert counts == sorted(counts, reverse=True)
        assert min(counts) >= 3

    def test_cost_is_summed_across_statuses_and_rounded(self):
        """终态行只要计了费就进参考费用，取消行的零费用不改变结果。"""
        rows = [
            row(index=1, status=CallStatus.SUCCESS, cost_amount=0.1234567),
            row(index=2, status=CallStatus.FAILED, cost_amount=0.0000017),
            row(index=3, status=CallStatus.CANCELLED, cost_amount=0.0),
        ]
        assert summarize(rows)["kpi"]["cost"] == {"USD": 0.123458}

    def test_unpriced_rows_stay_out_of_every_cost_total(self):
        """费用为 NULL（未定价）的行不报错，也不进合计、构成与日桶金额；混合 NULL、0 与正数。"""
        rows = [
            row(index=1, cost_amount=None, provider="ark", model="a"),
            row(index=2, cost_amount=0.0, provider="ark", model="a"),
            row(index=3, cost_amount=0.5, provider="ark", model="a"),
            row(index=4, cost_amount=None, provider="gemini", model="b"),
        ]
        body = summarize(rows)

        assert body["kpi"]["calls"] == 4
        assert body["kpi"]["cost"] == {"USD": 0.5}
        assert body["primary_currency"] == "USD"
        assert body["daily"][0]["cost_by_media_type"]["image"] == 0.5
        by_provider = {item["provider"]: item for item in body["breakdown"]["provider"]["rows"]}
        assert by_provider["ark"]["cost"] == {"USD": 0.5}
        assert by_provider["gemini"]["calls"] == 1
        assert by_provider["gemini"]["cost"] == {}

    def test_unpriced_calls_are_counted_apart_from_zero_cost_calls(self):
        """未定价的调用另计次数：0 元的调用已定价，不在其中；构成表与列表外的余量同口径。"""
        rows = [
            row(index=1, cost_amount=None, provider="ark", model="a"),
            row(index=2, cost_amount=None, provider="ark", model="a", status=CallStatus.FAILED),
            row(index=3, cost_amount=0.0, provider="ark", model="a"),
            row(index=4, cost_amount=0.5, provider="gemini", model="b"),
        ]
        body = summarize(rows)

        assert body["kpi"]["unpriced_calls"] == 2
        by_provider = {item["provider"]: item for item in body["breakdown"]["provider"]["rows"]}
        assert by_provider["ark"]["unpriced_calls"] == 2
        assert by_provider["gemini"]["unpriced_calls"] == 0

    def test_overflow_group_carries_the_unpriced_count(self):
        rows = [
            row(index=index, project_name=f"p{index:03d}", cost_amount=None if index % 2 else 1.0)
            for index in range(MAX_BREAKDOWN_ROWS + 4)
        ]
        other = summarize(rows)["breakdown"]["project"]["other"]

        assert other["groups"] == 4
        assert other["unpriced_calls"] == 2

    def test_only_unpriced_rows_have_no_primary_currency(self):
        body = summarize([row(index=1, cost_amount=None), row(index=2, cost_amount=None)])
        assert body["primary_currency"] is None
        assert body["kpi"]["cost"] == {}


def test_subscription_stats_include_estimates_in_kpi_groups_and_overflow():
    rows = [row(project_name=f"p{i:02d}") for i in range(MAX_BREAKDOWN_ROWS)]
    for project, currency, amount in [("aa", "USD", 1.0), ("za", "EUR", 0.5), ("zb", "USD", None)]:
        rows.append(
            replace(
                row(project_name=project, currency=currency), billing_mode="subscription", api_equivalent_cost=amount
            )
        )
    summary = summarize(rows)
    assert summary["kpi"]["subscription_calls"] == 3
    assert summary["kpi"]["api_equivalent_cost"] == {"USD": 1.0, "EUR": 0.5}
    project = summary["breakdown"]["project"]
    assert project["rows"][0]["subscription_calls"] == 1
    assert project["rows"][0]["api_equivalent_cost"] == {"USD": 1.0}
    assert project["other"]["subscription_calls"] == 2
    assert project["other"]["api_equivalent_cost"] == {"EUR": 0.5}


type BillingSample = tuple[int, int, int, bool, str, str, int | None]
_GROUP = st.integers(0, 60)
_BILLING_SAMPLE = st.tuples(
    _GROUP,
    _GROUP,
    _GROUP,
    st.booleans(),
    st.sampled_from(["metered", "subscription"]),
    st.sampled_from(["USD", "CNY", "EUR"]),
    st.one_of(st.none(), st.integers(0, 100)),
)


@pytest.mark.invariant
@given(
    samples=st.lists(_BILLING_SAMPLE, min_size=1, max_size=25),
    extra_groups=st.one_of(st.just(0), st.integers(48, 65)),
)
@example(
    samples=[
        (0, 2, 3, True, "subscription", "USD", 25),
        (1, 0, 2, False, "subscription", "CNY", None),
        (0, 1, 1, False, "metered", "CNY", 37),
        (1, 1, 3, True, "metered", "USD", None),
        (0, 1, 5, False, "metered", "EUR", 15),
    ],
    extra_groups=55,
)
def test_subscription_counts_and_cash_match_independent_groups(samples: list[BillingSample], extra_groups: int):
    overflow_samples: list[BillingSample] = []
    for n in range(extra_groups):
        _, _, _, _, mode, currency, cents = samples[n % len(samples)]
        group = 100 + n
        overflow_samples.append((group, group, group, False, mode, currency, cents))
    samples = [*samples, *overflow_samples]
    rows = [
        replace(
            row(
                index=i,
                project_name=f"p{project}",
                provider=f"v{provider}",
                model=f"m{model}",
                currency=currency,
                cost_amount=None if cents is None else cents / 100,
            ),
            agent=agent,
            billing_mode=mode,
        )
        for i, (project, provider, model, agent, mode, currency, cents) in enumerate(samples)
    ]
    summary = summarize(rows)
    cash_cents = Counter()
    for _, _, _, _, mode, currency, cents in samples:
        if mode == "metered" and cents:
            cash_cents[currency] += cents
    assert summary["kpi"]["cost"] == {currency: cents / 100 for currency, cents in cash_cents.items()}
    assert summary["kpi"]["unpriced_calls"] == sum(
        mode == "metered" and cents is None for _, _, _, _, mode, _, cents in samples
    )
    subscriptions = [item for item in rows if item.billing_mode == "subscription"]
    assert summary["subscription"]["calls"] == summary["kpi"]["subscription_calls"] == len(subscriptions)

    for dimension, fields in [
        ("project", ("project_name",)),
        ("provider", ("provider", "agent")),
        ("model", ("provider", "agent", "model")),
    ]:
        counts = Counter(
            tuple("" if field == "provider" and item.agent else getattr(item, field) for field in fields)
            for item in subscriptions
        )
        table = summary["breakdown"][dimension]
        for detail in table["rows"]:
            key = tuple(detail[field] for field in fields)
            assert detail["subscription_calls"] == counts.pop(key, 0)
        other = table["other"]
        assert (other["subscription_calls"] if other else 0) == sum(counts.values())


def test_decision_cost_and_subscription_calls():
    body = summarize(
        [
            row(media_type="decision", cost_amount=0.25),
            replace(row(media_type="decision"), billing_mode="subscription", input_tokens=50),
        ]
    )
    assert body["daily"][0]["cost_by_media_type"]["decision"] == 0.25
    assert body["subscription"]["decision_calls"] == 1
    assert body["subscription"]["input_tokens"] == 50


class TestUtcOffsetSegmentsAndDialects:
    @pytest.mark.parametrize(
        ("tz", "start", "end", "expected_min_transitions"),
        [
            (UTC, datetime(2025, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC), 0),
            (
                timezone(timedelta(hours=5, minutes=30)),
                datetime(2025, 1, 1, tzinfo=UTC),
                datetime(2027, 1, 1, tzinfo=UTC),
                0,
            ),
            (ZoneInfo("Asia/Kolkata"), datetime(2025, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC), 0),
            (ZoneInfo("Asia/Kathmandu"), datetime(2025, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC), 0),
            (ZoneInfo("America/New_York"), datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 12, 31, tzinfo=UTC), 2),
            (ZoneInfo("Australia/Lord_Howe"), datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 12, 31, tzinfo=UTC), 2),
            (ZoneInfo("Pacific/Chatham"), datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 12, 31, tzinfo=UTC), 2),
            (ZoneInfo("America/Havana"), datetime(2025, 1, 1, tzinfo=UTC), datetime(2025, 12, 31, tzinfo=UTC), 2),
            (ZoneInfo("Pacific/Apia"), datetime(2011, 12, 28, tzinfo=UTC), datetime(2012, 1, 3, tzinfo=UTC), 1),
        ],
    )
    def test_segments_match_zoneinfo_around_every_transition(self, tz, start, end, expected_min_transitions):
        transitions, final_offset = utc_offset_segments(tz, start, end)
        assert len(transitions) >= expected_min_transitions

        def local_day(ts: datetime):
            for bound, offset in transitions:
                if ts < bound:
                    return (ts + timedelta(seconds=offset)).date()
            return (ts + timedelta(seconds=final_offset)).date()

        probe_points = [start, end]
        for bound, _ in transitions:
            probe_points.extend(
                bound + delta
                for delta in (
                    timedelta(seconds=-1),
                    timedelta(microseconds=-1),
                    timedelta(0),
                    timedelta(microseconds=1),
                    timedelta(seconds=1),
                )
            )

        for ts in probe_points:
            assert local_day(ts) == ts.astimezone(tz).date()

    @pytest.mark.parametrize(
        "tz",
        [UTC, ZoneInfo("Asia/Kolkata"), ZoneInfo("America/New_York")],
    )
    def test_local_day_sql_expr_compiles_for_sqlite_and_postgresql(self, tz):
        from lib.db.repositories.usage_repo import _local_day_sql_expr

        start = datetime(2026, 1, 1, tzinfo=UTC)
        end = datetime(2026, 12, 31, tzinfo=UTC)

        sqlite_expr = _local_day_sql_expr("sqlite", tz=tz, start=start, end=end)
        sqlite_sql = str(select(sqlite_expr).compile(dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}))
        assert "date(substr(api_calls.started_at, 1, 19)" in sqlite_sql.lower()
        if tz == ZoneInfo("America/New_York"):
            assert "unixepoch(substr(api_calls.started_at, 1, 19))" in sqlite_sql.lower()

        pg_expr = _local_day_sql_expr("postgresql", tz=tz, start=start, end=end)
        pg_sql = str(select(pg_expr).compile(dialect=postgresql.asyncpg.dialect()))
        assert "timezone(" in pg_sql.lower()
        assert "as date" in pg_sql.lower()
