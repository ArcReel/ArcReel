import unicodedata
from typing import ClassVar

import pytest
import yaml

from lib.prompts.prompt_utils import (
    build_drama_video_prompt,
    image_prompt_to_yaml,
    normalize_video_prompt,
    render_storyboard_video_prompt,
    split_avoid_lines,
    utterances_to_dialogue,
)


class TestPromptUtils:
    def test_image_prompt_to_yaml_keeps_expected_shape(self):
        data = {
            "scene": "夜雨中的街道",
            "composition": {
                "shot_type": "Medium Shot",
                "lighting": "路灯暖光",
                "ambiance": "薄雾",
            },
        }

        text = image_prompt_to_yaml(data, "Anime")
        parsed = yaml.safe_load(text)
        assert list(parsed) == ["Style", "Scene", "Composition", "Avoid"]
        assert parsed["Style"] == "Anime"
        assert parsed["Scene"] == "夜雨中的街道"
        assert parsed["Composition"]["shot_type"] == "Medium Shot"
        assert parsed["Avoid"] == "水印、多余文字、Logo"


def _utterance(speaker: str | None, text: str) -> dict[str, object]:
    return {"kind": "dialogue", "speaker": speaker, "text": text}


_BASE_PROMPT = {"action": "抬头观察", "camera_motion": "Static", "ambiance_audio": "雨声"}

_NAME_NFC = unicodedata.normalize("NFC", "Hiếu")
_NAME_NFD = unicodedata.normalize("NFD", "Hiếu")


class TestBuildDramaVideoPrompt:
    """两注入点共用的 drama dialogue + Voice_Profiles 出口。"""

    def test_one_entry_per_speaker_deduped_in_order(self):
        utterances = [_utterance("姜月茴", "有人吗"), _utterance("王", "嗯"), _utterance("姜月茴", "走吧")]
        characters = {"姜月茴": {"voice_style": "清冷"}, "王": {"voice_style": "低沉"}}
        prompt = build_drama_video_prompt(_BASE_PROMPT, utterances, characters=characters)
        assert prompt["voice_profiles"] == [
            {"Speaker": "姜月茴", "Voice_Style": "清冷"},
            {"Speaker": "王", "Voice_Style": "低沉"},
        ]
        assert [d["speaker"] for d in prompt["dialogue"]] == ["姜月茴", "王", "姜月茴"]

    def test_script_carried_voice_profiles_never_survive(self):
        carried = {**_BASE_PROMPT, "voice_profiles": [{"Speaker": "赝品", "Voice_Style": "越权"}]}
        assert "voice_profiles" not in build_drama_video_prompt(carried, [], characters=None)
        prompt = build_drama_video_prompt(carried, [_utterance("王", "嗯")], characters={"王": {"voice_style": "低沉"}})
        assert prompt["voice_profiles"] == [{"Speaker": "王", "Voice_Style": "低沉"}]

    def test_nfc_nfd_same_speaker_deduped_to_one_profile(self):
        utterances = [_utterance(_NAME_NFC, "một"), _utterance(_NAME_NFD, "hai")]
        prompt = build_drama_video_prompt(_BASE_PROMPT, utterances, characters={_NAME_NFC: {"voice_style": "trầm"}})
        assert prompt["voice_profiles"] == [{"Speaker": _NAME_NFC, "Voice_Style": "trầm"}]

    def test_robust_to_dirty_data(self):
        for utterances, characters in (
            ([], {}),
            ([_utterance(None, "x")], {}),
            ([_utterance("王", "x")], {"王": "not-a-dict"}),
            ([_utterance("王", "x")], "not-a-dict"),
        ):
            prompt = build_drama_video_prompt(_BASE_PROMPT, utterances, characters=characters)
            assert "voice_profiles" not in prompt


class TestUtterancesToDialogue:
    def test_takes_dialogue_kind_in_order_maps_text_to_line(self):
        utterances = [
            {"kind": "voiceover", "speaker": None, "text": "旁白一"},
            {"kind": "dialogue", "speaker": "姜月茴", "text": "你来了。"},
            {"kind": "voiceover", "speaker": None, "text": "旁白二"},
            {"kind": "dialogue", "speaker": "王", "text": "嗯。"},
        ]
        assert utterances_to_dialogue(utterances) == [
            {"speaker": "姜月茴", "line": "你来了。"},
            {"speaker": "王", "line": "嗯。"},
        ]

    def test_robust_to_dirty_data(self):
        assert utterances_to_dialogue(None) == []
        assert utterances_to_dialogue("nope") == []
        assert utterances_to_dialogue([1, "x", {"kind": "dialogue", "speaker": " ", "text": " "}]) == []

    def test_drops_dialogue_missing_speaker_or_text(self):
        utterances = [
            {"kind": "dialogue", "speaker": "", "text": "无主台词"},
            {"kind": "dialogue", "speaker": "王", "text": ""},
            {"kind": "dialogue", "speaker": "姜月茴", "text": "你来了。"},
        ]
        assert utterances_to_dialogue(utterances) == [{"speaker": "姜月茴", "line": "你来了。"}]


class TestSplitAvoidLines:
    """正文里的排除项行按前缀识别，正文与排除项文本各自成形。"""

    def test_every_avoid_line_is_lifted_in_order(self):
        body, avoid = split_avoid_lines("一只猫\n\nAvoid: 水印\n\n镜头推近\n\nAvoid: 模糊、畸变")

        assert body == "一只猫\n\n镜头推近"
        assert avoid == "水印，模糊、畸变"

    def test_an_indented_avoid_line_stays_in_the_body(self):
        """前缀顶行起才算声明行；缩进的 Avoid 是正文自己的措辞。"""
        body, avoid = split_avoid_lines("一只猫\n  Avoid: 水印")

        assert body == "一只猫\n  Avoid: 水印"
        assert avoid == ""


class TestNormalizeVideoPrompt:
    @pytest.mark.parametrize("blank", [{"action": ""}, "", "   "])
    def test_blank_prompt_is_rejected(self, blank):
        with pytest.raises(ValueError, match=r"prompt(\.action)? must not be empty"):
            normalize_video_prompt(blank)


class TestRenderStoryboardVideoPrompt:
    """文本形态的最终渲染出口：正文即提示词主体，drama 的发声声明由渲染层按 utterances 追加。"""

    ITEM: ClassVar[dict[str, object]] = {"utterances": [{"kind": "dialogue", "speaker": "王", "text": "你来了。"}]}
    CHARACTERS: ClassVar[dict[str, object]] = {"王": {"voice_style": "低沉沙哑"}}

    def _render(self, prompt: object, *, content_mode: str = "drama") -> str:
        return render_storyboard_video_prompt(
            prompt, self.ITEM, content_mode=content_mode, voice_characters=self.CHARACTERS
        )

    @pytest.mark.parametrize("prompt", ["镜头缓缓推近", {"action": "起身", "camera_motion": "Static"}])
    def test_both_forms_exclude_logos_and_keep_one_avoid_line_on_rerender(self, prompt):
        rendered = self._render(prompt)
        assert rendered.endswith("Avoid: BGM、文字字幕、水印、Logo")
        assert self._render(rendered) == rendered
        assert rendered.count("Avoid:") == 1

    def test_speech_sections_already_in_body_are_not_appended_twice(self):
        """结构化 → 文本以当前渲染结果为初值：正文已带发声声明段时不叠出第二份。"""
        seed = self._render({"action": "起身", "camera_motion": "Static", "ambiance_audio": "风声"})

        assert self._render(seed) == seed
        assert seed.count("Line: 你来了。") == 1
        assert seed.count("Voice_Style: 低沉沙哑") == 1
