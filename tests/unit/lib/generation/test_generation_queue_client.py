"""Pure unit tests for TaskSpec.from_request validation and normalization."""

import pytest

from lib.generation.generation_queue_client import TaskSpec, TaskSpecValidationError


def test_video_and_storyboard_valid_specs_and_extra_payload_merging():
    v_spec = TaskSpec.from_request(
        task_type="video",
        media_type="video",
        resource_id="S01",
        prompt={"action": "转身", "camera_motion": "Static", "dialogue": [{"speaker": "甲", "line": "走"}]},
        script_file="episode_1.json",
        extra_payload={"duration_seconds": 8, "seed": 42},
    )
    assert v_spec.payload == {
        "prompt": {"action": "转身", "camera_motion": "Static", "dialogue": [{"speaker": "甲", "line": "走"}]},
        "script_file": "episode_1.json",
        "duration_seconds": 8,
        "seed": 42,
    }

    sb_spec = TaskSpec.from_request(
        task_type="storyboard",
        media_type="image",
        resource_id="S01",
        prompt={"scene": "黄昏的码头", "composition": "medium"},
        script_file="e.json",
    )
    assert sb_spec.payload == {"prompt": {"scene": "黄昏的码头", "composition": "medium"}, "script_file": "e.json"}

    ref_spec = TaskSpec.from_request(
        task_type="reference_video",
        media_type="video",
        resource_id="E1U1",
        prompt="Shot 1 (3s): @张三 推门",
        script_file="episode_1.json",
    )
    assert ref_spec.payload == {"script_file": "episode_1.json"}

    assert TaskSpec.from_request(task_type="tts", media_type="audio", resource_id="E1S01", prompt=None).payload == {
        "prompt": None
    }
    assert TaskSpec.from_request(task_type="tts", media_type="audio", resource_id="E1S01", prompt="夜色").payload == {
        "prompt": "夜色"
    }


@pytest.mark.parametrize("task_type", ["character", "scene", "prop", "product"])
def test_asset_sheet_specs_take_no_prompt(task_type: str):
    assert TaskSpec.from_request(task_type=task_type, media_type="image", resource_id="张三").payload == {}
    with pytest.raises(ValueError, match="take no prompt"):
        TaskSpec.from_request(task_type=task_type, media_type="image", resource_id="张三", prompt="x")


@pytest.mark.parametrize(
    ("kwargs", "expected_code"),
    [
        ({"task_type": "video", "media_type": "video", "resource_id": "", "prompt": "跑"}, "resource_id_required"),
        ({"task_type": "video", "media_type": "video", "resource_id": "   ", "prompt": "跑"}, "resource_id_required"),
        ({"task_type": "video", "media_type": "video", "resource_id": "../bad", "prompt": "跑"}, "invalid_resource_id"),
        ({"task_type": "video", "media_type": "video", "resource_id": "S1", "prompt": "   "}, "prompt_text_empty"),
        (
            {"task_type": "video", "media_type": "video", "resource_id": "S1", "prompt": {"scene": "x"}},
            "video_prompt_must_be_string_or_action_object",
        ),
        (
            {"task_type": "video", "media_type": "video", "resource_id": "S1", "prompt": {"action": "  "}},
            "video_prompt_action_empty",
        ),
        (
            {"task_type": "video", "media_type": "video", "resource_id": "S1", "prompt": {"action": None}},
            "video_prompt_action_empty",
        ),
        (
            {
                "task_type": "video",
                "media_type": "video",
                "resource_id": "S1",
                "prompt": {"action": "a", "dialogue": "b"},
            },
            "video_prompt_dialogue_array",
        ),
        (
            {"task_type": "video", "media_type": "video", "resource_id": "S1", "prompt": 123},
            "prompt_must_be_string_or_object",
        ),
        (
            {"task_type": "storyboard", "media_type": "image", "resource_id": "S1", "prompt": "  "},
            "prompt_text_empty",
        ),
        (
            {"task_type": "storyboard", "media_type": "image", "resource_id": "S1", "prompt": {"action": "x"}},
            "prompt_must_be_string_or_scene_object",
        ),
        (
            {"task_type": "storyboard", "media_type": "image", "resource_id": "S1", "prompt": {"scene": " "}},
            "prompt_scene_empty",
        ),
        (
            {"task_type": "storyboard", "media_type": "image", "resource_id": "S1", "prompt": {"scene": 123}},
            "prompt_scene_empty",
        ),
        (
            {"task_type": "reference_video", "media_type": "video", "resource_id": "E1U1", "prompt": "\n "},
            "prompt_text_empty",
        ),
        ({"task_type": "tts", "media_type": "audio", "resource_id": "E1S01", "prompt": " \n"}, "prompt_text_empty"),
        (
            {"task_type": "tts", "media_type": "audio", "resource_id": "E1S01", "prompt": {"text": "x"}},
            "tts_prompt_must_be_string_or_null",
        ),
    ],
)
def test_task_spec_validation_errors(kwargs: dict, expected_code: str):
    with pytest.raises(TaskSpecValidationError) as exc:
        TaskSpec.from_request(**kwargs)
    assert exc.value.code == expected_code


@pytest.mark.parametrize(
    ("task_type", "media_type", "extra"),
    [
        ("video", "video", {"prompt": "override"}),
        ("video", "video", {"script_file": "../escape.json"}),
        ("tts", "audio", {"text": "override"}),
    ],
)
def test_extra_payload_cannot_override_reserved_keys(task_type: str, media_type: str, extra: dict):
    with pytest.raises(ValueError, match="extra_payload contains reserved keys"):
        TaskSpec.from_request(
            task_type=task_type,
            media_type=media_type,
            resource_id="S01",
            prompt="跑",
            script_file="e.json",
            extra_payload=extra,
        )
