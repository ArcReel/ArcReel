"""宫格失败原因持久化编码与公开投影脱敏单测。"""

from __future__ import annotations

import traceback

import pytest
from sqlalchemy.exc import OperationalError

from lib.generation.generation_result import (
    GenerationAction,
    GenerationProblem,
    decode_generation_problem,
    encode_generation_problem,
)
from lib.generation.task_failure import encode_failure
from server.services.grid.grid_error import encode_grid_task_failure, sanitize_grid_error_message


def test_sanitize_empty_and_none_passthrough() -> None:
    assert sanitize_grid_error_message(None) is None
    assert sanitize_grid_error_message("") == ""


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


def test_sanitize_preserves_urls_and_relative_paths_in_plain_messages() -> None:
    msg = 'failed uploading grids/grid_1.png to https://api.example.com/v1/images (HTTP/1.1 502) GET /grids "/grids" "\\\\n"'
    assert sanitize_grid_error_message(msg) == msg


def test_sanitize_falls_back_when_traceback_has_no_extractable_summary() -> None:
    only_frames = 'Traceback (most recent call last):\n  File "/secret/path/runner.py", line 10, in run\n    boom()\n'
    assert sanitize_grid_error_message(only_frames) == "[internal_server_error]"


def test_sanitize_decodes_persisted_generation_problem_and_redacts_detail() -> None:
    secret = "sk-problem-secret-123456"
    raw = encode_generation_problem(
        GenerationProblem(
            code="provider_error",
            detail=f"upstream rejected api_key={secret} at /srv/arcreel/worker.py",
            action=GenerationAction.RETRY,
            params={"api_key": secret, "nested": ["/srv/private/grid.png"]},
        )
    )
    cleaned = sanitize_grid_error_message(raw)
    assert cleaned is not None
    problem = decode_generation_problem(cleaned)
    assert problem is not None
    assert problem.code == "provider_error"
    assert problem.action == GenerationAction.RETRY
    assert problem.params == {"api_key": "••••", "nested": ["<path>"]}
    assert problem.detail == "upstream rejected api_key=•••• at <path>"
    assert secret not in cleaned
    assert "/srv/arcreel/worker.py" not in cleaned
    assert "upstream rejected" in cleaned
    assert "••••" in cleaned


def test_sanitize_structured_task_failure_keeps_code_and_redacts_params() -> None:
    secret = "sk-param-secret-87654321"
    raw = encode_failure(
        "provider_rejected",
        status=403,
        provider_reason=f"denied api_key={secret} at /opt/host/file.py",
    )
    cleaned = sanitize_grid_error_message(raw)
    assert cleaned is not None
    assert cleaned.startswith("[provider_rejected]")
    assert secret not in cleaned
    assert "/opt/host/file.py" not in cleaned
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


@pytest.mark.parametrize(
    "path",
    [
        "file:///Users/alice/tmp.png",
        "file:///workspace",
        "file://C:/Users/alice/tmp.png",
        r"\\server\share\dir\file.py",
        '"file:///Users/Alice Smith/grid.png"',
        r'"\\server\My Share\grid.py"',
        '"/Users/Alice Smith/Documents/grid.png"',
        "'/Users/Alice Smith/Documents/grid.png'",
        r"'C:\Program Files\ArcReel\grid.py'",
    ],
)
def test_redacts_complete_host_path(path: str) -> None:
    quote = path[0] if path[0] in "\"'" else ""
    assert sanitize_grid_error_message(f"failed at {path} today") == f"failed at {quote}<path>{quote} today"
