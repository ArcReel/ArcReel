"""宫格失败原因持久化编码与公开投影脱敏单测。"""

import traceback

import pytest
from sqlalchemy.exc import OperationalError

from server.services.grid.grid_error import encode_grid_task_failure, sanitize_grid_error_message


def test_sanitize_strips_chained_traceback_host_paths_and_secrets() -> None:
    api_key = "sk-chained-secret-123456789"
    bearer = "tok-chained-bearer-999"

    def _inner() -> None:
        raise ValueError("inner failure at /private/var/secret/inner.py")

    def _outer() -> None:
        try:
            _inner()
        except ValueError as exc:
            raise RuntimeError(
                f"provider call failed at C:\\Users\\alice\\ArcReel\\grid.py with api_key={api_key} Bearer {bearer}"
            ) from exc

    with pytest.raises(RuntimeError) as exc_info:
        _outer()
    raw = "".join(traceback.format_exception(exc_info.value))

    cleaned = sanitize_grid_error_message(raw)
    assert cleaned is not None
    assert "Traceback" not in cleaned
    assert 'File "' not in cleaned
    assert "direct cause" not in cleaned
    assert __file__ not in cleaned
    assert "C:\\Users\\alice\\ArcReel\\grid.py" not in cleaned
    assert "/private/var/secret/inner.py" not in cleaned
    assert api_key not in cleaned
    assert bearer not in cleaned
    assert "provider call failed" in cleaned
    assert "••••" in cleaned


@pytest.mark.parametrize(
    ("exc", "expected_prefix", "forbidden"),
    [
        (
            OperationalError("SELECT * FROM tasks WHERE token = 'secret'", {}, Exception("db down")),
            "[internal_server_error]",
            "SELECT",
        ),
        (
            RuntimeError("upstream error api_key=sk-exec-secret-123456 at /Users/bob/app.py"),
            "upstream error",
            "sk-exec-secret-123456",
        ),
    ],
)
def test_encode_grid_task_failure_never_persists_traceback_or_secrets(
    exc: Exception,
    expected_prefix: str,
    forbidden: str,
) -> None:
    encoded = encode_grid_task_failure(exc)
    assert encoded.startswith(expected_prefix)
    assert forbidden not in encoded
    assert "Traceback" not in encoded
    assert "/Users/bob/app.py" not in encoded
