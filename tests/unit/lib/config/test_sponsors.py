"""赞助商预设：按接口地址的主机名认出预设；预设里的端点与路径覆盖都能通过自定义供应商的写入校验。"""

import pytest

from lib.config import sponsors
from lib.config.sponsors import effective_discovery_base_url, match_sponsor_preset_by_base_url, sponsor_presets
from lib.custom_provider.endpoints import ENDPOINT_REGISTRY
from lib.custom_provider.path_overrides import path_problem


@pytest.mark.parametrize(
    ("base_url", "matched"),
    [
        ("https://api.modelgo.ai", "modelgo"),
        ("https://API.ModelGo.AI/v1/", "modelgo"),
        ("http://api.modelgo.ai:443/anything", "modelgo"),
        ("api.modelgo.ai/v1", "modelgo"),
        ("https://api.modelgo.ai./", "modelgo"),
        ("https://modelgo.ai", None),
        ("https://api.modelgo.ai.evil.example", None),
        ("https://relay.example.com/api.modelgo.ai", None),
        ("http://[bad", None),
        ("", None),
        (None, None),
        ("https://metaso.cn", "metaso"),
        ("https://METASO.CN/api/minimax/v1", "metaso"),
        ("https://metaso.cn.evil.example", None),
        ("https://api.metaso.cn", None),
    ],
)
def test_match_by_hostname(base_url, matched):
    preset = match_sponsor_preset_by_base_url(base_url)
    assert (preset.id if preset else None) == matched


def test_matching_stops_once_preset_is_removed(monkeypatch):
    monkeypatch.setattr(sponsors, "SPONSOR_PRESETS", {})
    assert match_sponsor_preset_by_base_url("https://api.modelgo.ai") is None
    assert sponsor_presets() == ()


@pytest.mark.parametrize("preset", sponsor_presets(), ids=lambda p: p.id)
def test_preset_endpoints_pass_custom_provider_validation(preset):
    for rule in preset.discovery_endpoint_rules:
        source, target = ENDPOINT_REGISTRY[rule.source], ENDPOINT_REGISTRY[rule.target]
        assert source.media_type == target.media_type, rule
    for endpoint, overrides in preset.endpoint_path_overrides.items():
        requests = {r.name: r for r in ENDPOINT_REGISTRY[endpoint].requests}
        for name, path in overrides.items():
            assert path_problem(requests[name], path) is None, (endpoint, name, path)


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("https://metaso.cn", "https://metaso.cn/api/minimax/v1"),
        ("https://metaso.cn/v1", "https://metaso.cn/api/minimax/v1"),
        ("https://api.modelgo.ai", "https://api.modelgo.ai"),
        ("https://relay.example.com", "https://relay.example.com"),
        (None, None),
    ],
)
def test_effective_discovery_base_url(base_url, expected):
    assert effective_discovery_base_url(base_url) == expected
