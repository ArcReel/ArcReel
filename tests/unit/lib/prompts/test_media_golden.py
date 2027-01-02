"""Byte-for-byte payloads captured before the renderer change at 1d8be6fcf."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from lib.prompts.prompt_builders import _asset_prompt, build_derivative_prompt, render_storyboard_image_prompt
from lib.prompts.prompt_utils import render_storyboard_video_prompt
from lib.prompts.style_templates import list_template_ids, resolve_template_prompt
from lib.script.grid.prompt_builder import build_grid_prompt
from lib.script.reference_video.prompt_render import render_unit_prompt
from lib.script.reference_video.voice_settings import VoiceRenderSettings
from lib.script.script_models import ReferenceResource


def _payloads():
    references = [
        SimpleNamespace(logical_type="character", logical_id="甲"),
        SimpleNamespace(logical_type="product", logical_id="茶"),
    ]
    characters = {"甲": {"voice_style": "温和", "reference_audio": "a.wav"}, "乙": {}}
    for index, (style, description) in enumerate(
        [("", ""), (" 写实 ", ""), ("", " 暖光 "), ("水墨", "薄雾\n\n\n冷光")]
    ):
        for kind in ("character", "character_derivative", "scene", "scene_derivative", "prop", "product"):
            for instructions in ("", "红色\n\n\n保留花纹"):
                yield (
                    f"asset/{kind}/{index}/{bool(instructions)}",
                    _asset_prompt(kind, "甲", instructions, style, description),
                )
        params = {"style": style, "style_description": description, "references": references if index % 2 else []}
        image = render_storyboard_image_prompt("@[甲] 泡 @[茶]\n\n\n日落", **params)
        yield f"image/{index}", image
        yield f"image/retry/{index}", render_storyboard_image_prompt(image, **params)
        scenes = [{"id": str(n), "image_prompt": "@[甲] 转身", "video_prompt": "向前"} for n in range(index + 1)]
        yield (
            f"grid/{index}",
            build_grid_prompt(scenes=scenes, id_field="id", rows=2, cols=2, grid_aspect_ratio="4:3", **params),
        )
        project = {"style": style, "style_description": description, "characters": characters, "products": {"茶": {}}}
        for mode in ("soft", "native", "none"):
            settings = VoiceRenderSettings(voice_consistency=mode, max_reference_audio=2, audio_ready={"甲"})
            refs = (
                [ReferenceResource(type="character", name="甲"), ReferenceResource(type="product", name="茶")]
                if index % 2
                else []
            )
            for n, body in enumerate(["日落", "", '@[甲] 招手，@[乙] 喝 @[茶]。\n<say who="甲">你好</say>']):
                yield f"unit/{mode}/{index}/{n}", render_unit_prompt(body, project, refs, settings).prompt
    yield (
        "image/repeated-header",
        render_storyboard_image_prompt(
            "雨夜",
            references=references[:1],
            style_description="雪\nReference_Images: 图1为角色参考图。\nAvoid: 水印、多余文字、Logo",
        ),
    )
    yield (
        "unit/products",
        render_unit_prompt(
            "@[甲] 请 @[乙] 喝 @[茶] 和 @[咖啡]",
            {"characters": characters, "products": {"茶": {}, "咖啡": {}}},
            [ReferenceResource(type="product", name=name) for name in ("茶", "咖啡", "茶")],
            VoiceRenderSettings(voice_consistency="none"),
        ).prompt,
    )
    for prompt in ("转身", "Avoid: BGM、文字字幕、水印、Logo", "转身\n\nAvoid: BGM、文字字幕、水印、Logo"):
        yield (
            f"video/silent/{prompt}",
            render_storyboard_video_prompt(prompt, content_mode="drama", voice_characters=None),
        )
    for content_mode in ("drama", "narration"):
        for kind, body in (
            ("dialogue", '转身\n\n<say who="甲">你好</say>\nAvoid: old'),
            ("voiceover", "转身\nAvoid: old"),
        ):
            yield (
                f"video/{content_mode}/{kind}",
                render_storyboard_video_prompt(body, content_mode=content_mode, voice_characters=characters),
            )


def test_media_payloads():
    expected = json.loads(Path(__file__).with_name("media_golden.json").read_text(encoding="utf-8"))
    assert list_template_ids() == list(expected["styles"])
    assert {key: resolve_template_prompt(key) for key in list_template_ids()} == expected["styles"]
    assert dict(_payloads()) == expected["media"]


@pytest.mark.parametrize("description", ["180° 反打，从沙发背后看向门口", "改为雨夜"])
def test_scene_derivative_follows_described_view_and_lighting(description: str):
    prompt = build_derivative_prompt("scene", description)
    assert prompt.startswith(description)
    assert "空间布局" not in prompt
    assert "方位关系" not in prompt
    assert "只按" not in prompt
    assert "同一物理场景" in prompt
    assert "机位视角、取景构图、透视关系、光照和时段均以上述描述为准，未提及的部分沿用参考图" in prompt
    assert "单张环境镜头，画面中没有人物出镜" in prompt
    assert "Avoid: 出镜人物、水印、多余文字、Logo" in prompt
