"""``CORS_ORIGINS`` 的解析规则；应用中间件与远程 MCP 挂载共用这一份结果。"""

import os
from unittest.mock import patch

import pytest

from server.http.cors_config import resolve_cors_policy


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("*", (["*"], False)),
        ("   ", (["*"], False)),
        ("http://localhost:5173", (["http://localhost:5173"], True)),
        (
            " http://a.example.com , http://b.example.com,http://c.example.com ",
            (["http://a.example.com", "http://b.example.com", "http://c.example.com"], True),
        ),
        ("http://a,,http://b,", (["http://a", "http://b"], True)),
        ("http://localhost:5173, *", (["*"], False)),
    ],
)
def test_cors_origins_parsing(raw: str, expected: tuple[list[str], bool]):
    assert resolve_cors_policy(raw) == expected


def test_unset_cors_origins_defaults_to_wildcard_no_credentials():
    with patch.dict(os.environ, {}, clear=True):
        assert resolve_cors_policy() == (["*"], False)
