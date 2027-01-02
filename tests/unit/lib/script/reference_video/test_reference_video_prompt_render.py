"""三段论渲染管线：A/B/C 三档注入差异、编号顺序契约与降级 warning。"""

import unicodedata
from dataclasses import replace
from unittest.mock import Mock

import pytest

from lib.prompts.prompt_utils import render_storyboard_video_prompt
from lib.script.reference_video.prompt_render import (
    render_unit_prompt,
    resolve_reference_audio_paths,
)
from lib.script.reference_video.script_preview import (
    WARN_REFERENCE_AUDIO_OVERFLOW,
    WARN_SILENT_EPISODE,
    WARN_SILENT_MODEL,
    WARN_SPEAKER_AUDIO_UNAVAILABLE,
    WARN_SPEAKER_WITHOUT_AUDIO,
    WARN_UNREGISTERED_SPEAKER,
    build_script_preview,
)
from lib.script.reference_video.voice_settings import VoiceRenderSettings
from lib.script.script_models import ReferenceResource
from tests.factories import make_video_request_facts


def _project(**overrides):
    project = {
        "style": "写实电影感",
        "characters": {
            "张三": {"voice_style": "低沉沙哑的男声", "reference_audio": "characters/refs_audio/张三.wav"},
            "李四": {"voice_style": "清亮少女音", "reference_audio": "characters/refs_audio/李四.mp3"},
            "旁白人": {"voice_style": "温和中年男声"},
        },
        "scenes": {"酒馆": {}},
        "props": {"长剑": {}},
    }
    project.update(overrides)
    return project


_NAME_NFC = unicodedata.normalize("NFC", "Hiếu")
_NAME_NFD = unicodedata.normalize("NFD", "Hiếu")


def _refs(*pairs):
    return [ReferenceResource(type=t, name=n) for t, n in pairs]


_SOFT = VoiceRenderSettings()


_TEXT = "\n".join(
    [
        "镜头1：夜色下的 @[酒馆]，@[张三] 推门而入，手按 @[长剑]。",
        '<say who="张三">今晚的酒，我请。</say>',
        "镜头2：吧台后有人抬头。",
        '<say who="李四">你终于来了。</say>',
    ]
)


def test_native_tier_binds_audio_in_speaker_first_appearance_order():
    rendered = render_unit_prompt(
        _TEXT,
        _project(),
        _refs(("scene", "酒馆"), ("character", "张三"), ("prop", "长剑")),
        VoiceRenderSettings(voice_consistency="native", max_reference_audio=3, model_id="doubao-seedance-2-0"),
    )
    assert rendered.audio_speakers == ["张三", "李四"]
    assert (
        "<张三>的台词音色参考 @音频1，只取音色、语速与情绪，台词以正文为准，声音特征：低沉沙哑的男声。"
        in rendered.prompt
    )
    assert (
        "<李四>的台词音色参考 @音频2，只取音色、语速与情绪，台词以正文为准，声音特征：清亮少女音。" in rendered.prompt
    )


@pytest.mark.parametrize(
    "silencing",
    [
        pytest.param({"requested_generate_audio": False}, id="silent_episode"),
        pytest.param({"voice_consistency": "none"}, id="silent_model"),
    ],
)
def test_silent_paths_keep_the_whole_body_identical_to_the_audible_path(silencing: dict):
    """第二段与有声路径逐字同形——只有第一段的音色参考行消失。

    整段正文比对而非只比第一句：音频编号从第二个说话人起才可能出现分叉，只比开头会漏掉
    后续绑定位上的差异。两条无声路径各比一次。
    """
    settings = VoiceRenderSettings(
        voice_consistency="native",
        max_reference_audio=3,
        model_id="doubao-seedance-2-0",
        audio_ready={"张三", "李四"},
    )
    refs = _refs(("scene", "酒馆"), ("character", "张三"), ("prop", "长剑"))
    audible = render_unit_prompt(_TEXT, _project(), refs, settings)
    silent = render_unit_prompt(_TEXT, _project(), refs, replace(settings, **silencing))

    def _body(prompt: str) -> str:
        return prompt.split("\n\n")[1]

    assert audible.audio_speakers == ["张三", "李四"]
    assert "你终于来了。" in _body(audible.prompt)
    assert _body(silent.prompt) == _body(audible.prompt)


@pytest.mark.parametrize(
    ("silencing", "expected"),
    [
        pytest.param(
            {"requested_generate_audio": False},
            {"key": WARN_SILENT_EPISODE, "params": {}},
            id="silent_episode",
        ),
        pytest.param(
            {"voice_consistency": "none"},
            {"key": WARN_SILENT_MODEL, "params": {"provider": "ark", "model": "doubao-seedance-2-0"}},
            id="silent_model",
        ),
    ],
)
def test_silent_preview_and_execution_reach_the_same_conclusion(silencing: dict, expected: dict):
    voice = {"voice_consistency": "native", "max_reference_audio_count": 3, "provider_id": "ark", **silencing}
    caps = {**voice, "model": "doubao-seedance-2-0"}
    facts = make_video_request_facts(
        route="reference_video", generation_type="r2v", model_id="doubao-seedance-2-0", **voice
    )
    refs = _refs(("scene", "酒馆"), ("character", "张三"), ("prop", "长剑"))
    preview = build_script_preview(_TEXT, _project(), VoiceRenderSettings.from_caps(caps))
    rendered = render_unit_prompt(
        _TEXT, _project(), refs, VoiceRenderSettings.from_request_facts(facts, audio_ready={"张三", "李四"})
    )

    assert preview.warnings == [expected]
    assert rendered.warnings == [expected]
    assert rendered.audio_speakers == []
    assert "@音频" not in rendered.prompt
    assert [u.text for u in preview.utterances] == ["今晚的酒，我请。", "你终于来了。"]


def test_first_segment_binds_images_in_reference_order():
    rendered = render_unit_prompt(
        _TEXT,
        _project(),
        _refs(("scene", "酒馆"), ("character", "张三"), ("prop", "长剑")),
        VoiceRenderSettings(voice_consistency="soft"),
    )
    assert rendered.prompt.startswith("<酒馆>@图片1、<张三>@图片2、<长剑>@图片3。")


def test_reference_audio_overflow_truncates_and_warns():
    rendered = render_unit_prompt(
        _TEXT,
        _project(),
        _refs(("character", "张三")),
        VoiceRenderSettings(voice_consistency="native", max_reference_audio=1),
    )
    assert rendered.audio_speakers == ["张三"]
    assert "<李四>的声音特征：清亮少女音。" in rendered.prompt
    assert "<李四>的台词音色参考" not in rendered.prompt
    assert {"key": WARN_REFERENCE_AUDIO_OVERFLOW, "params": {"limit": 1, "name": "李四"}} in rendered.warnings


def test_inline_speech_keeps_the_description_around_it_in_place():
    rendered = render_unit_prompt(
        '镜头1：@[张三] 推门，<say who="张三">我来了。</say>，他按住 @[长剑]。',
        _project(),
        _refs(("character", "张三"), ("prop", "长剑")),
        _SOFT,
    )
    assert "<张三> 推门，<张三>说：“我来了。”，他按住 <长剑>。" in rendered.prompt


def test_inline_say_offscreen_binds_voice_without_reference_image():
    rendered = render_unit_prompt(
        '镜头1：@[酒馆] 空镜，门外传来声音，<say who="李四">开门！</say>',
        _project(),
        _refs(("scene", "酒馆")),
        VoiceRenderSettings(voice_consistency="native", max_reference_audio=3, audio_ready={"李四"}),
    )
    assert rendered.audio_speakers == ["李四"]
    assert rendered.audio_speaker_reference_index == [None]
    assert "<酒馆>@图片1。" in rendered.prompt
    assert "<李四>@图片" not in rendered.prompt
    assert "<李四>的台词音色参考 @音频1" in rendered.prompt
    assert "<李四>说：“开门！”" in rendered.prompt


def test_unregistered_speaker_line_renders_plain_speaker_name_with_warning():
    rendered = render_unit_prompt('镜头1：黑场。\n<say who="路人">你好。</say>', _project(), [], _SOFT)
    assert "路人说：“你好。”" in rendered.prompt
    assert "<路人>" not in rendered.prompt
    assert {"key": WARN_UNREGISTERED_SPEAKER, "params": {"name": "路人"}} in rendered.warnings


def _video_avoid_line() -> str:
    """分镜视频提示词的 Avoid 行即视频负向提示词。"""
    return render_storyboard_video_prompt("正文", content_mode="drama", voice_characters=None).splitlines()[-1]


def _avoid_line(prompt: str) -> str:
    lines = [line for line in prompt.splitlines() if line.startswith("Avoid:")]
    assert len(lines) == 1
    return lines[0]


def test_third_segment_anchors_style_and_video_negative_prompt():
    rendered = render_unit_prompt("镜头1：空镜。", _project(style_description="冷色调，胶片颗粒"), [], _SOFT)
    assert rendered.prompt.split("\n\n")[-1] == "\n".join(
        ["Style: 写实电影感", "Visual style: 冷色调，胶片颗粒", _video_avoid_line()]
    )


def test_audio_speaker_reference_index_tracks_image_slot_by_name_not_position():
    """参考音频顺序（台词 speaker 首现）与参考图顺序（mention 首现）独立派生：references 里
    场景先于张三出现，但张三先开口——``audio_speaker_reference_index`` 须按名字取图 1（0-based）
    的下标，不能按位置假设第 1 段音频配第 1 张图。"""
    rendered = render_unit_prompt(
        _TEXT,
        _project(),
        _refs(("scene", "酒馆"), ("character", "张三")),
        VoiceRenderSettings(voice_consistency="native", max_reference_audio=3),
    )
    assert rendered.audio_speakers == ["张三", "李四"]
    assert rendered.audio_speaker_reference_index == [1, None]


@pytest.mark.parametrize("registered", [_NAME_NFC, _NAME_NFD], ids=["登记NFC", "登记NFD"])
@pytest.mark.parametrize("written", [_NAME_NFC, _NAME_NFD], ids=["出场NFC", "出场NFD"])
def test_combining_char_name_renders_identically_in_every_encoding_pairing(registered: str, written: str):
    """组合字符角色名的四种 NFC/NFD 配对渲染出完全相同的 prompt 与音频绑定。

    这是链路末端：说话人、mention 主体记号、参考图编号、音色声明四处判定任一漏归一，都不会
    报错，而是让 ``@[名称]`` 这个引用语法记号原样漏进供应商请求、台词不重组成官方句式、或音频
    不绑——用户拿到的是一条脸和声音都不对的成片。
    """
    project = {
        "style": "写实电影感",
        "characters": {registered: {"voice_style": "清亮少女音", "reference_audio": "characters/refs_audio/x.wav"}},
        "scenes": {},
        "props": {},
    }
    text = f'镜头1：夜色下，@[{written}] 推门而入。\n<say who="{written}">Tôi đến rồi.</say>'

    rendered = render_unit_prompt(
        text,
        project,
        _refs(("character", written)),
        VoiceRenderSettings(voice_consistency="native", max_reference_audio=3, audio_ready={registered}),
    )

    assert rendered.audio_speakers == [_NAME_NFC]
    assert rendered.audio_speaker_reference_index == [0]
    assert rendered.warnings == []
    assert f"<{_NAME_NFC}>@图片1" in rendered.prompt
    assert (
        f"<{_NAME_NFC}>的台词音色参考 @音频1，只取音色、语速与情绪，台词以正文为准，声音特征：清亮少女音。"
        in rendered.prompt
    )
    assert f"<{_NAME_NFC}> 推门而入" in rendered.prompt
    assert f"<{_NAME_NFC}>说：“Tôi đến rồi.”" in rendered.prompt
    assert "@[" not in rendered.prompt


def test_resolve_reference_audio_paths_only_returns_existing_files_under_refs_audio(tmp_path):
    refs_audio = tmp_path / "characters" / "refs_audio"
    refs_audio.mkdir(parents=True)
    (refs_audio / "张三.wav").write_bytes(b"RIFF")
    (tmp_path / "project.json").write_text("{}", encoding="utf-8")
    project = {
        "characters": {
            "张三": {"reference_audio": "characters/refs_audio/张三.wav"},
            "李四": {"reference_audio": "characters/refs_audio/李四.mp3"},
            "越界": {"reference_audio": "project.json"},
            "未设": {},
        }
    }
    resolved = resolve_reference_audio_paths(project, tmp_path)
    assert set(resolved) == {"张三"}
    assert resolved["张三"] == refs_audio / "张三.wav"


def test_out_of_bounds_audio_path_also_degrades_as_unavailable(tmp_path):
    """字段指到 ``refs_audio`` 之外时文件本身可能好端端存在，只是路径不合法——同样被
    ``resolve_reference_audio_paths`` 排除。这条 warning 因此只说「不可用」，不能断言是
    文件缺失，否则又把用户导向错误的排查方向。"""
    refs_audio = tmp_path / "characters" / "refs_audio"
    refs_audio.mkdir(parents=True)
    (tmp_path / "project.json").write_text("{}", encoding="utf-8")
    project = _project(characters={"张三": {"reference_audio": "project.json"}})

    audio_ready = resolve_reference_audio_paths(project, tmp_path)
    assert audio_ready == {}

    rendered = render_unit_prompt(
        '镜头1：开场。\n<say who="张三">我来了</say>',
        project,
        _refs(("character", "张三")),
        VoiceRenderSettings(
            voice_consistency="native",
            max_reference_audio=3,
            model_id="doubao-seedance-2-0",
            audio_ready=set(audio_ready),
        ),
    )
    assert rendered.audio_speakers == []
    assert {"key": WARN_SPEAKER_AUDIO_UNAVAILABLE, "params": {"name": "张三"}} in rendered.warnings
    assert {"key": WARN_SPEAKER_WITHOUT_AUDIO, "params": {"name": "张三"}} not in rendered.warnings


def _project_with_derivatives(**overrides):
    project = _project(**overrides)
    project["characters"]["张三"] = {
        **project["characters"]["张三"],
        "derivatives": {"劲装": {"description": "换上黑色劲装"}, "兽化": {"description": "半兽化"}},
    }
    return project


def test_derivative_subject_marks_declare_one_character_in_several_forms():
    """本体与衍生同现：各自绑定自己的参考图，并声明它们是同一个人的不同外观。"""
    rendered = render_unit_prompt(
        "@[张三] 与 @[张三/劲装] 对峙。",
        _project_with_derivatives(),
        _refs(("character", "张三"), ("character", "张三/劲装")),
        _SOFT,
    )

    assert rendered.prompt.startswith("<张三>@图片1、<张三/劲装>@图片2。")
    assert "<张三>与<张三/劲装>是同一角色的不同形态，各自按对应参考图呈现。" in rendered.prompt


def test_scene_views_share_one_environment_and_do_not_count_as_characters():
    project = _project()
    project["scenes"] = {"客厅": {"derivatives": {"反打视角": {}}}}
    rendered = render_unit_prompt(
        "@[客厅] 切至 @[客厅/反打视角]。", project, _refs(("scene", "客厅"), ("scene", "客厅/反打视角")), _SOFT
    )
    assert "<客厅>与<客厅/反打视角>是同一场景的不同变体，各自按对应参考图呈现。" in rendered.prompt
    assert rendered.audio_speakers == []
    assert _avoid_line(rendered.prompt) == _video_avoid_line()


def test_two_characters_still_trigger_the_twin_exclusion_when_one_is_a_derivative():
    rendered = render_unit_prompt(
        "@[张三/劲装] 与 @[李四] 对峙。",
        _project_with_derivatives(),
        _refs(("character", "张三/劲装"), ("character", "李四")),
        _SOFT,
    )

    assert _avoid_line(rendered.prompt) == f"{_video_avoid_line()}、外形着装完全一致的分身或双胞胎"


def test_single_onscreen_derivative_aligns_speaker_subject_and_reference_audio_index():
    settings = VoiceRenderSettings(
        voice_consistency="native",
        max_reference_audio=3,
        requires_reference_image=True,
        audio_ready={"张三"},
    )
    rendered = render_unit_prompt(
        '@[酒馆] @[张三/劲装] 推门。<say who="张三">今晚的酒，我请。</say>',
        _project_with_derivatives(),
        _refs(("scene", "酒馆"), ("character", "张三/劲装")),
        settings,
    )

    assert rendered.audio_speakers == ["张三"]
    assert rendered.audio_speaker_reference_index == [1]
    assert rendered.warnings == []
    assert "<酒馆>@图片1、<张三/劲装>@图片2。" in rendered.prompt
    assert (
        "<张三/劲装>的台词音色参考 @音频1，只取音色、语速与情绪，台词以正文为准，声音特征：低沉沙哑的男声。"
        in rendered.prompt
    )
    assert "<张三/劲装>说：“今晚的酒，我请。”" in rendered.prompt

    co_present = render_unit_prompt(
        '@[酒馆] @[张三/劲装] 与 @[张三] 对峙。<say who="张三">今晚的酒，我请。</say>',
        _project_with_derivatives(),
        _refs(("scene", "酒馆"), ("character", "张三/劲装"), ("character", "张三")),
        settings,
    )
    assert co_present.audio_speakers == ["张三"]
    assert co_present.audio_speaker_reference_index == [2]
    assert "<张三>的台词音色参考 @音频1" in co_present.prompt
    assert "<张三>说：“今晚的酒，我请。”" in co_present.prompt


def test_prebuilt_catalog_matches_default_and_skips_rebuilds(monkeypatch):
    from lib.references.reference_catalog import build_reference_catalog
    from lib.script.reference_video import prompt_render, text_parser
    from lib.script.reference_video.prompt_render import render_video_unit_prompt

    project = _project_with_derivatives()
    unit = {
        "unit_id": "E1U001",
        "text": '@[酒馆] 里，@[张三] 与 @[张三/劲装] 对峙。\n<say who="张三">今晚的酒，我请。</say>',
    }
    settings = VoiceRenderSettings(voice_consistency="native", max_reference_audio=3, model_id="doubao-seedance-2-0")
    refs = _refs(("scene", "酒馆"), ("character", "张三"), ("character", "张三/劲装"))
    catalog = build_reference_catalog(project)

    build = Mock(wraps=build_reference_catalog)
    monkeypatch.setattr(prompt_render, "build_reference_catalog", build)
    monkeypatch.setattr(text_parser, "build_reference_catalog", build)

    default_unit = render_unit_prompt(unit["text"], project, refs, settings)
    build.assert_called_once()
    build.reset_mock()
    default_video = render_video_unit_prompt(unit, project, settings)
    build.assert_called_once()

    build.reset_mock()
    reused_unit = render_unit_prompt(unit["text"], project, refs, settings, catalog=catalog)
    reused_video = render_video_unit_prompt(unit, project, settings, catalog=catalog)
    reused_video_explicit = render_video_unit_prompt(unit, project, settings, request_references=refs, catalog=catalog)
    build.assert_not_called()
    assert reused_unit == default_unit
    assert reused_video == default_video
    assert reused_video_explicit == default_unit


def test_same_text_different_views_resolve_and_number_hydrated_images(tmp_path):
    from lib.script.reference_video.prompt_render import render_video_unit_prompt
    from lib.script.reference_video.reference_assets import (
        FilesystemReferenceAssets,
        ReferenceExpansionCache,
        hydrate_reference_assets,
        resolve_reference_assets,
        unit_reference_declarations,
    )

    project = _project()
    project["characters"]["张三"].update(character_sheet="front.png", views={"back": "back.png"})
    unit = {"text": '@[张三]回头。<say who="张三">等等。</say>'}
    expansion = ReferenceExpansionCache(project, tmp_path)
    declared = unit_reference_declarations(project, unit)

    def hydrated():
        resolved = resolve_reference_assets(project, tmp_path, unit, expansion=expansion)
        result = hydrate_reference_assets(declared, resolved, FilesystemReferenceAssets(tmp_path))
        assert not result.unreadable_files
        return result

    front = tmp_path / "front.png"
    front.write_bytes(b"sheet")
    original = hydrated()
    unit["reference_views"] = {"张三": ["front", "back"]}
    assert hydrated() == original
    (tmp_path / "back.png").write_bytes(b"back")
    images = hydrated().available
    assert [asset.kind for asset in images] == ["sheet", "view:back"]
    settings = VoiceRenderSettings(voice_consistency="native", max_reference_audio=2, requires_reference_image=True)
    rendered = render_video_unit_prompt(unit, project, settings, request_references=images)
    assert "<张三（正面）>@图片1、<张三（背面）>@图片2" in rendered.prompt
    assert "同一造型的不同角度" in rendered.prompt
    assert "不同形态" not in rendered.prompt
    assert rendered.audio_speaker_reference_index == [0]
    unit["reference_views"] = {"张三": ["back"]}
    assert (
        "<张三>@图片1"
        in render_video_unit_prompt(unit, project, settings, request_references=hydrated().available).prompt
    )
    front.unlink()
    assert hydrated().missing == declared
