import json

import pytest

from arcreel_catalog_core import (
    DecisionFacts,
    check_entry,
    dump_entry,
    endpoint_version_floor,
    parse_entry,
    provider_endpoint_options,
)


def test_decision_round_trip():
    when = {"context_tier": 0, "resolution": "low", "service_tier": "standard"}
    meters = [
        "uncached_input_tokens",
        "cache_read_tokens",
        "audio_input_tokens",
        "video_tokens",
        "input_images",
        "requests",
    ]
    raw = {
        "maker": "test",
        "name": "judge",
        "display_name": "Judge",
        "media_type": "decision",
        "facts": {
            "image_input": True,
            "video_input": True,
            "audio_input": True,
            "document_input": True,
            "question_kinds": ["binary", "score"],
            "score_confidence": True,
            "resolutions": ["low"],
            "max_questions_per_request": 16,
            "max_images_per_request": 8,
            "max_images_per_question": 4,
        },
        "price": {
            "currency": "USD",
            "meters": [{"meter": m, "dims": list(when), "rows": [{"when": when, "price": 1.0}]} for m in meters],
        },
    }
    assert not check_entry(raw)
    entry = parse_entry(raw)
    assert isinstance(entry.facts, DecisionFacts)
    assert dump_entry(entry)["facts"] == raw["facts"]
    assert parse_entry(json.loads(json.dumps(dump_entry(entry)))) == entry
    assert parse_entry({**raw, "facts": {}, "price": None}).facts == DecisionFacts()
    assert check_entry({**raw, "facts": {"max_images_per_question": 0}, "price": None})


@pytest.mark.parametrize(
    ("provider", "endpoint"),
    [
        ("gemini-aistudio", "gemini-decisions"),
        ("gemini-vertex", "gemini-vertex-decisions"),
        ("openai", "openai-decisions"),
        ("dashscope", "systemone"),
        ("agnes", "systemone"),
    ],
)
def test_decision_endpoint_version(provider: str, endpoint: str):
    options = provider_endpoint_options(provider, "decision")
    assert options
    assert options.default == endpoint
    assert endpoint_version_floor(provider, "decision", endpoint) == "1.1.0"
