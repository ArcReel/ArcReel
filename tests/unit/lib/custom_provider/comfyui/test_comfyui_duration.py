import pytest

from lib.capabilities.kernel import EndpointDurations, FixedDuration
from lib.custom_provider.comfyui.capabilities import (
    comfyui_description,
    default_supported_durations,
    duration_is_fixed,
    frame_rate_is_missing,
    native_duration,
)
from lib.custom_provider.comfyui.request_builder import build_workflow
from lib.custom_provider.endpoint_test import EndpointTestParameters, preview_comfyui_request
from tests.factories import comfyui_endpoint_definition


def _definition(*seconds: object):
    definition = comfyui_endpoint_definition()
    del definition["bindings"]["fps"]
    targets = []
    for index, value in enumerate(seconds, start=10):
        node = str(index)
        definition["workflow"][node] = {"class_type": "PrimitiveFloat", "inputs": {"value": value}}
        targets.append({"node": node, "class_type": "PrimitiveFloat", "input": "value"})
    definition["bindings"]["duration"] = targets
    return definition


@pytest.mark.parametrize("seconds", [(5,), (5.0,), (5, 5.0)])
def test_native_seconds_require_no_frame_rate(seconds):
    definition = _definition(*seconds)
    assert not duration_is_fixed(definition["bindings"])
    assert not frame_rate_is_missing(definition)
    assert native_duration(definition) == 5
    assert default_supported_durations(definition) == [5]
    assert comfyui_description(definition, "video").duration == EndpointDurations((5,))


@pytest.mark.parametrize(
    "literals", [(5.5,), (0,), (-3,), (True,), (["3", 0],), ("5",), (float("inf"),), (float("nan"),), (5, 6), (5, 5.5)]
)
def test_invalid_or_inconsistent_seconds_offer_no_duration_tiers(literals):
    definition = _definition(*literals)
    assert not duration_is_fixed(definition["bindings"])
    assert not frame_rate_is_missing(definition)
    assert native_duration(definition) is None
    assert default_supported_durations(definition) == []
    assert comfyui_description(definition, "video").duration == FixedDuration("no_whole_seconds")


def test_no_duration_targets_preserves_the_frame_based_modes():
    definition = _definition()
    assert duration_is_fixed(definition["bindings"])
    assert comfyui_description(definition, "video").duration == FixedDuration("no_frames")
    definition["workflow"]["5"]["inputs"]["length"] = 81
    definition["bindings"]["frames"] = [{"node": "5", "input": "length", "class_type": "EmptyLatentImage"}]
    assert frame_rate_is_missing(definition)
    definition["bindings"]["frames"][0]["fps"] = 16
    assert native_duration(definition) == 5
    built = build_workflow(definition, prompt="p", aspect_ratio="16:9", duration_seconds=7)
    assert built.frames == 113
    assert built.duration is None


def test_direct_seconds_take_precedence_even_before_validation():
    definition = _definition(5)
    definition["workflow"]["5"]["inputs"]["length"] = 49
    definition["bindings"]["frames"] = [{"node": "5", "input": "length", "class_type": "EmptyLatentImage"}]
    assert not frame_rate_is_missing(definition)
    definition["bindings"]["frames"][0]["fps"] = 16
    assert native_duration(definition) == 5
    built = build_workflow(definition, prompt="p", aspect_ratio="16:9", duration_seconds=7)
    assert built.duration == 7
    assert built.frames is None
    assert built.workflow["5"]["inputs"]["length"] == 49


@pytest.mark.parametrize(
    ("literals", "requested", "written"),
    [((5.0, 5), 7.0, 7), ((5.0, 5), None, None), ((5, 5.5), 7, None), ((5, 6), 7, None)],
)
def test_build_and_preview_agree_on_every_duration_target(literals, requested, written):
    definition = _definition(*literals)
    built = build_workflow(definition, prompt="p", aspect_ratio="16:9", duration_seconds=requested)
    assert built.duration == written
    assert built.frames is None
    params = EndpointTestParameters(model="example", prompt="p", duration_seconds=requested)
    preview = preview_comfyui_request(definition, params)
    assert preview.conversions is not None
    assert preview.conversions["duration_seconds"] == requested
    assert preview.conversions["duration"] == written
    assert preview.conversions["frames"] is None
    assert isinstance(preview.submit.body, dict)
    for graph in (built.workflow, preview.submit.body["prompt"]):
        values = tuple(graph[node]["inputs"]["value"] for node in ("10", "11"))
        if written is None:
            assert values == literals
        else:
            assert values == (written, written)
            assert all(type(value) is int for value in values)
