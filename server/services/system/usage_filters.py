"""调用统计查询的时间边界校验与多值筛选解析。"""

from datetime import UTC, datetime

from lib.db.base import as_utc
from lib.infra.api_errors import UnprocessableError

_EARLIEST_INSTANT = datetime(1, 1, 2, tzinfo=UTC)
_LATEST_INSTANT = datetime(9999, 12, 30, tzinfo=UTC)


def utc_instant(value: datetime | None) -> datetime | None:
    """时间参数换算到 UTC；落在可表示区间之外的时刻 422，而不是在换算或折日时溢出成 500。"""
    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if not _EARLIEST_INSTANT <= aware <= _LATEST_INSTANT:
        raise UnprocessableError("usage_time_out_of_range")
    return as_utc(value)


def multi(value: str | None) -> tuple[str, ...]:
    """逗号分隔的多选参数；空串与纯空白项丢弃，整体为空表示该维度不筛。"""
    if not value:
        return ()
    return tuple(item.strip() for item in value.split(",") if item.strip())


__all__ = ["multi", "utc_instant"]
