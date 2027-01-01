import pytest
from pydantic import ValidationError

from lib.script.script_models import (
    AdEpisodeScript,
    AdShot,
    DramaScene,
    NarrationSegment,
    ReferenceVideoUnit,
    get_generated_assets,
    item_duration,
    script_duration_total,
)


class TestGetGeneratedAssets:
    @pytest.mark.parametrize("dirty", [["bad"], "bad", 123, None, 0, False])
    def test_normalizes_non_dict_container_to_empty_dict(self, dirty):
        assert get_generated_assets({"generated_assets": dirty}) == {}


class TestScriptModels:
    @pytest.mark.parametrize(
        ("model", "fields"),
        [
            (NarrationSegment, {"segment_id": "E1S01", "characters_in_segment": [], "novel_text": "原文"}),
            (DramaScene, {"scene_id": "E1S01", "characters_in_scene": []}),
        ],
    )
    def test_legacy_break_is_accepted_but_not_exposed(self, model, fields):
        shot = model.model_validate({**fields, "segment_break": True})
        assert "segment_break" not in shot.model_dump()
        assert "segment_break" not in model.model_json_schema()["properties"]

    def test_drama_scene_and_reference_unit_round_trip_inline_say_and_voiceover(self):
        scene = DramaScene(
            scene_id="E1S01",
            characters_in_scene=["王"],
            image_prompt="场景",
            video_prompt='转身 <say who="王">你来了。</say>',
            voiceover="多年以后，她仍记得那个夜晚。",
        )
        dumped_scene = scene.model_dump()
        assert dumped_scene["video_prompt"] == '转身 <say who="王">你来了。</say>'
        assert dumped_scene["voiceover"] == "多年以后，她仍记得那个夜晚。"
        assert "utterances" not in dumped_scene
        assert DramaScene.model_validate(dumped_scene) == scene

        unit = ReferenceVideoUnit(
            unit_id="E1U1",
            text='@[王] 转身 <say who="王">你来了。</say>',
            voiceover="那是命运的开端。",
            duration_seconds=5,
        )
        dumped_unit = unit.model_dump()
        assert dumped_unit["text"] == '@[王] 转身 <say who="王">你来了。</say>'
        assert dumped_unit["voiceover"] == "那是命运的开端。"
        assert "utterances" not in dumped_unit
        assert ReferenceVideoUnit.model_validate(dumped_unit) == unit

    @pytest.mark.parametrize(
        ("model", "payload"),
        [
            (
                NarrationSegment,
                {
                    "segment_id": "E1S01",
                    "novel_text": "原文",
                    "characters_in_segment": [],
                    "utterances": [],
                },
            ),
            (
                DramaScene,
                {
                    "scene_id": "E1S01",
                    "characters_in_scene": [],
                    "utterances": [],
                },
            ),
            (
                AdShot,
                {
                    "shot_id": "E1S01",
                    "section": "hook",
                    "voiceover_text": "",
                    "image_prompt": "场景",
                    "video_prompt": "转身",
                    "utterances": [],
                },
            ),
            (
                ReferenceVideoUnit,
                {
                    "unit_id": "E1U1",
                    "text": "转身",
                    "duration_seconds": 4,
                    "utterances": [],
                },
            ),
        ],
    )
    def test_all_unit_models_reject_legacy_utterances_field(self, model, payload):
        with pytest.raises(ValidationError) as exc_info:
            model.model_validate(payload)
        assert any(
            err["type"] == "extra_forbidden" and err["loc"] == ("utterances",) for err in exc_info.value.errors()
        )

    def test_segment_rejects_transition(self):
        """转场不属于脚本条目：带 transition_to_next 的分镜按未知字段拒绝。"""
        with pytest.raises(ValidationError) as exc_info:
            NarrationSegment.model_validate(
                {
                    "segment_id": "E1S01",
                    "duration_seconds": 4,
                    "novel_text": "x",
                    "characters_in_segment": [],
                    "image_prompt": "s",
                    "video_prompt": "a",
                    "transition_to_next": "cut",
                }
            )
        assert any(
            err["type"] == "extra_forbidden" and err["loc"] == ("transition_to_next",)
            for err in exc_info.value.errors()
        )

    def test_duration_rejects_zero(self):
        with pytest.raises(ValidationError):
            NarrationSegment(
                segment_id="E1S01",
                duration_seconds=0,
                novel_text="原文",
                characters_in_segment=["姜月茴"],
                image_prompt="场景",
                video_prompt="转身",
            )


class TestAdScriptModels:
    """广告/短片剧本骨架：平铺 shots[]，口播文案一等。"""

    def test_ad_shot_requires_voiceover_text_field(self):
        with pytest.raises(ValidationError):
            AdShot.model_validate(
                {
                    "shot_id": "E1S01",
                    "section": "hook",
                    "duration_seconds": 3,
                    "image_prompt": "场景",
                    "video_prompt": "转身",
                }
            )

    def test_ad_response_schema_still_requires_prompts(self):
        required = AdEpisodeScript.model_json_schema()["$defs"]["AdShot"]["required"]

        assert {"image_prompt", "video_prompt"} <= set(required)


class TestItemDurationCoercion:
    @pytest.mark.parametrize(("kind", "expected"), [("segments", 4), ("scenes", 8), ("shots", 0), ("video_units", 0)])
    @pytest.mark.parametrize(
        "dirty",
        [
            {},
            {"duration_seconds": None},
            {"duration_seconds": True},
            {"duration_seconds": False},
            {"duration_seconds": 0},
            {"duration_seconds": -5},
            {"duration_seconds": "6"},
            {"duration_seconds": "six"},
            {"duration_seconds": 4.5},
        ],
    )
    def test_dirty_values_fall_back_by_kind(self, kind: str, expected: int, dirty: dict):
        assert item_duration(kind, dirty) == expected

    def test_script_total_sums_mixed_dirty_items(self):
        items = [
            {"duration_seconds": 5},
            "junk_not_a_dict",
            {},
            {"duration_seconds": None},
            {"duration_seconds": -5},
        ]
        assert script_duration_total("segments", items) == 17
