from dataclasses import replace

import pytest

from arcreel_catalog_core import AudioFacts, CatalogEntry
from lib.backends.builtin_endpoints import PROVIDER_ENDPOINTS
from lib.catalog import query as catalog
from lib.config.registry import (
    PROVIDER_REGISTRY,
    VENDOR_REGISTRY,
    ProviderMeta,
    effective_builtin_agent_protocols,
    resolve_builtin_protocol_base_url,
)
from tests.catalog_support import catalog_of, install_catalog


def test_all_providers_registered():
    assert set(PROVIDER_REGISTRY.keys()) == {
        "gemini-aistudio",
        "gemini-vertex",
        "ark",
        "ark-agent-plan",
        "ark-coding-plan",
        "grok",
        "openai",
        "anthropic",
        "deepseek",
        "vidu",
        "dashscope",
        "minimax",
        "minimax-coding-plan",
        "zhipu",
        "zhipu-coding-plan",
        "moonshot",
        "kimi-code",
        "xiaomi",
        "xiaomi-token-plan",
        "kling",
        "agnes",
    }


def test_every_registered_provider_declares_valid_vendor():
    for pid, meta in PROVIDER_REGISTRY.items():
        assert meta.vendor_id in VENDOR_REGISTRY, f"{pid} missing valid vendor_id"
    assert len(VENDOR_REGISTRY) == 14


def test_multi_protocol_base_url_resolution_by_site_preset():
    assert resolve_builtin_protocol_base_url("minimax", "anthropic") == "https://api.minimaxi.com/anthropic"
    assert (
        resolve_builtin_protocol_base_url("minimax", "anthropic", configured_base_url="https://api.minimax.io/v1")
        == "https://api.minimax.io/anthropic"
    )
    assert (
        resolve_builtin_protocol_base_url(
            "xiaomi-token-plan", "anthropic", configured_base_url="https://token-plan-sgp.xiaomimimo.com/v1"
        )
        == "https://token-plan-sgp.xiaomimimo.com/anthropic"
    )
    assert (
        resolve_builtin_protocol_base_url(
            "deepseek", "anthropic", configured_base_url="https://relay.example.com/custom"
        )
        is None
    )


@pytest.mark.parametrize(
    ("provider_id", "protocol", "configured", "expected"),
    [
        ("unknown", "openai_chat", None, None),
        ("deepseek", "gemini", None, None),
        ("deepseek", "gemini", "https://proxy.example/v1", None),
        ("deepseek", "openai_chat", " https://proxy.example/v1/ ", "https://proxy.example/v1"),
        ("deepseek", "openai_chat", "https://api.deepseek.com/anthropic/", "https://api.deepseek.com/v1"),
        ("deepseek", "anthropic", "https://api.deepseek.com/v1", "https://api.deepseek.com/anthropic"),
        ("openai", "openai_chat", "https://proxy.example/v1/", "https://proxy.example/v1"),
        ("openai", "openai_responses", "https://proxy.example/v1", "https://proxy.example/v1"),
        ("kimi-code", "openai_responses", None, "https://api.kimi.com/coding/v1"),
        ("kimi-code", "openai_responses", "https://api.kimi.ai/coding/", "https://api.kimi.ai/coding/v1"),
        ("kimi-code", "anthropic", "https://api.kimi.ai/coding/v1/", "https://api.kimi.ai/coding"),
    ],
)
def test_protocol_base_url_respects_channel_and_proxy(provider_id, protocol, configured, expected):
    assert resolve_builtin_protocol_base_url(provider_id, protocol, configured) == expected


def test_protocol_missing_from_site_stays_unavailable(monkeypatch):
    meta = PROVIDER_REGISTRY["kimi-code"]
    site = replace(meta.site_presets[-1], protocol_base_urls={"anthropic": meta.site_presets[-1].base_url})
    monkeypatch.setitem(PROVIDER_REGISTRY, "kimi-code", replace(meta, site_presets=(site,)))
    assert resolve_builtin_protocol_base_url("kimi-code", "openai_responses", site.base_url) is None


def test_effective_builtin_agent_protocols_respects_overrides_and_vertex_exclusion():
    assert effective_builtin_agent_protocols("openai", media_type="text", model_protocols=[]) == ((), None)
    assert effective_builtin_agent_protocols("gemini-vertex", media_type="text") == ((), None)
    assert effective_builtin_agent_protocols("anthropic", media_type="text") == (("anthropic",), "anthropic")
    assert effective_builtin_agent_protocols("anthropic", media_type="image") == ((), None)
    assert effective_builtin_agent_protocols(
        "ark-coding-plan",
        media_type="text",
        model_protocols=("anthropic", "openai_chat"),
        model_default="openai_chat",
    ) == (("anthropic", "openai_chat"), "openai_chat")


def test_provider_meta_fields():
    meta = PROVIDER_REGISTRY["gemini-aistudio"]
    assert isinstance(meta, ProviderMeta)
    assert meta.display_name == "AI Studio"
    assert "api_key" in meta.required_keys
    assert "api_key" in meta.secret_keys


def test_required_keys_are_subset_of_all_keys():
    for name, meta in PROVIDER_REGISTRY.items():
        all_keys = set(meta.required_keys) | set(meta.optional_keys)
        for rk in meta.required_keys:
            assert rk in all_keys, f"{name}: required key {rk} not in all keys"


def test_secret_keys_are_subset_of_required_or_optional():
    for name, meta in PROVIDER_REGISTRY.items():
        all_keys = set(meta.required_keys) | set(meta.optional_keys)
        for sk in meta.secret_keys:
            assert sk in all_keys, f"{name}: secret key {sk} not in all keys"


_LANE_WORKER_KEY = {
    "image": "image_max_workers",
    "video": "video_max_workers",
    "audio": "audio_max_workers",
}


@pytest.mark.parametrize("grok_audio", [False, True])
def test_optional_keys_cover_every_supported_lane_worker(monkeypatch, grok_audio):
    """每个 provider 支持的每条媒体 lane 都须在 optional_keys 声明对应 *_max_workers。"""
    if grok_audio:
        data = catalog.catalog_data()
        audio = CatalogEntry(maker="xai", name="grok-tts", media_type="audio", display_name="TTS", facts=AudioFacts())
        added = catalog_of((audio,), {"grok": (audio.key.ref,)})
        grok = data.builtin_providers["grok"]
        install_catalog(
            monkeypatch,
            replace(
                data,
                entries=(*data.entries, audio),
                builtin_providers={
                    **data.builtin_providers,
                    "grok": replace(grok, models=(*grok.models, *added.builtin_providers["grok"].models)),
                },
            ),
        )
    for name, meta in PROVIDER_REGISTRY.items():
        optional = set(meta.optional_keys)
        for media_type in catalog.provider_media_types(name):
            worker_key = _LANE_WORKER_KEY.get(media_type)
            if worker_key is None:
                continue
            assert worker_key in optional, f"{name}: 支持 {media_type} lane 但 optional_keys 未声明 {worker_key}"


def test_optional_keys_cover_every_builtin_endpoint_lane():
    """并发键覆盖代码中可调用的 lane，即使当前目录尚未收录该类模型。"""
    for provider, lane in PROVIDER_ENDPOINTS:
        if lane in _LANE_WORKER_KEY:
            assert _LANE_WORKER_KEY[lane] in PROVIDER_REGISTRY[provider].optional_keys


class TestCredentialGroups:
    """凭证「二选一」分组声明的 fail-fast 校验。"""

    def test_default_empty(self):
        meta = ProviderMeta(display_name="t", required_keys=["api_key"], secret_keys=["api_key"])
        assert meta.credential_groups == []

    def test_group_keys_must_be_subset_of_required_and_secret(self):
        with pytest.raises(ValueError, match="credential_groups"):
            ProviderMeta(
                display_name="t",
                required_keys=["api_key"],
                secret_keys=["api_key"],
                credential_groups=[["api_key"], ["access_key"]],
            )

    def test_valid_groups_accepted(self):
        meta = ProviderMeta(
            display_name="t",
            required_keys=["api_key", "access_key", "secret_key"],
            secret_keys=["api_key", "access_key", "secret_key"],
            credential_groups=[["api_key"], ["access_key", "secret_key"]],
        )
        assert meta.credential_groups == [["api_key"], ["access_key", "secret_key"]]

    def test_empty_group_rejected(self):
        with pytest.raises(ValueError, match="空分组"):
            ProviderMeta(
                display_name="t",
                required_keys=["api_key", "access_key", "secret_key"],
                secret_keys=["api_key", "access_key", "secret_key"],
                credential_groups=[["api_key"], []],
            )

    def test_uncovered_key_rejected(self):
        with pytest.raises(ValueError, match="未覆盖"):
            ProviderMeta(
                display_name="t",
                required_keys=["api_key", "access_key", "secret_key"],
                secret_keys=["api_key", "access_key", "secret_key"],
                credential_groups=[["api_key"]],
            )


class TestFullyCoveredCredentialGroups:
    """ProviderMeta.fully_covered_credential_groups —— 切组判定的核心真值表。"""

    def _kling_meta(self) -> ProviderMeta:
        return ProviderMeta(
            display_name="t",
            required_keys=["api_key", "access_key", "secret_key"],
            secret_keys=["api_key", "access_key", "secret_key"],
            credential_groups=[["api_key"], ["access_key", "secret_key"]],
        )

    def test_no_groups_declared_always_empty(self):
        meta = ProviderMeta(display_name="t", required_keys=["api_key"], secret_keys=["api_key"])
        assert meta.fully_covered_credential_groups({"api_key": "k"}) == []

    def test_single_group_fully_submitted(self):
        meta = self._kling_meta()
        assert meta.fully_covered_credential_groups({"api_key": "k"}) == [["api_key"]]

    def test_dual_key_group_fully_submitted(self):
        meta = self._kling_meta()
        assert meta.fully_covered_credential_groups({"access_key": "ak", "secret_key": "sk"}) == [
            ["access_key", "secret_key"]
        ]

    def test_dual_key_group_partially_submitted_not_matched(self):
        """只提交组内一个 key（如仅轮换 secret_key）不算完整覆盖该组。"""
        meta = self._kling_meta()
        assert meta.fully_covered_credential_groups({"secret_key": "sk"}) == []

    def test_both_groups_fully_submitted(self):
        meta = self._kling_meta()
        assert meta.fully_covered_credential_groups({"api_key": "k", "access_key": "ak", "secret_key": "sk"}) == [
            ["api_key"],
            ["access_key", "secret_key"],
        ]

    def test_empty_string_not_counted_as_covering(self):
        """空字符串视同未提交，不满足组覆盖。"""
        meta = self._kling_meta()
        assert meta.fully_covered_credential_groups({"api_key": ""}) == []

    def test_none_not_counted_as_covering(self):
        meta = self._kling_meta()
        assert meta.fully_covered_credential_groups({"api_key": None}) == []

    def test_nothing_submitted(self):
        meta = self._kling_meta()
        assert meta.fully_covered_credential_groups({}) == []


class TestDefaultConcurrency:
    def test_valid_declaration(self):
        meta = ProviderMeta(
            display_name="T",
            required_keys=[],
            default_concurrency={"video": 1, "image": 5},
        )
        assert meta.default_concurrency == {"video": 1, "image": 5}

    def test_lane_the_provider_does_not_cover_is_allowed(self):
        meta = ProviderMeta(display_name="T", required_keys=[], default_concurrency={"image": 2})
        assert meta.default_concurrency == {"image": 2}

    def test_unknown_lane_raises(self):
        with pytest.raises(ValueError, match="未知 lane"):
            ProviderMeta(
                display_name="T",
                required_keys=[],
                default_concurrency={"vidoe": 1},
            )

    @pytest.mark.parametrize("bad_limit", [0, -1, "1", 3.0, True])
    def test_non_positive_int_raises(self, bad_limit):
        with pytest.raises(ValueError, match=">=1 的整数"):
            ProviderMeta(
                display_name="T",
                required_keys=[],
                default_concurrency={"video": bad_limit},
            )


def test_dashscope_declares_wan3_base_url_key():
    meta = PROVIDER_REGISTRY["dashscope"]
    assert "wan3_base_url" in meta.optional_keys
    assert "base_url" in meta.optional_keys
