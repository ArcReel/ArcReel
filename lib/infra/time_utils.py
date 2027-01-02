from datetime import UTC, datetime


def parse_iso_utc(value: object, *, assume_utc: bool = True) -> datetime | None:
    """缺少时区的旧时间戳默认视为 UTC，严格模式下忽略。"""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC) if assume_utc else None
        return parsed.astimezone(UTC)
    except ValueError, OverflowError:
        return None
