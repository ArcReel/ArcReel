from typing import ClassVar

import pytest

from lib.prompts.prompt_utils import (
    render_storyboard_video_prompt,
    split_avoid_lines,
    utterances_to_dialogue,
)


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


class TestRenderStoryboardVideoPrompt:
    ITEM: ClassVar[dict[str, object]] = {"utterances": [{"kind": "dialogue", "speaker": "王", "text": "你来了。"}]}
    CHARACTERS: ClassVar[dict[str, object]] = {"王": {"voice_style": "低沉沙哑"}}

    def _render(self, prompt: object, *, content_mode: str = "drama") -> str:
        return render_storyboard_video_prompt(
            prompt, self.ITEM, content_mode=content_mode, voice_characters=self.CHARACTERS
        )

    def test_dialogue_and_voice_style_are_rendered_only_for_the_request(self):
        rendered = self._render("镜头推近")
        assert self._render(rendered) == rendered
        assert rendered.endswith("Avoid: BGM、文字字幕、水印、Logo")
        assert "Voice_Profiles:" not in rendered
        assert "Dialogue:" not in rendered
        assert rendered.count("王的声音特征：低沉沙哑。") == 1
        assert rendered.count("王说：“你来了。”") == 1
        assert "声音特征" not in render_storyboard_video_prompt(
            "镜头推近", self.ITEM, content_mode="drama", voice_characters=None
        )

    def test_inline_say_renders_in_place_and_is_idempotent(self):
        inline_prompt = '镜头缓推，王转身，<say who="王">你来了 &amp; 请坐。</say> 他拉木椅。'
        rendered = render_storyboard_video_prompt(
            inline_prompt,
            {"utterances": []},
            content_mode="drama",
            voice_characters=self.CHARACTERS,
        )
        assert (
            render_storyboard_video_prompt(
                rendered,
                {"utterances": []},
                content_mode="drama",
                voice_characters=self.CHARACTERS,
            )
            == rendered
        )
        assert "王的声音特征：低沉沙哑。" in rendered
        assert "镜头缓推，王转身，王说：“你来了 & 请坐。” 他拉木椅。" in rendered
        assert "<say" not in rendered
        assert "Voice_Profiles:" not in rendered
        assert "Dialogue:" not in rendered

    def test_inline_say_coexisting_with_legacy_utterances_renders_both_speakers(self):
        rendered = render_storyboard_video_prompt(
            '镜头缓推，<say who="王">你来了。</say>',
            {"utterances": [{"kind": "dialogue", "speaker": "李", "text": "久等了。"}]},
            content_mode="drama",
            voice_characters={**self.CHARACTERS, "李": {"voice_style": "清亮克制"}},
        )
        assert "王的声音特征：低沉沙哑。" in rendered
        assert "李的声音特征：清亮克制。" in rendered
        assert "王说：“你来了。”" in rendered
        assert "李说：“久等了。”" in rendered

    def test_inline_say_with_prefix_speaker_name_does_not_swallow_shorter_legacy_utterance(self):
        rendered = render_storyboard_video_prompt(
            '镜头缓推，<say who="小林晓">快走</say>',
            {"utterances": [{"kind": "dialogue", "speaker": "林晓", "text": "快走"}]},
            content_mode="drama",
            voice_characters={"小林晓": {"voice_style": "稚嫩清脆"}, "林晓": {"voice_style": "成熟坚定"}},
        )
        assert "小林晓说：“快走”" in rendered
        assert "\n\n林晓说：“快走”" in rendered
        assert (
            render_storyboard_video_prompt(
                rendered,
                {"utterances": [{"kind": "dialogue", "speaker": "林晓", "text": "快走"}]},
                content_mode="drama",
                voice_characters={"小林晓": {"voice_style": "稚嫩清脆"}, "林晓": {"voice_style": "成熟坚定"}},
            )
            == rendered
        )

        same_item = {"utterances": [{"kind": "dialogue", "speaker": "王", "text": "你来了。"}]}
        once = render_storyboard_video_prompt(
            '镜头缓推，<say who="王">你来了。</say>',
            same_item,
            content_mode="drama",
            voice_characters=self.CHARACTERS,
        )
        twice = render_storyboard_video_prompt(
            once,
            same_item,
            content_mode="drama",
            voice_characters=self.CHARACTERS,
        )
        assert twice == once
        assert twice.count("王说：“你来了。”") == 1

        deriv_item = {"utterances": [{"kind": "dialogue", "speaker": "林晓", "text": "快走"}]}
        deriv_once = render_storyboard_video_prompt(
            '镜头缓推，<say who="林晓/少年">快走</say>',
            deriv_item,
            content_mode="drama",
            voice_characters={"林晓": {"voice_style": "成熟坚定"}},
        )
        deriv_twice = render_storyboard_video_prompt(
            deriv_once,
            deriv_item,
            content_mode="drama",
            voice_characters={"林晓": {"voice_style": "成熟坚定"}},
        )
        assert deriv_twice == deriv_once
        assert "林晓说：“快走”" not in deriv_twice

        hyphen_item = {"utterances": [{"kind": "dialogue", "speaker": "Marie", "text": "快走"}]}
        hyphen_once = render_storyboard_video_prompt(
            '镜头缓推，<say who="Anne-Marie">快走</say>',
            hyphen_item,
            content_mode="drama",
            voice_characters={"Anne-Marie": {"voice_style": "柔和"}, "Marie": {"voice_style": "清亮"}},
        )
        assert "Anne-Marie说：“快走”" in hyphen_once
        assert "\n\nMarie说：“快走”" in hyphen_once
        assert (
            render_storyboard_video_prompt(
                hyphen_once,
                hyphen_item,
                content_mode="drama",
                voice_characters={"Anne-Marie": {"voice_style": "柔和"}, "Marie": {"voice_style": "清亮"}},
            )
            == hyphen_once
        )

        multiword_deriv_item = {"utterances": [{"kind": "dialogue", "speaker": "John Doe", "text": "快走"}]}
        multiword_once = render_storyboard_video_prompt(
            '镜头缓推，<say who="John Doe/High School">快走</say>',
            multiword_deriv_item,
            content_mode="drama",
            voice_characters={"John Doe": {"voice_style": "沉稳"}},
        )
        multiword_twice = render_storyboard_video_prompt(
            multiword_once,
            multiword_deriv_item,
            content_mode="drama",
            voice_characters={"John Doe": {"voice_style": "沉稳"}},
        )
        assert multiword_twice == multiword_once
        assert "\n\nJohn Doe说：“快走”" not in multiword_twice

        suffix_deriv_item = {"utterances": [{"kind": "dialogue", "speaker": "Doe", "text": "快走"}]}
        suffix_once = render_storyboard_video_prompt(
            '镜头缓推，<say who="Alice/Young Doe">快走</say>',
            suffix_deriv_item,
            content_mode="drama",
            voice_characters={"Alice": {"voice_style": "清脆"}, "Doe": {"voice_style": "低沉"}},
        )
        assert "Alice/Young Doe说：“快走”" in suffix_once
        assert "\n\nDoe说：“快走”" in suffix_once
        assert (
            render_storyboard_video_prompt(
                suffix_once,
                suffix_deriv_item,
                content_mode="drama",
                voice_characters={"Alice": {"voice_style": "清脆"}, "Doe": {"voice_style": "低沉"}},
            )
            == suffix_once
        )

    @pytest.mark.parametrize(
        ("prompt", "legacy_speaker", "voices", "expect_both"),
        [
            (
                '镜头缓推，<say who="O\'Connor">快走</say>',
                "Connor",
                {"O'Connor": {"voice_style": "沙哑"}, "Connor": {"voice_style": "清亮"}},
                True,
            ),
            (
                '镜头缓推，<say who="O\'Connor">快走</say>',
                "O'Connor",
                {"O'Connor": {"voice_style": "沙哑"}},
                False,
            ),
            (
                '镜头缓推，<say who="Dr. John Doe">快走</say>',
                "Doe",
                {"Dr. John Doe": {"voice_style": "稳重"}, "Doe": {"voice_style": "低沉"}},
                True,
            ),
            (
                '镜头缓推，<say who="Dr. John Doe">快走</say>',
                "Dr. John Doe",
                {"Dr. John Doe": {"voice_style": "稳重"}},
                False,
            ),
            (
                '日/内 <say who="林晓">快走</say>',
                "林晓",
                {"林晓": {"voice_style": "坚定"}},
                False,
            ),
            (
                '王/林晓同框 <say who="林晓">快走</say>',
                "王",
                {"王": {"voice_style": "低沉"}, "林晓": {"voice_style": "坚定"}},
                True,
            ),
            (
                '镜头缓推，<say who="Alice/Young Doe">快走</say>',
                "Alice/Young Doe",
                {
                    "Alice": {"voice_style": "清脆", "derivatives": {"Young Doe": {}}},
                    "Doe": {"voice_style": "低沉"},
                },
                False,
            ),
            (
                '镜头缓推，<say who="Alice/Young Doe">快走</say>',
                "Alice/Young Doe",
                {"Alice": {"voice_style": "清脆"}, "Doe": {"voice_style": "低沉"}},
                False,
            ),
            (
                '镜头缓推，<say who="Alice/Young Doe">快走</say>',
                "Alice",
                {"Alice": {"voice_style": "清脆"}, "Doe": {"voice_style": "低沉"}},
                False,
            ),
            (
                '镜头缓推，<say who="John Doe/High School">快走</say>',
                "John Doe/High School",
                {"John Doe": {"voice_style": "沉稳", "derivatives": {"High School": {}}}},
                False,
            ),
            (
                '镜头缓推，<say who="Doe, John">快走</say>',
                "Doe, John",
                {"Doe, John": {"voice_style": "低沉"}, "John": {"voice_style": "清朗"}},
                False,
            ),
            (
                '镜头缓推，<say who="Doe, John">快走</say>',
                "John",
                {"Doe, John": {"voice_style": "低沉"}, "John": {"voice_style": "清朗"}},
                True,
            ),
            (
                '镜头缓推，<say who="林晓/少年，冬装">快走</say>',
                "林晓/少年，冬装",
                {"林晓": {"voice_style": "坚定", "derivatives": {"少年，冬装": {}}}},
                False,
            ),
            (
                '镜头缓推，<say who="林晓/少年，冬装">快走</say>',
                "林晓",
                {"林晓": {"voice_style": "坚定"}},
                False,
            ),
        ],
    )
    def test_punctuated_names_and_action_slashes_stay_accurate_and_five_pass_idempotent(
        self,
        prompt: str,
        legacy_speaker: str,
        voices: dict[str, dict[str, str]],
        expect_both: bool,
    ):
        item = {"utterances": [{"kind": "dialogue", "speaker": legacy_speaker, "text": "快走"}]}
        first = render_storyboard_video_prompt(prompt, item, content_mode="drama", voice_characters=voices)
        if expect_both:
            assert f"\n\n{legacy_speaker}说：“快走”" in first
        else:
            assert first.count("说：“快走”") == 1
        current = first
        for _ in range(4):
            current = render_storyboard_video_prompt(current, item, content_mode="drama", voice_characters=voices)
            assert current == first
