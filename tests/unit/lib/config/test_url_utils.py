"""URL 规范化工具单元测试。"""

import pytest

from lib.config.url_utils import (
    InvalidAnthropicBaseUrlError,
    anthropic_endpoint_url,
    ensure_google_base_url,
    ensure_openai_base_url,
    is_official_openai_base_url,
    normalize_anthropic_base_url,
    normalize_base_url,
    strip_base_url_version,
    validate_anthropic_base_url,
)


class TestNormalizeAnthropicBaseUrl:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("https://api.anthropic.com", "https://api.anthropic.com"),
            ("https://x/anthropic/", "https://x/anthropic"),
            ("https://x/anthropic/v1/messages", "https://x/anthropic"),
            ("https://x/anthropic/v1/messages/", "https://x/anthropic"),
            ("https://x//v1/messages", "https://x"),
            ("  https://x  ", "https://x"),
        ],
    )
    def test_normalizes(self, raw: str, expected: str) -> None:
        assert normalize_anthropic_base_url(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "https://x/anthropic/v1",
            "https://x/messages",
            "https://x/v1beta",
        ],
    )
    def test_keeps_everything_else(self, raw: str) -> None:
        """不再剥 /vN、单独的 /messages，也不识别 anthropic 子路径。"""
        assert normalize_anthropic_base_url(raw) == raw


class TestValidateAnthropicBaseUrl:
    def test_returns_normalized_value(self) -> None:
        assert validate_anthropic_base_url(" https://x/anthropic/v1/messages ") == "https://x/anthropic"

    @pytest.mark.parametrize(
        "raw",
        [
            "https://relay.example.com/anthropic?api_key=sk-x",
            "https://x/a#frag",
            "https://x/a?",
            "https://x/a#",
            "https://u:p@x/a",
            "x.example.com",
            "ftp://x/a",
            "https://x:notaport/a",
            "https://[abc",
            "   ",
        ],
    )
    def test_rejects(self, raw: str) -> None:
        with pytest.raises(InvalidAnthropicBaseUrlError):
            validate_anthropic_base_url(raw)

    def test_message_does_not_echo_input(self) -> None:
        with pytest.raises(InvalidAnthropicBaseUrlError) as exc_info:
            validate_anthropic_base_url("https://x/anthropic?api_key=sk-leaked")
        assert "sk-leaked" not in str(exc_info.value)


class TestAnthropicEndpointUrl:
    @pytest.mark.parametrize(
        ("base", "expected"),
        [
            ("https://x", "https://x/v1/messages"),
            ("https://x/anthropic", "https://x/anthropic/v1/messages"),
            ("https://api.deepseek.com/anthropic/v1", "https://api.deepseek.com/anthropic/v1/v1/messages"),
            ("https://example.com/gateway%2Ftenant", "https://example.com/gateway%2Ftenant/v1/messages"),
        ],
    )
    def test_appends_to_path(self, base: str, expected: str) -> None:
        assert anthropic_endpoint_url(base, "/v1/messages") == expected

    def test_appends_models_path(self) -> None:
        assert anthropic_endpoint_url("https://api.minimaxi.com/anthropic", "/v1/models") == (
            "https://api.minimaxi.com/anthropic/v1/models"
        )


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("https://relay.test/v1", "https://relay.test"),
        ("https://relay.test/v2beta", "https://relay.test"),
        ("https://relay.test/v1.5", "https://relay.test"),
        ("https://relay.test/api", "https://relay.test/api"),
        ("https://relay.test/v\uff11", "https://relay.test/v\uff11"),
    ],
)
def test_strip_version_rule_only_strips_ascii_version_suffix(base_url: str, expected: str):
    assert strip_base_url_version(base_url) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, True),
        ("", True),
        ("   ", True),
        ("https://api.openai.com/v1", True),
        ("https://API.OPENAI.COM/v1/", True),
        ("https://api.openai.com:443/v1", True),
        ("https://vllm.internal:8000/v1", False),
        ("https://relay.example.com/v1", False),
        ("api.openai.com/v1", False),
    ],
)
def test_is_official_openai_base_url_ignores_env(monkeypatch: pytest.MonkeyPatch, raw: str | None, expected: bool):
    monkeypatch.setenv("OPENAI_BASE_URL", "https://relay.example.com/v1")
    assert is_official_openai_base_url(raw) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        ("https://proxy.example.com/v1", "https://proxy.example.com/v1/"),
        ("https://proxy.example.com/v1/", "https://proxy.example.com/v1/"),
        ("  https://proxy.example.com/v1  ", "https://proxy.example.com/v1/"),
        ("https://example.com", "https://example.com/"),
    ],
)
def test_normalize_base_url(raw: str | None, expected: str | None):
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", ""),
        ("https://api.example.com", "https://api.example.com/v1"),
        ("https://proxy.example.com/api", "https://proxy.example.com/api/v1"),
        ("https://api.example.com/v1", "https://api.example.com/v1"),
        ("https://api.example.com/v2", "https://api.example.com/v2"),
        ("https://api.example.com/", "https://api.example.com/v1"),
        ("https://api.example.com/v1/", "https://api.example.com/v1"),
        ("  https://api.example.com  ", "https://api.example.com/v1"),
        ("https://new.xiaoweiliang.cn", "https://new.xiaoweiliang.cn/v1"),
        ("https://new.xiaoweiliang.cn/v1", "https://new.xiaoweiliang.cn/v1"),
    ],
)
def test_ensure_openai_base_url(raw: str | None, expected: str | None):
    assert ensure_openai_base_url(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("https://sub2api.pollochen.com", "https://sub2api.pollochen.com/"),
        ("https://sub2api.pollochen.com/v1beta", "https://sub2api.pollochen.com/"),
        ("https://sub2api.pollochen.com/v1", "https://sub2api.pollochen.com/"),
        ("https://sub2api.pollochen.com/v1alpha", "https://sub2api.pollochen.com/"),
        ("https://sub2api.pollochen.com/v1beta/", "https://sub2api.pollochen.com/"),
        ("https://proxy.example.com/api", "https://proxy.example.com/api/"),
        ("  https://sub2api.pollochen.com  ", "https://sub2api.pollochen.com/"),
        ("https://generativelanguage.googleapis.com", "https://generativelanguage.googleapis.com/"),
        ("https://generativelanguage.googleapis.com/v1beta", "https://generativelanguage.googleapis.com/"),
    ],
)
def test_ensure_google_base_url(raw: str | None, expected: str | None):
    assert ensure_google_base_url(raw) == expected
