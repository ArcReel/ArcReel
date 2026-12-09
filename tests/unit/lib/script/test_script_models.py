import pytest
from pydantic import ValidationError

from lib.script.script_models import (
    AdEpisodeScript,
    AdShot,
    Composition,
    DramaEpisodeScript,
    DramaScene,
    DramaVideoPrompt,
    ImagePrompt,
    NarrationEpisodeScript,
    NarrationSegment,
    NarrationVisualEpisodeScript,
    NarrationVisualSegment,
    Utterance,
    VideoPrompt,
    get_generated_assets,
    item_duration,
    script_duration_total,
)


class TestGetGeneratedAssets:
    @pytest.mark.parametrize("dirty", [["bad"], "bad", 123, None, 0, False])
    def test_normalizes_non_dict_container_to_empty_dict(self, dirty):
        assert get_generated_assets({"generated_assets": dirty}) == {}


def _image_prompt() -> ImagePrompt:
    return ImagePrompt(
        scene="场景",
        composition=Composition(shot_type="Medium Shot", lighting="暖光", ambiance="薄雾"),
    )


def _video_prompt() -> VideoPrompt:
    return VideoPrompt(action="转身", camera_motion="Static", ambiance_audio="风声")


def _drama_video_prompt() -> DramaVideoPrompt:
    return DramaVideoPrompt(action="转身", camera_motion="Static", ambiance_audio="风声")


class TestScriptModels:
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
            image_prompt=_image_prompt(),
            video_prompt=_drama_video_prompt(),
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

    def test_drama_scene_migrates_legacy_dialogue_and_voiceover(self):
        """存量 drama 读时迁移：旧 video_prompt.dialogue + voiceover 合成 utterances 并剥离旧字段。"""
        legacy = {
            "scene_id": "E1S01",
            "characters_in_scene": ["王"],
            "image_prompt": {
                "scene": "s",
                "composition": {"shot_type": "Medium Shot", "lighting": "l", "ambiance": "a"},
            },
            "video_prompt": {
                "action": "a",
                "camera_motion": "Static",
                "ambiance_audio": "x",
                "dialogue": [{"speaker": "王", "line": "你来了。"}],
            },
            "voiceover": ["多年以后，她仍记得那个夜晚。"],
        }
        scene = DramaScene.model_validate(legacy)
        assert scene.utterances == [
            Utterance(kind="dialogue", speaker="王", text="你来了。"),
            Utterance(kind="voiceover", text="多年以后，她仍记得那个夜晚。"),
        ]
        assert not hasattr(scene, "voiceover")
        assert "dialogue" not in scene.video_prompt.model_dump()

    def test_duration_rejects_out_of_range(self):
        """duration_seconds 拒绝范围外的值。"""
        with pytest.raises(ValidationError):
            NarrationSegment(
                segment_id="E1S01",
                duration_seconds=0,
                novel_text="原文",
                characters_in_segment=["姜月茴"],
                image_prompt=ImagePrompt(
                    scene="场景",
                    composition=Composition(shot_type="Medium Shot", lighting="暖光", ambiance="薄雾"),
                ),
                video_prompt=VideoPrompt(action="转身", camera_motion="Static", ambiance_audio="风声"),
            )
        with pytest.raises(ValidationError):
            NarrationSegment(
                segment_id="E1S01",
                duration_seconds=61,
                novel_text="原文",
                characters_in_segment=["姜月茴"],
                image_prompt=ImagePrompt(
                    scene="场景",
                    composition=Composition(shot_type="Medium Shot", lighting="暖光", ambiance="薄雾"),
                ),
                video_prompt=VideoPrompt(action="转身", camera_motion="Static", ambiance_audio="风声"),
            )


class TestNarrationVisualLayerHasNoDialogue:
    """旁白/解说片段不写台词（ADR 0089）：提示词编写的视觉层不能产出非空 dialogue。"""

    @staticmethod
    def _visual_segment(**video_prompt_overrides) -> dict:
        video_prompt = {"action": "转身", "camera_motion": "Static", "ambiance_audio": "风声", **video_prompt_overrides}
        return {
            "segment_id": "E1S01",
            "image_prompt": _image_prompt().model_dump(),
            "video_prompt": video_prompt,
        }

    def test_response_schema_does_not_expose_dialogue(self):
        schema = NarrationVisualEpisodeScript.model_json_schema()
        video_prompt_refs = [
            definition for definition in schema["$defs"].values() if "camera_motion" in definition.get("properties", {})
        ]
        assert video_prompt_refs
        for definition in video_prompt_refs:
            assert "dialogue" not in definition["properties"]

    def test_rejects_non_empty_dialogue(self):
        with pytest.raises(ValidationError):
            NarrationVisualSegment.model_validate(
                self._visual_segment(dialogue=[{"speaker": "姜月茴", "line": "等等"}])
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
                    "image_prompt": _image_prompt(),
                    "video_prompt": _video_prompt(),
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


class TestEnumDriftNormalization:
    """非约束解码通道（代理网关等）下的枚举风格漂移归一。

    schema 的 enum 只有在供应商执行约束解码时才是硬约束；代理网关/兼容通道放任模型
    自由发挥时，枚举值会漂移成大写/小写蛇形（MEDIUM_SHOT / medium_shot）甚至
    词表外近义词（wide_shot / dolly_in / orbit）。校验层做机械归一 + 别名映射 +
    未知值降级默认，避免可挽救的风格漂移让整集剧本生成失败。
    """

    @staticmethod
    def _composition(shot_type: str) -> dict:
        return {"shot_type": shot_type, "lighting": "夕阳侧光", "ambiance": "广场人群环绕"}

    @staticmethod
    def _video_prompt(camera_motion: str, **extra: object) -> dict:
        return {"action": "旋转舞动", "camera_motion": camera_motion, "ambiance_audio": "广场音乐", **extra}

    @pytest.mark.parametrize(
        ("drifted", "expected"),
        [
            ("MEDIUM_SHOT", "Medium Shot"),
            ("medium_shot", "Medium Shot"),
            ("CLOSE_UP", "Close-up"),
            ("MEDIUM_CLOSE_UP", "Medium Close-up"),
            ("medium_long_shot", "Medium Long Shot"),
            ("extreme  close-up", "Extreme Close-up"),
        ],
    )
    def test_shot_type_normalizes_case_and_separators(self, drifted: str, expected: str):
        comp = Composition.model_validate(self._composition(drifted))
        assert comp.shot_type == expected

    @pytest.mark.parametrize(
        ("drifted", "expected"),
        [
            ("ZOOM_OUT", "Zoom Out"),
            ("static", "Static"),
            ("TILT_UP", "Tilt Up"),
            ("pan_right", "Pan Right"),
            ("tracking shot", "Tracking Shot"),
            ("PUSH_IN", "Push In"),
            ("truck-left", "Truck Left"),
            ("pedestal_down", "Pedestal Down"),
            ("orbit", "Orbit"),
        ],
    )
    def test_camera_motion_normalizes_case_and_separators(self, drifted: str, expected: str):
        vp = VideoPrompt.model_validate(self._video_prompt(drifted))
        assert vp.camera_motion == expected

    @pytest.mark.parametrize("drifted", ["WIDE_SHOT", "第一视角特写"])
    def test_out_of_vocab_shot_type_falls_back_to_default_with_warning(self, caplog, drifted: str):
        """词表外值不做语义近义映射（穷举不全），一律降级默认并 warn 保留原值。"""
        with caplog.at_level("WARNING", logger="lib.script.script_models"):
            comp = Composition.model_validate(self._composition(drifted))
        assert comp.shot_type == "Medium Shot"
        assert drifted in caplog.text

    @pytest.mark.parametrize("drifted", ["dolly_in", "crane_up_spiral"])
    def test_out_of_vocab_camera_motion_falls_back_to_default_with_warning(self, caplog, drifted: str):
        with caplog.at_level("WARNING", logger="lib.script.script_models"):
            vp = VideoPrompt.model_validate(self._video_prompt(drifted))
        assert vp.camera_motion == "Static"
        assert drifted in caplog.text

    def test_llm_schema_still_declares_enum(self):
        """BeforeValidator 不得改变 LLM 侧 schema：enum 仍是约束解码通道的硬约束。"""
        comp_schema = Composition.model_json_schema()
        assert comp_schema["properties"]["shot_type"]["enum"] == [
            "Extreme Close-up",
            "Close-up",
            "Medium Close-up",
            "Medium Shot",
            "Medium Long Shot",
            "Long Shot",
            "Extreme Long Shot",
            "Over-the-shoulder",
            "Point-of-view",
        ]
        vp_schema = VideoPrompt.model_json_schema()
        assert vp_schema["properties"]["camera_motion"]["enum"] == [
            "Static",
            "Pan Left",
            "Pan Right",
            "Tilt Up",
            "Tilt Down",
            "Zoom In",
            "Zoom Out",
            "Push In",
            "Pull Out",
            "Truck Left",
            "Truck Right",
            "Pedestal Up",
            "Pedestal Down",
            "Orbit",
            "Tracking Shot",
            "Shake",
        ]


class TestLLMSchemaExclusion:
    """LLM 看到的 JSON schema 必须排除 note / generated_assets / duration_override / 顶层 duration_seconds。"""

    def _walk(self, obj, *, path=""):
        """遍历 schema 树，yield (path, key) 对所有 properties 键。"""
        if isinstance(obj, dict):
            if "properties" in obj and isinstance(obj["properties"], dict):
                for key in obj["properties"]:
                    yield (path, key)
            for k, v in obj.items():
                yield from self._walk(v, path=f"{path}/{k}")
        elif isinstance(obj, list):
            for i, item in enumerate(obj):
                yield from self._walk(item, path=f"{path}[{i}]")

    def test_schema_excludes_hook_and_teaser_including_derived_models(self):
        """hook / next_episode_teaser 由分集账本注入，LLM 不该看到——
        含 build_*_script_model 动态约束子类（response_schema 实际取自它们）。"""
        from lib.script.script_models import (
            ReferenceVideoScript,
            build_episode_script_model,
        )

        models = (
            NarrationEpisodeScript,
            DramaEpisodeScript,
            ReferenceVideoScript,
            build_episode_script_model("narration", [4, 6, 8]),
            build_episode_script_model("drama", [4, 6, 8]),
        )
        for model in models:
            top_props = set(model.model_json_schema()["properties"].keys())
            assert "hook" not in top_props, f"{model.__name__} 顶层不应有 hook"
            assert "next_episode_teaser" not in top_props, f"{model.__name__} 顶层不应有 next_episode_teaser"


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
                    "image_prompt": {
                        "scene": "s",
                        "composition": {"shot_type": "Medium Shot", "lighting": "l", "ambiance": "a"},
                    },
                    "video_prompt": {"action": "a", "camera_motion": "Static", "ambiance_audio": "x"},
                    "transition_to_next": "cut",
                }
            )
