import pytest

from lib.generation.generation_queue import (
    DEDUPE_FACT_EXTRACTORS,
    TaskType,
    resolve_dedupe_fact_extractor,
)
from lib.project.asset_derivatives import DERIVATIVE_TASK_TYPE
from lib.project.asset_types import ASSET_SPECS


def test_every_task_type_is_explicitly_registered_in_dedupe_registry() -> None:
    assert set(DEDUPE_FACT_EXTRACTORS) == set(TaskType)
    for task_type in TaskType:
        extractor = DEDUPE_FACT_EXTRACTORS[task_type]
        assert extractor is None or callable(extractor)


def test_task_type_covers_all_asset_specs_and_derivative_task_type() -> None:
    registered_values = {member.value for member in TaskType}
    assert set(ASSET_SPECS.keys()) <= registered_values
    assert DERIVATIVE_TASK_TYPE in registered_values


def test_unregistered_task_type_fails_fast() -> None:
    with pytest.raises(ValueError, match="Unregistered generation task_type"):
        resolve_dedupe_fact_extractor("unknown_future_task_type")


def test_parameterized_task_types_extract_request_facts() -> None:
    text_extractor = resolve_dedupe_fact_extractor(TaskType.TEXT_EPISODE_SCRIPT)
    assert text_extractor is not None
    assert text_extractor({"episode": 1, "projects_root": "/legacy"}) == {"episode": 1}

    render_extractor = resolve_dedupe_fact_extractor(TaskType.RENDER_FINAL_CUT)
    assert render_extractor is not None
    assert render_extractor({"timeline_id": "tl-1", "revision": 2}) == {"timeline_id": "tl-1", "revision": 2}

    voice_extractor = resolve_dedupe_fact_extractor(TaskType.VOICE_SAMPLE)
    assert voice_extractor is not None
    assert voice_extractor({"voice": "v1", "prompt": "hello", "extra": "ignored"}) == {
        "voice": "v1",
        "prompt": "hello",
    }

    ref_extractor = resolve_dedupe_fact_extractor(TaskType.REFERENCE_VIDEO)
    assert ref_extractor is not None
    assert ref_extractor(
        {"reference_request_options": {"confirmed_request_duration_seconds": 5}}
    ) != ref_extractor({"reference_request_options": {"confirmed_request_duration_seconds": 10}})

    assert resolve_dedupe_fact_extractor(TaskType.STORYBOARD) is None
