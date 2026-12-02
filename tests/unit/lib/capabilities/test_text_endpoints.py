"""文本调用端点的推理强度协议边界、三态求值与能力覆盖校验。"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from arcreel_catalog_core import BUILTIN_ENDPOINTS, REASONING_EFFORTS, CatalogEntry, TextFacts
from lib.backends.text_backends.reasoning import (
    TEXT_ENDPOINT_PROTOCOLS,
    UnsupportedReasoningEffortError,
    text_endpoint,
    validate_reasoning_effort,
)
from lib.capabilities.kernel import InvalidOverrides, resolve
from lib.custom_provider.capability_view import OverrideRejected, validate_text_overrides
from lib.custom_provider.endpoints import ENDPOINT_REGISTRY
from lib.custom_provider.model_facts import text_capability_snapshot


def _all_text_endpoints() -> set[str]:
    builtin_text = {key for key, spec in BUILTIN_ENDPOINTS.items() if spec.media_type == "text"}
    custom_text = {key for key, spec in ENDPOINT_REGISTRY.items() if spec.media_type == "text"}
    return builtin_text | custom_text


def test_every_declared_text_endpoint_has_explicit_reasoning_protocol():
    discovered = _all_text_endpoints()
    assert discovered == set(TEXT_ENDPOINT_PROTOCOLS)
    for key in sorted(discovered):
        protocol = TEXT_ENDPOINT_PROTOCOLS[key]
        assert protocol.endpoint == key
        assert protocol.expressible_efforts
        assert set(protocol.expressible_efforts) <= set(REASONING_EFFORTS)
        ep = text_endpoint(key)
        assert ep.reasoning_efforts == protocol.expressible_efforts
        assert "reasoning_efforts" in ep.editable


def test_text_snapshot_preserves_three_state_reasoning_efforts_and_intersects_endpoint():
    entry_unknown = CatalogEntry(
        maker="acme", name="m-unknown", media_type="text", display_name="Unknown", facts=TextFacts()
    )
    entry_none = CatalogEntry(
        maker="acme", name="m-none", media_type="text", display_name="None", facts=TextFacts(reasoning_efforts=())
    )
    entry_wide = CatalogEntry(
        maker="acme",
        name="m-wide",
        media_type="text",
        display_name="Wide",
        facts=TextFacts(reasoning_efforts=("off", "low", "medium", "high", "xhigh", "max")),
    )

    snap_unknown = text_capability_snapshot("m-unknown", endpoint="gemini-generate", entry=entry_unknown)
    assert snap_unknown.effective["reasoning_efforts"] is None
    assert snap_unknown.reasoning_efforts_known is False
    assert snap_unknown.allowed_reasoning_efforts == ("off", "low", "medium", "high")

    snap_empty = text_capability_snapshot("m-none", endpoint="openai-chat", entry=entry_none)
    assert snap_empty.effective["reasoning_efforts"] == ()
    assert snap_empty.reasoning_efforts_known is True
    assert snap_empty.allowed_reasoning_efforts == ()

    snap_narrowed = text_capability_snapshot("m-wide", endpoint="gemini-generate", entry=entry_wide)
    assert snap_narrowed.effective["reasoning_efforts"] == ("off", "low", "medium", "high")
    assert snap_narrowed.reasoning_efforts_known is True
    assert snap_narrowed.allowed_reasoning_efforts == ("off", "low", "medium", "high")


def test_validate_reasoning_effort_checks_endpoint_and_model_facts():
    assert validate_reasoning_effort(None, endpoint="gemini-generate") is None
    assert validate_reasoning_effort("high", endpoint="gemini-generate") == "high"

    for unsupported in ("xhigh", "max"):
        with pytest.raises(UnsupportedReasoningEffortError) as exc_info:
            validate_reasoning_effort(
                unsupported, endpoint="gemini-generate", provider="gemini", model="gemini-3-flash"
            )
        assert exc_info.value.reason == "endpoint"
        assert exc_info.value.supported == ("off", "low", "medium", "high")

    empty_entry = CatalogEntry(
        maker="acme", name="plain", media_type="text", display_name="Plain", facts=TextFacts(reasoning_efforts=())
    )
    snap_empty = text_capability_snapshot("plain", endpoint="openai-chat", entry=empty_entry)
    with pytest.raises(UnsupportedReasoningEffortError) as model_exc:
        validate_reasoning_effort("low", endpoint="openai-chat", snapshot=snap_empty, provider="openai", model="plain")
    assert model_exc.value.reason == "model"
    assert model_exc.value.supported == ()

    unrecorded_snap = text_capability_snapshot("unrecorded", endpoint="ark-chat", entry=None)
    assert validate_reasoning_effort("high", endpoint="ark-chat", snapshot=unrecorded_snap) == "high"
    with pytest.raises(UnsupportedReasoningEffortError) as ark_exc:
        validate_reasoning_effort("xhigh", endpoint="ark-chat", snapshot=unrecorded_snap)
    assert ark_exc.value.reason == "endpoint"


def test_text_overrides_enforce_endpoint_protocol_boundary_and_carried_drop():
    gemini_snap = resolve(text_endpoint("gemini-generate"), model_id="my-gemini")
    assert gemini_snap.validate_overrides({"reasoning_efforts": ["high", "low", "high"]}) == {
        "reasoning_efforts": ["low", "high"]
    }
    assert gemini_snap.validate_overrides({"reasoning_efforts": []}) == {"reasoning_efforts": []}

    with pytest.raises(OverrideRejected) as exc_info:
        validate_text_overrides(
            gemini_snap,
            {"reasoning_efforts": ["xhigh", "low"]},
            model_id="my-gemini",
            endpoint="gemini-generate",
        )
    assert exc_info.value.code == "capability_override_reasoning_effort_unsupported"

    with pytest.raises(OverrideRejected) as bad_val:
        validate_text_overrides(
            gemini_snap,
            {"reasoning_efforts": ["minimal"]},
            model_id="my-gemini",
            endpoint="gemini-generate",
        )
    assert bad_val.value.code == "capability_override_invalid_value"

    carried = {"reasoning_efforts": ["off", "max"], "image_input": True}
    assert gemini_snap.validate_overrides(carried, carried=carried) == {"image_input": True}

    official_snap = resolve(text_endpoint("openai-responses"), official=True, model_id="gpt-5")
    with pytest.raises(InvalidOverrides) as official_exc:
        official_snap.validate_overrides({"reasoning_efforts": ["low"]})
    assert official_exc.value.reasons == {"reasoning_efforts": "official"}


_efforts = st.lists(st.sampled_from(REASONING_EFFORTS), unique=True)


@pytest.mark.invariant
@pytest.mark.parametrize("endpoint", sorted(TEXT_ENDPOINT_PROTOCOLS))
@given(facts=st.one_of(st.none(), _efforts), override=st.one_of(st.none(), _efforts, st.just(["invalid"])))
def test_snapshot_and_request_validation_agree(endpoint, facts, override):
    protocol = text_endpoint(endpoint)
    values = {"reasoning_efforts": None if facts is None else tuple(facts)}
    base = resolve(protocol, facts=values)
    if override is not None and not set(override) <= set(protocol.reasoning_efforts):
        with pytest.raises(InvalidOverrides):
            base.validate_overrides({"reasoning_efforts": override})
        return
    overrides = {} if override is None else base.validate_overrides({"reasoning_efforts": override})
    snapshot = resolve(protocol, facts=values, overrides=overrides)
    declared = facts if override is None else override
    expected = tuple(level for level in protocol.reasoning_efforts if declared is None or level in declared)
    assert snapshot.reasoning_efforts_known == (declared is not None)
    assert snapshot.allowed_reasoning_efforts == expected
    assert validate_reasoning_effort(None, endpoint=endpoint, snapshot=snapshot) is None
    for effort in REASONING_EFFORTS:
        if effort in expected:
            assert validate_reasoning_effort(effort, endpoint=endpoint, snapshot=snapshot) == effort
        else:
            with pytest.raises(UnsupportedReasoningEffortError):
                validate_reasoning_effort(effort, endpoint=endpoint, snapshot=snapshot)
