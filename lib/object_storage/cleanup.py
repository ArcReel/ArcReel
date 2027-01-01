"""对象存储及公网中转副本的清理时钟。"""

from datetime import UTC, datetime, timedelta

_RETRY_BASE = timedelta(minutes=5)
_RETRY_CAP = timedelta(hours=6)


def retry_delay(attempts: int) -> timedelta:
    return min(_RETRY_BASE * (2 ** min(max(attempts - 1, 0), 16)), _RETRY_CAP)


def aware(value: datetime) -> datetime:
    """SQLite 读回的时间不带时区，按 UTC 补上。"""
    return value if value.tzinfo else value.replace(tzinfo=UTC)
