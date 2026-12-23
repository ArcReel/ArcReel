"""Codex 的 Responses 根地址归一化：与 Pi、OpenAI SDK 一样给只填主机的地址补 ``/v1``。"""

import pytest

from server.agent_runtime.drivers.codex import _normalize_openai_responses_base_url


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://api.modelgo.ai", "https://api.modelgo.ai/v1"),
        ("https://api.modelgo.ai/", "https://api.modelgo.ai/v1"),
        (" https://api.modelgo.ai/responses ", "https://api.modelgo.ai/v1"),
        ("https://api.openai.com/v1", "https://api.openai.com/v1"),
        ("https://api.openai.com/v1/responses/", "https://api.openai.com/v1"),
        ("https://proxy.example.com/custom", "https://proxy.example.com/custom"),
        ("https://proxy.example.com?tenant=a", "https://proxy.example.com/v1?tenant=a"),
        ("https://proxy.example.com/responses?tenant=a", "https://proxy.example.com/v1?tenant=a"),
        ("http://127.0.0.1:9911", "http://127.0.0.1:9911/v1"),
    ],
)
def test_responses_base_url_keeps_explicit_paths_and_completes_bare_hosts(raw: str, expected: str) -> None:
    assert _normalize_openai_responses_base_url(raw) == expected
