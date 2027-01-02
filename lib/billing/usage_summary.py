"""`GET /usage/summary` 的纯聚合：轻投影调用行或 SQL 预聚合行 → KPI、日桶、构成与需要关注。

切天、补零桶、主币种与两类异常判定都在这里完成——聚合不碰数据库也不碰 HTTP，因此边界
（时区跨日、并列币种、Wilson 下界、末尾连续失败）可直接以行列表或预聚合行驱动。
"""

import math
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from typing import Literal, TypedDict

from arcreel_catalog_core import MEDIA_TYPES
from lib.backends.providers import CallStatus

MAX_BREAKDOWN_ROWS = 50
MAX_ATTENTION_ITEMS = 20
MIN_ATTENTION_FAILED = 2
WILSON_Z_95 = 1.959963984540054
MAX_DAILY_BUCKETS = 3660
_ROUND_DIGITS = 6


class UsageWindowTooWideError(ValueError):
    """请求的 since / until 展开的日桶数超过 ``MAX_DAILY_BUCKETS``。"""


@dataclass(frozen=True, slots=True)
class UsageSummaryRow:
    """一次调用在汇总里用得到的全部字段；仓储的轻投影按此形状取行。"""

    id: int
    project_name: str | None
    media_type: str
    provider: str
    model: str
    status: str
    started_at: datetime
    cost_amount: float | None
    currency: str
    segment_id: str | None
    error_code: str | None
    agent: bool = False
    scope_kind: str = "project"
    billing_mode: str = "metered"
    api_equivalent_cost: float | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True, slots=True)
class UsageFilterOptions:
    """筛选候选值：取全表 distinct，不随本次筛选变化。"""

    projects: list[str]
    providers: list[tuple[str, str]]
    models: list[tuple[str, str]]


@dataclass(frozen=True, slots=True)
class UsageDimensionRow:
    """SQL 按维度预聚合的一行：覆盖 KPI、订阅平面、三维度构成与失败率异常。"""

    scope_kind: str
    project_name: str | None
    agent: bool
    provider: str
    model: str
    currency: str
    row_count: int
    success: int
    failed: int
    cancelled: int
    unpriced: int
    subscription_calls: int
    metered_cost: float
    equivalent_cost: float
    sub_text_calls: int
    sub_image_calls: int
    sub_video_calls: int
    sub_audio_calls: int
    sub_decision_calls: int
    sub_input_tokens: int
    sub_output_tokens: int
    sub_cache_read_tokens: int
    sub_cache_write_tokens: int
    min_started_at: datetime | None
    max_started_at: datetime | None


@dataclass(frozen=True, slots=True)
class UsageDailyRow:
    """SQL 按本地日与媒体类型预聚合的一行。"""

    day: date
    media_type: str
    success: int
    failed: int
    cancelled: int
    unpriced: int
    subscription_calls: int
    priced_cost: float | None


@dataclass(frozen=True, slots=True)
class UsageConsecutiveFailureRow:
    """SQL 窗口函数筛出的末尾连续失败段（长度 ≥ ``MIN_ATTENTION_FAILED``）。"""

    project_name: str
    media_type: str
    segment_id: str
    count: int
    first_failed_at: datetime
    last_failed_at: datetime
    last_error_code: str | None


@dataclass(frozen=True, slots=True)
class UsageSummaryAggregates:
    """仓储 SQL 预聚合产出的三组结果；供 :func:`build_summary_from_aggregates` 组装响应。"""

    dimensions: list[UsageDimensionRow]
    daily: list[UsageDailyRow]
    consecutive_failures: list[UsageConsecutiveFailureRow]


def wilson_lower_bound(failures: int, total: int, z: float = WILSON_Z_95) -> float:
    """失败率的 Wilson 置信下界。

    小样本上比裸失败率保守得多——3 次里失败 2 次的下界只有 0.2 左右，不会因为一两次失败就
    把一个刚开始用的模型报成异常。
    """
    if total <= 0:
        return 0.0
    p = failures / total
    denominator = 1 + z * z / total
    centre = p + z * z / (2 * total)
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    return max(0.0, (centre - margin) / denominator)


def _as_utc(value: datetime) -> datetime:
    """无时区的时刻按 UTC 解释：SQLite 取回的 DateTime 列不带 tzinfo。"""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _local_date(value: datetime, tz: tzinfo) -> date:
    return _as_utc(value).astimezone(tz).date()


def _iso_utc(value: datetime) -> str:
    return _as_utc(value).astimezone(UTC).isoformat()


def _utc_offset_seconds(dt: datetime, tz: tzinfo) -> int:
    offset = dt.astimezone(tz).utcoffset()
    return int(offset.total_seconds()) if offset is not None else 0


def utc_offset_segments(
    tz: tzinfo,
    start: datetime,
    end: datetime,
) -> tuple[tuple[tuple[datetime, int], ...], int]:
    """返回 ``tz`` 在 ``[start, end]`` 内的精确 UTC 偏移分段 ``(transitions, final_offset_seconds)``。

    每条 ``(bound_utc, offset_before_bound)`` 表示 ``started_at < bound_utc`` 使用 ``offset_before_bound``；
    不落入任何跳变前区间的使用 ``final_offset_seconds``。用于把任意 IANA 时区（含 DST、半小时/45 分钟偏移）
    精确下推到 SQLite / PostgreSQL 的本地日分组表达式。
    """
    start_utc = _as_utc(start).astimezone(UTC).replace(microsecond=0)
    end_utc = _as_utc(end).astimezone(UTC).replace(microsecond=0)
    if end_utc < start_utc:
        end_utc = start_utc
    off_curr = _utc_offset_seconds(start_utc, tz)
    if isinstance(tz, timezone) or start_utc == end_utc:
        return (), off_curr

    max_utc = datetime.max.replace(tzinfo=UTC)
    probe_end = end_utc if end_utc >= max_utc - timedelta(seconds=1) else end_utc + timedelta(seconds=1)
    step = timedelta(days=1)
    transitions: list[tuple[datetime, int]] = []
    t_prev = start_utc
    while t_prev < probe_end:
        t_next = probe_end if probe_end - t_prev <= step else t_prev + step
        off_next = _utc_offset_seconds(t_next, tz)
        if off_next != off_curr:
            lo = 0
            hi = int((t_next - t_prev).total_seconds())
            while lo + 1 < hi:
                mid = (lo + hi) // 2
                if _utc_offset_seconds(t_prev + timedelta(seconds=mid), tz) == off_curr:
                    lo = mid
                else:
                    hi = mid
            t_trans = t_prev + timedelta(seconds=hi)
            transitions.append((t_trans, off_curr))
            off_curr = _utc_offset_seconds(t_trans, tz)
            t_prev = t_trans
            continue
        t_prev = t_next
    return tuple(transitions), off_curr


@dataclass
class _CallCounts:
    """各维度共用的终态调用计数；pending 行在取行时已被排除。"""

    success: int = 0
    failed: int = 0
    cancelled: int = 0
    unpriced: int = 0
    subscription_calls: int = 0

    def record_call(self, row: UsageSummaryRow) -> float | None:
        """计入调用次数，返回可累加的按量金额，保留实际零价。"""
        if row.status == CallStatus.SUCCESS:
            self.success += 1
        elif row.status == CallStatus.FAILED:
            self.failed += 1
        elif row.status == CallStatus.CANCELLED:
            self.cancelled += 1
        if row.billing_mode == "subscription":
            self.subscription_calls += 1
            return None
        if row.cost_amount is None:
            self.unpriced += 1
        return row.cost_amount

    def counts_dict(self) -> dict[str, int]:
        return {
            "success": self.success,
            "failed": self.failed,
            "cancelled": self.cancelled,
            "unpriced_calls": self.unpriced,
            "subscription_calls": self.subscription_calls,
        }


@dataclass
class _StatsAccumulator(_CallCounts):
    cost: dict[str, float] = field(default_factory=dict)
    equivalent_cost: dict[str, float] = field(default_factory=lambda: defaultdict(float))

    def add(self, row: UsageSummaryRow) -> None:
        amount = self.record_call(row)
        if amount is not None and amount > 0:
            self.cost[row.currency] = self.cost.get(row.currency, 0.0) + amount
        if row.billing_mode == "subscription" and row.api_equivalent_cost is not None and row.api_equivalent_cost > 0:
            self.equivalent_cost[row.currency] += row.api_equivalent_cost

    def add_dimension(self, row: UsageDimensionRow) -> None:
        self.success += row.success
        self.failed += row.failed
        self.cancelled += row.cancelled
        self.unpriced += row.unpriced
        self.subscription_calls += row.subscription_calls
        if row.metered_cost > 0:
            self.cost[row.currency] = self.cost.get(row.currency, 0.0) + row.metered_cost
        if row.equivalent_cost > 0:
            self.equivalent_cost[row.currency] += row.equivalent_cost

    @property
    def calls(self) -> int:
        return self.success + self.failed + self.cancelled

    def rounded_equivalent_cost(self) -> dict[str, float]:
        return {currency: round(amount, _ROUND_DIGITS) for currency, amount in sorted(self.equivalent_cost.items())}

    def to_dict(self) -> dict[str, object]:
        decided = self.success + self.failed
        return {
            "calls": self.calls,
            **self.counts_dict(),
            "success_rate": round(self.success / decided, _ROUND_DIGITS) if decided else None,
            "cost": {currency: round(amount, _ROUND_DIGITS) for currency, amount in sorted(self.cost.items())},
            "api_equivalent_cost": self.rounded_equivalent_cost(),
        }


def _primary_currency(cost: dict[str, float]) -> str | None:
    """汇总金额最大的币种；并列时优先 USD，再按字母序。"""
    if not cost:
        return None
    top = max(cost.values())
    tied = sorted(currency for currency, amount in cost.items() if amount == top)
    return "USD" if "USD" in tied else tied[0]


def validate_explicit_window(
    *,
    tz: tzinfo,
    since: datetime | None,
    until: datetime | None,
) -> tuple[date | None, date | None]:
    """校验显式起止时刻对应的本地日边界；两端都给定时先于查库拦截超宽窗口。"""
    since_day = _local_date(since, tz) if since else None
    until_day = _local_date(until - timedelta(microseconds=1), tz) if until else None
    if since_day and until_day:
        _check_bucket_count(since_day, until_day)
    return since_day, until_day


def _window_from_dates(
    local_dates: Sequence[date],
    *,
    tz: tzinfo,
    since: datetime | None,
    until: datetime | None,
) -> tuple[date, date] | None:
    """本地日窗口 [首日, 末日]（两端含）；期间内没有可聚合的行时为 None。

    窗口超过 ``MAX_DAILY_BUCKETS`` 天抛 ``UsageWindowTooWideError``：桶数由调用方的两个时刻
    直接决定，不能让它无上界地摊开。两端都显式给定时先于行校验，结果不随数据有无而变。
    """
    since_day, until_day = validate_explicit_window(tz=tz, since=since, until=until)
    if not local_dates:
        return None
    first = since_day or min(local_dates)
    last = until_day or max(local_dates)
    if first > last:
        return None
    _check_bucket_count(first, last)
    return first, last


def _window(
    rows: list[UsageSummaryRow],
    *,
    tz: tzinfo,
    since: datetime | None,
    until: datetime | None,
) -> tuple[date, date] | None:
    return _window_from_dates([_local_date(row.started_at, tz) for row in rows], tz=tz, since=since, until=until)


def _check_bucket_count(first: date, last: date) -> None:
    if (last - first).days + 1 > MAX_DAILY_BUCKETS:
        raise UsageWindowTooWideError(f"窗口 {first} ~ {last} 超过 {MAX_DAILY_BUCKETS} 个日桶")


def _emit_daily_buckets(
    counts: dict[date, _CallCounts],
    costs: dict[date, dict[str, float]],
    window: tuple[date, date],
) -> list[dict[str, object]]:
    first, last = window
    buckets: list[dict[str, object]] = []
    day = first
    while day <= last:
        buckets.append(
            {
                "date": day.isoformat(),
                **counts[day].counts_dict(),
                # 只列有主币种报价的媒体类型；缺项和实际零价含义不同。
                "cost_by_media_type": {media: round(amount, _ROUND_DIGITS) for media, amount in costs[day].items()},
            }
        )
        day += timedelta(days=1)
    return buckets


def _daily_buckets(
    rows: list[UsageSummaryRow],
    *,
    tz: tzinfo,
    window: tuple[date, date],
    primary_currency: str | None,
) -> list[dict[str, object]]:
    counts: dict[date, _CallCounts] = defaultdict(_CallCounts)
    costs: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for row in rows:
        day = _local_date(row.started_at, tz)
        amount = counts[day].record_call(row)
        if amount is not None and row.currency == primary_currency and row.media_type in MEDIA_TYPES:
            costs[day][row.media_type] += amount
    return _emit_daily_buckets(counts, costs, window)


def _daily_buckets_from_rows(
    daily_rows: list[UsageDailyRow],
    *,
    window: tuple[date, date],
) -> list[dict[str, object]]:
    counts: dict[date, _CallCounts] = defaultdict(_CallCounts)
    costs: dict[date, dict[str, float]] = defaultdict(dict)
    for row in daily_rows:
        bucket = counts[row.day]
        bucket.success += row.success
        bucket.failed += row.failed
        bucket.cancelled += row.cancelled
        bucket.unpriced += row.unpriced
        bucket.subscription_calls += row.subscription_calls
        if row.priced_cost is not None and row.media_type in MEDIA_TYPES:
            day_costs = costs[row.day]
            day_costs[row.media_type] = day_costs.get(row.media_type, 0.0) + row.priced_cost
    return _emit_daily_buckets(counts, costs, window)


def _finalize_breakdown(
    grouped: dict[tuple[str, ...], _StatsAccumulator],
    *,
    fields_of: Callable[[tuple[str, ...]], dict[str, object]],
) -> dict[str, object]:
    ordered = sorted(grouped.items(), key=lambda item: (-item[1].calls, item[0]))
    listed = ordered[:MAX_BREAKDOWN_ROWS]
    overflow = ordered[MAX_BREAKDOWN_ROWS:]

    result: dict[str, object] = {"rows": [{**fields_of(key), **stats.to_dict()} for key, stats in listed]}
    if overflow:
        merged = _StatsAccumulator()
        for _, stats in overflow:
            merged.success += stats.success
            merged.failed += stats.failed
            merged.cancelled += stats.cancelled
            merged.unpriced += stats.unpriced
            merged.subscription_calls += stats.subscription_calls
            for currency, amount in stats.equivalent_cost.items():
                merged.equivalent_cost[currency] += amount
            for currency, amount in stats.cost.items():
                merged.cost[currency] = merged.cost.get(currency, 0.0) + amount
        result["other"] = {"groups": len(overflow), **merged.to_dict()}
    else:
        result["other"] = None
    return result


def _breakdown_dimension(
    rows: list[UsageSummaryRow],
    *,
    key_of: Callable[[UsageSummaryRow], tuple[str, ...]],
    fields_of: Callable[[tuple[str, ...]], dict[str, object]],
) -> dict[str, object]:
    grouped: dict[tuple[str, ...], _StatsAccumulator] = {}
    for row in rows:
        grouped.setdefault(key_of(row), _StatsAccumulator()).add(row)
    return _finalize_breakdown(grouped, fields_of=fields_of)


def _breakdown_dimension_from_aggregates(
    dimensions: list[UsageDimensionRow],
    *,
    key_of: Callable[[UsageDimensionRow], tuple[str, ...]],
    fields_of: Callable[[tuple[str, ...]], dict[str, object]],
) -> dict[str, object]:
    grouped: dict[tuple[str, ...], _StatsAccumulator] = {}
    for row in dimensions:
        grouped.setdefault(key_of(row), _StatsAccumulator()).add_dimension(row)
    return _finalize_breakdown(grouped, fields_of=fields_of)


_AGENT_MARK = "1"
_GENERATION_MARK = "0"


def _breakdown(rows: list[UsageSummaryRow]) -> dict[str, object]:
    """三个维度的构成。

    供应商与模型两个维度里，Agent 记录各合并成一项（``agent=True``，不带具体的供应商）：它们的
    供应商是每条 Agent 凭证一个 ``agent-<凭证 id>``，逐个列出会与生成调用的供应商混在一起，而这里
    关心的是 Agent 整体的占比；按凭证拆开看在「Agent 会话」视图里筛选。
    """
    return {
        "project": _breakdown_dimension(
            rows,
            key_of=lambda row: (row.scope_kind, row.project_name or row.scope_kind),
            fields_of=lambda key: {"project_name": key[1] if key[0] == "project" else None, "scope_kind": key[0]},
        ),
        "provider": _breakdown_dimension(
            rows,
            key_of=lambda row: (_AGENT_MARK, "") if row.agent else (_GENERATION_MARK, row.provider),
            fields_of=lambda key: {"provider": key[1], "agent": key[0] == _AGENT_MARK},
        ),
        "model": _breakdown_dimension(
            rows,
            key_of=lambda row: (
                (_AGENT_MARK, "", row.model) if row.agent else (_GENERATION_MARK, row.provider, row.model)
            ),
            fields_of=lambda key: {"provider": key[1], "model": key[2], "agent": key[0] == _AGENT_MARK},
        ),
    }


def _breakdown_from_aggregates(dimensions: list[UsageDimensionRow]) -> dict[str, object]:
    return {
        "project": _breakdown_dimension_from_aggregates(
            dimensions,
            key_of=lambda row: (row.scope_kind, row.project_name or row.scope_kind),
            fields_of=lambda key: {"project_name": key[1] if key[0] == "project" else None, "scope_kind": key[0]},
        ),
        "provider": _breakdown_dimension_from_aggregates(
            dimensions,
            key_of=lambda row: (_AGENT_MARK, "") if row.agent else (_GENERATION_MARK, row.provider),
            fields_of=lambda key: {"provider": key[1], "agent": key[0] == _AGENT_MARK},
        ),
        "model": _breakdown_dimension_from_aggregates(
            dimensions,
            key_of=lambda row: (
                (_AGENT_MARK, "", row.model) if row.agent else (_GENERATION_MARK, row.provider, row.model)
            ),
            fields_of=lambda key: {"provider": key[1], "model": key[2], "agent": key[0] == _AGENT_MARK},
        ),
    }


class _FailureRate(TypedDict):
    type: Literal["failure_rate"]
    provider: str
    model: str | None
    success: int
    failed: int
    failure_rate: float
    overall_failure_rate: float


class _ConsecutiveFailures(TypedDict):
    type: Literal["consecutive_failures"]
    project_name: str
    media_type: str
    segment_id: str
    count: int
    first_failed_at: str
    last_failed_at: str
    last_error_code: str | None


def _build_failure_rate_items(
    by_provider: dict[str, list[int]],
    by_model: dict[tuple[str, str], list[int]],
    *,
    total_success: int,
    total_failed: int,
) -> list[_FailureRate]:
    decided = total_success + total_failed
    overall = total_failed / decided if decided else 0.0

    def _triggered(success: int, failed: int) -> bool:
        return failed >= MIN_ATTENTION_FAILED and wilson_lower_bound(failed, success + failed) > overall

    flagged_providers = {provider for provider, (ok, bad) in by_provider.items() if _triggered(ok, bad)}
    items: list[_FailureRate] = [
        {
            "type": "failure_rate",
            "provider": provider,
            "model": None,
            "success": by_provider[provider][0],
            "failed": by_provider[provider][1],
            "failure_rate": round(by_provider[provider][1] / (by_provider[provider][0] + by_provider[provider][1]), 6),
            "overall_failure_rate": round(overall, 6),
        }
        for provider in sorted(flagged_providers)
    ]
    items.extend(
        {
            "type": "failure_rate",
            "provider": provider,
            "model": model,
            "success": ok,
            "failed": bad,
            "failure_rate": round(bad / (ok + bad), 6),
            "overall_failure_rate": round(overall, 6),
        }
        for (provider, model), (ok, bad) in sorted(by_model.items())
        if provider not in flagged_providers and _triggered(ok, bad)
    )
    return items


def _failure_rate_attention(rows: list[UsageSummaryRow]) -> list[_FailureRate]:
    """失败率偏高：分组失败率的 Wilson 95% 下界高于总体失败率，且分组失败 ≥ 2 次。"""
    by_provider: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_model: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    total_success = 0
    total_failed = 0
    for row in rows:
        if row.status == CallStatus.SUCCESS:
            index = 0
        elif row.status == CallStatus.FAILED:
            index = 1
        else:
            continue
        by_provider[row.provider][index] += 1
        by_model[(row.provider, row.model)][index] += 1
        total_success += index == 0
        total_failed += index == 1
    return _build_failure_rate_items(by_provider, by_model, total_success=total_success, total_failed=total_failed)


def _failure_rate_attention_from_aggregates(dimensions: list[UsageDimensionRow]) -> list[_FailureRate]:
    by_provider: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_model: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    total_success = 0
    total_failed = 0
    for row in dimensions:
        if row.agent or (row.success == 0 and row.failed == 0):
            continue
        by_provider[row.provider][0] += row.success
        by_provider[row.provider][1] += row.failed
        by_model[(row.provider, row.model)][0] += row.success
        by_model[(row.provider, row.model)][1] += row.failed
        total_success += row.success
        total_failed += row.failed
    return _build_failure_rate_items(by_provider, by_model, total_success=total_success, total_failed=total_failed)


def _consecutive_failure_attention(rows: list[UsageSummaryRow]) -> list[_ConsecutiveFailures]:
    """同一目标连续失败：期间内末尾连续失败 ≥ 2 次且之后没有成功。

    目标键是 (项目, 媒体类型, 分镜)，没有分镜的调用不参与——「同一个分镜反复生成不出来」才是
    用户要看的信号。已取消的调用既不计数也不打断连续段：那是用户自己的操作，不是失败证据。
    """
    grouped: dict[tuple[str, str, str], list[UsageSummaryRow]] = defaultdict(list)
    for row in rows:
        if row.project_name and row.segment_id:
            grouped[(row.project_name, row.media_type, row.segment_id)].append(row)

    items: list[_ConsecutiveFailures] = []
    for (project_name, media_type, segment_id), group in sorted(grouped.items()):
        run: list[UsageSummaryRow] = []
        for row in sorted(group, key=lambda item: (_as_utc(item.started_at), item.id), reverse=True):
            if row.status == CallStatus.CANCELLED:
                continue
            if row.status != CallStatus.FAILED:
                break
            run.append(row)
        if len(run) < MIN_ATTENTION_FAILED:
            continue
        run.reverse()
        items.append(
            {
                "type": "consecutive_failures",
                "project_name": project_name,
                "media_type": media_type,
                "segment_id": segment_id,
                "count": len(run),
                "first_failed_at": _iso_utc(run[0].started_at),
                "last_failed_at": _iso_utc(run[-1].started_at),
                "last_error_code": run[-1].error_code,
            }
        )
    return items


def _failure_count(item: _FailureRate | _ConsecutiveFailures) -> int:
    return item["failed"] if item["type"] == "failure_rate" else item["count"]


def _attention(rows: list[UsageSummaryRow]) -> list[_FailureRate | _ConsecutiveFailures]:
    rows = [row for row in rows if not row.agent]
    items = _failure_rate_attention(rows) + _consecutive_failure_attention(rows)

    return sorted(items, key=lambda item: (-_failure_count(item), repr(item)))[:MAX_ATTENTION_ITEMS]


def _attention_from_aggregates(
    dimensions: list[UsageDimensionRow],
    consecutive_failures: list[UsageConsecutiveFailureRow],
) -> list[_FailureRate | _ConsecutiveFailures]:
    consecutive_items: list[_ConsecutiveFailures] = [
        {
            "type": "consecutive_failures",
            "project_name": row.project_name,
            "media_type": row.media_type,
            "segment_id": row.segment_id,
            "count": row.count,
            "first_failed_at": _iso_utc(row.first_failed_at),
            "last_failed_at": _iso_utc(row.last_failed_at),
            "last_error_code": row.last_error_code,
        }
        for row in consecutive_failures
        if row.count >= MIN_ATTENTION_FAILED
    ]
    items: list[_FailureRate | _ConsecutiveFailures] = [
        *_failure_rate_attention_from_aggregates(dimensions),
        *consecutive_items,
    ]
    return sorted(items, key=lambda item: (-_failure_count(item), repr(item)))[:MAX_ATTENTION_ITEMS]


def _subscription_plane_from_aggregates(
    dimensions: list[UsageDimensionRow],
    kpi: _StatsAccumulator,
) -> dict[str, object]:
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    text_calls = 0
    image_calls = 0
    video_calls = 0
    audio_calls = 0
    decision_calls = 0
    for row in dimensions:
        input_tokens += row.sub_input_tokens
        output_tokens += row.sub_output_tokens
        cache_read_tokens += row.sub_cache_read_tokens
        cache_write_tokens += row.sub_cache_write_tokens
        text_calls += row.sub_text_calls
        image_calls += row.sub_image_calls
        video_calls += row.sub_video_calls
        audio_calls += row.sub_audio_calls
        decision_calls += row.sub_decision_calls
    media_calls = image_calls + video_calls + audio_calls + decision_calls
    return {
        "calls": kpi.subscription_calls,
        "text_calls": text_calls,
        "media_calls": media_calls,
        "image_calls": image_calls,
        "video_calls": video_calls,
        "audio_calls": audio_calls,
        "decision_calls": decision_calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "api_equivalent_cost": kpi.rounded_equivalent_cost(),
    }


def summarize_dimension_bounds(
    dimensions: list[UsageDimensionRow],
) -> tuple[_StatsAccumulator, str | None, datetime | None, datetime | None, int]:
    """从维度预聚合行算一次 KPI、主币种、时间跨度与非 Agent 失败总数。"""
    kpi = _StatsAccumulator()
    min_started_at: datetime | None = None
    max_started_at: datetime | None = None
    non_agent_failed = 0
    for row in dimensions:
        kpi.add_dimension(row)
        if not row.agent:
            non_agent_failed += row.failed
        if row.min_started_at is not None:
            row_min = _as_utc(row.min_started_at)
            if min_started_at is None or row_min < min_started_at:
                min_started_at = row_min
        if row.max_started_at is not None:
            row_max = _as_utc(row.max_started_at)
            if max_started_at is None or row_max > max_started_at:
                max_started_at = row_max
    return kpi, _primary_currency(kpi.cost), min_started_at, max_started_at, non_agent_failed


def build_summary_from_aggregates(
    aggregates: UsageSummaryAggregates,
    *,
    tz: tzinfo,
    since: datetime | None,
    until: datetime | None,
    filter_options: UsageFilterOptions,
) -> dict[str, object]:
    """把 SQL 预聚合行组装成与 :func:`build_summary` 完全一致的 `/usage/summary` 响应体。"""
    kpi, primary_currency, _, _, _ = summarize_dimension_bounds(aggregates.dimensions)
    window = _window_from_dates([row.day for row in aggregates.daily], tz=tz, since=since, until=until)

    return {
        "range": {"since": window[0].isoformat(), "until": window[1].isoformat()} if window else None,
        "primary_currency": primary_currency,
        "kpi": kpi.to_dict(),
        "subscription": _subscription_plane_from_aggregates(aggregates.dimensions, kpi),
        "daily": _daily_buckets_from_rows(aggregates.daily, window=window) if window else [],
        "breakdown": _breakdown_from_aggregates(aggregates.dimensions),
        "attention": _attention_from_aggregates(aggregates.dimensions, aggregates.consecutive_failures),
        "filter_options": {
            "projects": filter_options.projects,
            "providers": [{"provider": provider, "label": label} for provider, label in filter_options.providers],
            "models": [{"provider": provider, "model": model} for provider, model in filter_options.models],
        },
    }


def _subscription_plane(rows: list[UsageSummaryRow], kpi: _StatsAccumulator) -> dict[str, object]:
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    cache_write_tokens = 0
    text_calls = 0
    image_calls = 0
    video_calls = 0
    audio_calls = 0
    decision_calls = 0
    for row in rows:
        if row.billing_mode != "subscription":
            continue
        input_tokens += row.input_tokens
        output_tokens += row.output_tokens
        cache_read_tokens += row.cache_read_tokens
        cache_write_tokens += row.cache_write_tokens
        if row.media_type == "text":
            text_calls += 1
        elif row.media_type == "image":
            image_calls += 1
        elif row.media_type == "video":
            video_calls += 1
        elif row.media_type == "audio":
            audio_calls += 1
        elif row.media_type == "decision":
            decision_calls += 1
    media_calls = image_calls + video_calls + audio_calls + decision_calls
    return {
        "calls": kpi.subscription_calls,
        "text_calls": text_calls,
        "media_calls": media_calls,
        "image_calls": image_calls,
        "video_calls": video_calls,
        "audio_calls": audio_calls,
        "decision_calls": decision_calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "api_equivalent_cost": kpi.rounded_equivalent_cost(),
    }


def aggregate_usage(rows: list[UsageSummaryRow]) -> _StatsAccumulator:
    """汇总已结束的调用，供用量页与项目费用工具共用。"""
    kpi = _StatsAccumulator()
    for row in rows:
        kpi.add(row)
    return kpi


def build_summary(
    rows: list[UsageSummaryRow],
    *,
    tz: tzinfo,
    since: datetime | None,
    until: datetime | None,
    filter_options: UsageFilterOptions,
) -> dict[str, object]:
    """把期间内的轻投影行聚成一份 `/usage/summary` 响应体。

    ``rows`` 已按筛选与期间取好且不含 pending；``filter_options`` 取自全表，不随筛选变化。
    """
    kpi = aggregate_usage(rows)
    primary_currency = _primary_currency(kpi.cost)
    window = _window(rows, tz=tz, since=since, until=until)

    return {
        "range": {"since": window[0].isoformat(), "until": window[1].isoformat()} if window else None,
        "primary_currency": primary_currency,
        "kpi": kpi.to_dict(),
        "subscription": _subscription_plane(rows, kpi),
        "daily": _daily_buckets(rows, tz=tz, window=window, primary_currency=primary_currency) if window else [],
        "breakdown": _breakdown(rows),
        "attention": _attention(rows),
        "filter_options": {
            "projects": filter_options.projects,
            "providers": [{"provider": provider, "label": label} for provider, label in filter_options.providers],
            "models": [{"provider": provider, "model": model} for provider, model in filter_options.models],
        },
    }
