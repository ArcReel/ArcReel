"""构建侧从严：目录数据有任何问题都不发布。"""

from typing import Any

import pytest
from catalog_factories import catalog, text_entry, video_entry

from arcreel_catalog_core import check_catalog, check_entry, endpoint_version_floor


def _codes(raw: object) -> list[tuple[str, str]]:
    return [(issue.path, issue.code) for issue in check_catalog(raw)]


def test_model_alias_conflicting_between_two_entries_is_rejected():
    data = catalog()
    other = text_entry()
    other["name"] = "gemini-3.1-pro-exp"
    other["aliases"] = ["Gemini-3.1-Pro-Latest"]
    data["entries"].append(other)

    assert _codes(data) == [("entries[4].aliases[0]", "name_conflict")]


def test_provider_listing_referencing_missing_entry_is_rejected():
    data = catalog()
    data["builtin_providers"]["gemini-aistudio"]["models"].append(
        {"api_model_name": "gemini-9-ultra", "entry": "google/gemini-9-ultra"}
    )

    assert _codes(data) == [("builtin_providers.gemini-aistudio.models[1].entry", "unknown_entry")]


def test_context_tiers_must_start_at_zero_in_every_tiered_meter():
    """首档不是 0 时，比它短的请求不属于任何一档；分界相同也要拦下。"""
    data = catalog()
    for meter in data["entries"][0]["price"]["meters"][:2]:
        meter["rows"][0]["when"]["context_tier"] = 100000

    assert _codes(data) == [
        ("entries[0].price.meters[0]", "context_tier_not_from_zero"),
        ("entries[0].price.meters[1]", "context_tier_not_from_zero"),
    ]


def test_valid_output_token_scaled_bases_have_no_issues():
    data = catalog()
    data["entries"][2]["facts"].update(
        output_token_bases={"high": 48},
        output_token_scaled_bases={"low": {"base": 16, "multiplier": 4.2}, "medium": {"base": 24, "multiplier": 3.3}},
    )

    assert _codes(data) == []


def test_quality_with_both_plain_and_scaled_base_is_rejected():
    """同一质量档同时写进两张表时，不认识新字段的旧实例会按普通基数算出不带系数的低估值。"""
    data = catalog()
    data["entries"][2]["facts"].update(
        output_token_bases={"low": 16, "high": 48},
        output_token_scaled_bases={"low": {"base": 16, "multiplier": 4.2}},
    )

    assert _codes(data) == [("entries[2].facts.output_token_scaled_bases.low", "output_token_quality_overlap")]


def _priced_by_output_tokens(
    data: dict[str, Any], *, provider: str = "openai", endpoint: str = "openai-images"
) -> dict[str, Any]:
    """把图片条目换成按输出图片 token 计价，并挂到指定供应商端点下。"""
    entry = data["entries"][2]
    entry["price"]["meters"] = [{"meter": "image_output_tokens", "dims": [], "rows": [{"when": {}, "price": 30.0}]}]
    data["builtin_providers"][provider] = {
        "models": [
            {
                "api_model_name": entry["name"],
                "entry": f"{entry['maker']}/{entry['name']}",
                "media_type": "image",
                "endpoint": endpoint,
            }
        ],
        "defaults": {"image": entry["name"]},
    }
    return entry


def test_checks_use_original_positions_after_skipping_unknown_media():
    data = catalog()
    _priced_by_output_tokens(data)
    data["entries"][1]["successor"] = "missing/model"
    data["entries"].insert(0, dict(text_entry(), media_type="future"))
    data["entries"].append(text_entry())

    assert _codes(data) == [
        ("entries[0].media_type", "unknown_media_type"),
        ("entries[5]", "duplicate_entry"),
        ("entries[2].successor", "unknown_successor"),
        ("entries[3].facts", "missing_output_token_rules"),
    ]


def test_image_priced_by_output_tokens_without_estimation_rules_is_rejected():
    """挂在 openai-images 上按输出图片 token 计价、却没有收录估算规则的图片条目，调用前估不出费用。"""
    data = catalog()
    _priced_by_output_tokens(data)

    assert _codes(data) == [("entries[2].facts", "missing_output_token_rules")]


@pytest.mark.parametrize(
    ("provider", "endpoint"), [("minimax", "minimax-h3-image"), ("dashscope", "dashscope-vidu-i25-image")]
)
def test_non_openai_image_priced_by_output_tokens_allows_unknown_estimate(provider, endpoint):
    """挂在不带输出 token 公式的端点（如 minimax-h3-image）或单条校验时，允许省略估算规则。"""
    data = catalog()
    entry = _priced_by_output_tokens(data, provider=provider, endpoint=endpoint)

    assert _codes(data) == []
    assert check_entry(entry) == []


@pytest.mark.parametrize(
    "rules",
    [
        pytest.param({"output_token_bases": {"medium": 48}}, id="普通基数"),
        pytest.param({"output_token_scaled_bases": {"low": {"base": 16, "multiplier": 4.2}}}, id="带系数基数"),
    ],
)
def test_image_priced_by_output_tokens_with_either_rule_table_has_no_issues(rules: dict[str, Any]):
    data = catalog()
    _priced_by_output_tokens(data)["facts"].update(rules)

    assert _codes(data) == []


def test_image_qualities_covered_by_either_rule_table_have_no_issues():
    data = catalog()
    data["entries"][2]["facts"].update(
        qualities=["low", "medium", "high"],
        output_token_bases={"high": 48},
        output_token_scaled_bases={"low": {"base": 16, "multiplier": 4.2}, "medium": {"base": 24, "multiplier": 3.3}},
    )

    assert _codes(data) == []


def test_image_qualities_are_unchecked_when_entry_has_no_output_token_rules():
    """按张计价的条目没有估算规则，也可以收录画质取值。"""
    data = catalog()
    data["entries"][2]["facts"]["qualities"] = ["standard", "hd"]

    assert _codes(data) == []


def test_image_quality_without_output_token_rule_is_rejected():
    """收录了估算规则时，每个可选画质都要能预估费用。"""
    data = catalog()
    data["entries"][2]["facts"].update(
        qualities=["low", "medium", "high", "max"],
        output_token_bases={"medium": 48, "high": 96},
        output_token_scaled_bases={"low": {"base": 16, "multiplier": 4.2}},
    )

    assert _codes(data) == [("entries[2].facts.qualities[3]", "quality_without_output_token_rule")]


def test_duplicate_image_quality_is_rejected():
    data = catalog()
    data["entries"][2]["facts"]["qualities"] = ["low", "high", "low"]

    assert _codes(data) == [("entries[2].facts.qualities[2]", "duplicate_value")]


@pytest.mark.parametrize(
    ("multiplier", "code"),
    [
        pytest.param(0, "invalid_positive_number", id="零"),
        pytest.param(-1, "invalid_positive_number", id="负数"),
        pytest.param(10**400, "invalid_positive_number", id="超出浮点范围"),
        pytest.param(True, "invalid_positive_number", id="布尔值"),
    ],
)
def test_invalid_multiplier_is_reported(multiplier: object, code: str):
    data = catalog()
    data["entries"][2]["facts"].update(output_token_scaled_bases={"low": {"base": 16, "multiplier": multiplier}})

    assert _codes(data) == [("entries[2].facts.output_token_scaled_bases.low.multiplier", code)]


def test_price_rows_for_resolutions_beyond_entry_facts_are_allowed():
    """条目声明之外的档位照常定价：存量设置或 Agent 入参仍可能带着它们进入计费。"""
    data = catalog()
    data["entries"][2]["price"]["meters"][0]["rows"].append({"when": {"resolution": "4K"}, "price": 0.4})
    data["entries"][1]["price"]["meters"][0]["rows"].append({"when": {"resolution": "4k"}, "price": 2.0})

    assert check_catalog(data) == []


def test_price_resolution_case_is_unchecked_when_entry_declares_no_resolutions():
    data = catalog()
    del data["entries"][2]["facts"]["resolutions"]
    data["entries"][2]["price"]["meters"][0]["rows"][0]["when"]["resolution"] = "2k"

    assert check_catalog(data) == []


def test_entry_with_lifecycle_and_valid_successor_passes():
    """后继按原条目的媒体类型对应条目，指向两栖模型时不必另写媒体类型；默认模型只带后继、没有关停日期时放行。"""
    data = catalog()
    successor = {**text_entry(), "name": "gemini-3.5-pro", "aliases": [], "release_date": "2026-09-01"}
    retiring = {
        **video_entry(),
        "name": "kling-v2-master",
        "shutdown_date": "2026-11-24",
        "successor": "kuaishou/kling-v3-omni",
    }
    data["entries"] += [successor, retiring]
    data["entries"][0].update(successor="google/gemini-3.5-pro")

    assert check_catalog(data) == []


def test_published_provider_model_requires_an_endpoint():
    data = catalog()
    data["builtin_providers"]["kling"]["models"][1].pop("endpoint")

    assert ("builtin_providers.kling.models[1].endpoint", "missing_endpoint") in _codes(data)


@pytest.mark.parametrize("values", [[True], [0], [-1], [5.5], [15], "5"])
def test_end_frame_durations_must_be_valid_model_tiers(values):
    data = catalog()
    data["entries"][1]["facts"]["duration_constraints"]["with_end_frame"] = values
    issues = check_catalog(data)
    assert any("with_end_frame" in issue.path for issue in issues)


def test_provider_model_resolutions_accepts_entry_subset():
    data = catalog()
    data["builtin_providers"]["kling"]["models"][0]["resolutions"] = ["720p"]
    data["builtin_providers"]["kling"]["models"][1]["resolutions"] = ["1K"]

    assert check_catalog(data) == []


def test_provider_model_resolutions_rejects_unknown_empty_and_non_visual():
    unknown = catalog()
    unknown["builtin_providers"]["kling"]["models"][0]["resolutions"] = ["720p", "4k"]
    assert ("builtin_providers.kling.models[0].resolutions[1]", "unknown_provider_resolution") in _codes(unknown)

    empty = catalog()
    empty["builtin_providers"]["kling"]["models"][0]["resolutions"] = []
    assert ("builtin_providers.kling.models[0].resolutions", "empty_provider_resolutions") in _codes(empty)

    text_model = catalog()
    text_model["builtin_providers"]["gemini-aistudio"]["models"][0]["resolutions"] = ["720p"]
    assert (
        "builtin_providers.gemini-aistudio.models[0].resolutions",
        "resolutions_not_applicable",
    ) in _codes(text_model)


@pytest.mark.parametrize(
    "efforts",
    [
        pytest.param(None, id="未收录"),
        pytest.param([], id="明确不支持"),
        pytest.param(["off", "low", "medium", "high", "xhigh", "max"], id="全部已知档位"),
    ],
)
def test_text_reasoning_efforts_accepts_three_states(efforts: list[str] | None):
    data = catalog()
    if efforts is not None:
        data["entries"][0]["facts"]["reasoning_efforts"] = efforts
    assert check_catalog(data) == []


def test_agent_protocols_validation():
    valid = catalog()
    valid["builtin_providers"]["gemini-aistudio"]["models"][0].update(
        agent_protocols=["gemini", "openai_chat"],
        default_agent_protocol="gemini",
    )
    assert check_catalog(valid) == []

    unknown = catalog()
    unknown["builtin_providers"]["gemini-aistudio"]["models"][0]["agent_protocols"] = ["grpc"]
    assert ("builtin_providers.gemini-aistudio.models[0].agent_protocols[0]", "unknown_agent_protocol") in _codes(
        unknown
    )

    not_in_list = catalog()
    not_in_list["builtin_providers"]["gemini-aistudio"]["models"][0].update(
        agent_protocols=["gemini"],
        default_agent_protocol="anthropic",
    )
    assert (
        "builtin_providers.gemini-aistudio.models[0].default_agent_protocol",
        "default_agent_protocol_not_in_routes",
    ) in _codes(not_in_list)

    non_text = catalog()
    non_text["builtin_providers"]["kling"]["models"][0]["agent_protocols"] = ["openai_chat"]
    assert ("builtin_providers.kling.models[0].agent_protocols", "agent_protocols_not_applicable") in _codes(non_text)


def test_bad_resolution_map_reports_the_nested_field():
    data = catalog()
    data["entries"][1]["facts"]["duration_constraints"]["by_resolution"] = []
    assert ("entries[1].facts.duration_constraints.by_resolution", "not_object") in _codes(data)


def test_dashscope_vidu_i25_requires_its_first_supported_app_version():
    assert endpoint_version_floor("dashscope", "image", "dashscope-vidu-i25-image") == "1.2.0"
