import pytest
from pydantic import ValidationError

from lib.script.script_models import (
    AdEpisodeScript,
    AdShot,
    DramaScene,
    NarrationSegment,
    Utterance,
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

    def test_drama_scene_utterances_round_trips_ordered(self):
        """utterances 按时序接受 dialogue / voiceover 混合条目并 round-trip 不丢、不重排。"""
        utterances = [
            Utterance(kind="voiceover", text="多年以后，她仍记得那个夜晚。"),
            Utterance(kind="dialogue", speaker="王", text="你来了。"),
            Utterance(kind="voiceover", text="那是命运的开端。"),
        ]
        scene = DramaScene(
            scene_id="E1S01",
            characters_in_scene=["王"],
            image_prompt="场景",
            video_prompt="转身",
            utterances=utterances,
        )
        dumped = scene.model_dump()
        assert dumped["utterances"] == [
            {"kind": "voiceover", "speaker": None, "text": "多年以后，她仍记得那个夜晚。"},
            {"kind": "dialogue", "speaker": "王", "text": "你来了。"},
            {"kind": "voiceover", "speaker": None, "text": "那是命运的开端。"},
        ]
        assert DramaScene.model_validate(dumped).utterances == utterances

    def test_utterance_dialogue_requires_speaker(self):
        """kind ⇄ speaker：dialogue 必带非空 speaker，缺失 / 空白则校验失败。"""
        with pytest.raises(ValidationError):
            Utterance(kind="dialogue", text="台词无说话人")
        with pytest.raises(ValidationError):
            Utterance(kind="dialogue", speaker="   ", text="空白说话人")

    def test_utterance_voiceover_rejects_speaker(self):
        """kind ⇄ speaker：voiceover 不得带 speaker。"""
        with pytest.raises(ValidationError):
            Utterance(kind="voiceover", speaker="王", text="画外音不该有说话人")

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
    """剧本条目时长的脏数据归一——单一真相源，读时计算/写盘重算/落盘估算三处共用。

    校验失败降级保存的原始 dict 会把 None/bool/负数/字符串/缺失等脏值带到读路径，
    历史上三份兜底表 + 三套守卫互异（读时计算侧缺 None 守卫致 sum() TypeError、
    项目列表 API 5xx）。此处穷举脏值矩阵 × 四骨架，锁定单点化后的统一口径。
    """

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


class TestRuntimeBackwardCompat:
    """LLM schema 隐藏的字段在 Python 端 model_validate 时仍能接受旧数据,并由 default 兜底。"""

    def test_segment_rejects_transition(self):
        """转场不属于脚本条目：带 transition_to_next 的分镜按未知字段拒绝。"""
        with pytest.raises(ValidationError):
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
