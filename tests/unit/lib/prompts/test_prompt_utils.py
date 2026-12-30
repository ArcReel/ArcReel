from typing import ClassVar

import pytest

from lib.prompts.prompt_utils import (
    render_storyboard_video_prompt,
    split_avoid_lines,
)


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

    def test_inline_say_on_avoid_line_stays_in_body_for_rendering(self):
        body, avoid = split_avoid_lines('镜头缓推\nAvoid: 字幕、水印 <say who="林晓">快走</say>')

        assert body == '镜头缓推\n<say who="林晓">快走</say>'
        assert avoid == "字幕、水印"
        rendered = render_storyboard_video_prompt(
            'Avoid: 字幕 <say who="林晓">快走</say>',
            content_mode="drama",
            voice_characters={"林晓": {"voice_style": "清亮"}},
        )
        assert "林晓说：“快走”" in rendered


class TestRenderStoryboardVideoPrompt:
    CHARACTERS: ClassVar[dict[str, object]] = {"王": {"voice_style": "低沉沙哑"}}

    def _render(self, prompt: object, *, content_mode: str = "drama") -> str:
        return render_storyboard_video_prompt(prompt, content_mode=content_mode, voice_characters=self.CHARACTERS)

    @pytest.mark.parametrize("content_mode", ["drama", "ad"])
    def test_reference_audio_follows_bound_speaker_order_and_preserves_unbound_voice_style(self, content_mode):
        rendered = render_storyboard_video_prompt(
            '<say who="王">走吧。</say><say who="李">好的。</say><say who="李">再见。</say>',
            content_mode=content_mode,
            voice_characters={**self.CHARACTERS, "李": {}},
            audio_speakers=["李"],
        )
        assert rendered.count("@音频") == 1
        assert "李的台词音色参考 @音频1" in rendered
        assert "王的声音特征：低沉沙哑。" in rendered

    def test_inline_say_renders_dialogue_and_drama_voice_style_idempotently(self):
        prompt = '镜头缓推，王转身，<say who="王">你来了 &amp; 请坐。</say> 他拉木椅。'
        rendered = self._render(prompt)
        assert self._render(rendered) == rendered
        assert rendered.endswith("Avoid: BGM、文字字幕、水印、Logo")
        assert "Voice_Profiles:" not in rendered
        assert "Dialogue:" not in rendered
        assert "<say" not in rendered
        assert rendered.count("王的声音特征：低沉沙哑。") == 1
        assert "镜头缓推，王转身，王说：“你来了 & 请坐。” 他拉木椅。" in rendered
        assert "声音特征" not in render_storyboard_video_prompt(prompt, content_mode="drama", voice_characters=None)
        assert "声音特征" not in render_storyboard_video_prompt(
            prompt, content_mode="narration", voice_characters=self.CHARACTERS
        )

    def test_multiple_inline_speakers_preserve_first_appearance_order(self):
        rendered = render_storyboard_video_prompt(
            '镜头缓推<say who="王">你来了。</say>\n<say who="李">久等了。</say>',
            content_mode="drama",
            voice_characters={**self.CHARACTERS, "李": {"voice_style": "清亮克制"}},
        )
        assert rendered.startswith("王的声音特征：低沉沙哑。\n李的声音特征：清亮克制。\n\n")
        assert "镜头缓推 王说：“你来了。”\n李说：“久等了。”" in rendered

    @pytest.mark.parametrize(
        ("prompt", "voices", "expected_voice_header", "expected_line"),
        [
            (
                '镜头缓推，<say who="O\'Connor">快走</say>',
                {"O'Connor": {"voice_style": "沙哑"}, "Connor": {"voice_style": "清亮"}},
                "O'Connor的声音特征：沙哑。",
                "O'Connor说：“快走”",
            ),
            (
                '镜头缓推，<say who="Dr. John Doe">快走</say>',
                {"Dr. John Doe": {"voice_style": "稳重"}, "Doe": {"voice_style": "低沉"}},
                "Dr. John Doe的声音特征：稳重。",
                "Dr. John Doe说：“快走”",
            ),
            (
                '日/内 <say who="林晓">快走</say>',
                {"林晓": {"voice_style": "坚定"}},
                "林晓的声音特征：坚定。",
                "日/内 林晓说：“快走”",
            ),
            (
                '镜头缓推，<say who="Alice/Young Doe">快走</say>',
                {
                    "Alice": {"voice_style": "清脆", "derivatives": {"Young Doe": {}}},
                    "Doe": {"voice_style": "低沉"},
                },
                "Alice的声音特征：清脆。",
                "Alice说：“快走”",
            ),
            (
                '镜头缓推，<say who="John Doe/High School">快走</say>',
                {"John Doe": {"voice_style": "沉稳", "derivatives": {"High School": {}}}},
                "John Doe的声音特征：沉稳。",
                "John Doe说：“快走”",
            ),
            (
                '镜头缓推，<say who="Doe, John">快走</say>',
                {"Doe, John": {"voice_style": "低沉"}, "John": {"voice_style": "清朗"}},
                "Doe, John的声音特征：低沉。",
                "Doe, John说：“快走”",
            ),
            (
                '镜头缓推，<say who="林晓/少年，冬装">快走</say>',
                {"林晓": {"voice_style": "坚定", "derivatives": {"少年，冬装": {}}}},
                "林晓的声音特征：坚定。",
                "林晓说：“快走”",
            ),
        ],
    )
    def test_punctuated_names_derivatives_and_action_slashes_stay_accurate_and_idempotent(
        self,
        prompt: str,
        voices: dict[str, dict[str, object]],
        expected_voice_header: str,
        expected_line: str,
    ):
        first = render_storyboard_video_prompt(prompt, content_mode="drama", voice_characters=voices)
        assert first.startswith(f"{expected_voice_header}\n\n")
        assert expected_line in first
        assert first.count("的声音特征：") == 1
        assert first.count("说：“快走”") == 1
        current = first
        for _ in range(4):
            current = render_storyboard_video_prompt(current, content_mode="drama", voice_characters=voices)
            assert current == first

    @pytest.mark.parametrize("blank", [None, "", "   \n\t  "])
    def test_blank_or_non_string_prompt_raises_value_error(self, blank: object):
        with pytest.raises(ValueError, match="prompt must not be empty"):
            render_storyboard_video_prompt(blank, content_mode="drama", voice_characters=None)
