"""供应商响应中的公共字段归一化。"""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


def as_dict(value: object) -> dict:
    """协议声明为对象的字段可能被网关替换为 null、数组或文本。"""
    return value if isinstance(value, dict) else {}


def rounded_billing_seconds(raw: object) -> int | None:
    """只接受时长上限内的正值，按 half-up 取整，无法计费时回落请求时长。"""
    from lib.db.repositories.usage_repo import MAX_BILLED_DURATION_SECONDS

    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = Decimal(str(raw))
        if not 0 < value <= MAX_BILLED_DURATION_SECONDS:
            return None
        seconds = int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except InvalidOperation, TypeError, ValueError:
        return None
    return seconds if seconds > 0 else None
