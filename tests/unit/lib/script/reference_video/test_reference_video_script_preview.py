"""视频单元正文的发声记号派生与降级可见性 warning。"""

import unicodedata

import pytest

from lib.i18n import MESSAGES, _
from lib.script.reference_video.script_preview import (
    WARN_BRACES_NOT_SPEECH,
    WARN_MALFORMED_SPEECH,
    WARN_REFERENCE_AUDIO_OVERFLOW,
    WARN_SILENT_EPISODE,
    WARN_SILENT_MODEL,
    WARN_SPEAKER_AUDIO_NEEDS_IMAGE,
    WARN_SPEAKER_AUDIO_UNAVAILABLE,
    WARN_SPEAKER_WITHOUT_AUDIO,
    WARN_UNCLOSED_BRACE,
    WARN_UNREGISTERED_MENTION,
    WARN_UNREGISTERED_SPEAKER,
    build_script_preview,
    derive_utterances,
    derive_voice_bindings,
)
from lib.script.reference_video.voice_settings import VoiceRenderSettings

PROJECT = {
    "characters": {
        "张三": {"description": "x", "reference_audio": "assets/audio/zhangsan.wav"},
        "李四": {"description": "x"},
        "旁白者": {"description": "x", "reference_audio": "assets/audio/pangbai.wav"},
    },
    "scenes": {"酒馆": {"description": "x"}},
    "props": {},
}

PROJECT_WITHOUT_SCENES = {**PROJECT, "scenes": {}}

_NAME_NFC = unicodedata.normalize("NFC", "Hiếu")
_NAME_NFD = unicodedata.normalize("NFD", "Hiếu")

_SOFT = VoiceRenderSettings()


def keys(preview) -> list[str]:
    return [w["key"] for w in preview.warnings]


def test_normative_lines_derive_dialogue_and_voiceover():
    text = "@[张三] 推门进来。\n@[张三]：{我来了}\n{那年冬天格外冷}\n@[李四] 抬眼。\n@[李四]：{你迟到了}"
    preview = build_script_preview(text, PROJECT, _SOFT)
    assert [(u.kind, u.speaker, u.text) for u in preview.utterances] == [
        ("dialogue", "张三", "我来了"),
        ("voiceover", None, "那年冬天格外冷"),
        ("dialogue", "李四", "你迟到了"),
    ]


def test_marks_recognized_on_a_line_do_not_suppress_residual_brace_warning():
    preview = build_script_preview("中景。@[张三]{我来了} 然后 {坏", PROJECT_WITHOUT_SCENES, _SOFT)
    assert [u.text for u in preview.utterances] == ["我来了"]
    assert keys(preview) == [WARN_UNCLOSED_BRACE]


def test_padded_speaker_uses_registered_character_without_warning():
    preview = build_script_preview(
        "开场。\n@[ 张三 ]：{我来了}",
        PROJECT_WITHOUT_SCENES,
        VoiceRenderSettings(voice_consistency="native", max_reference_audio=3, audio_ready={" 张三 "}),
    )

    assert [u.speaker for u in preview.utterances] == ["张三"]
    assert preview.warnings == []


def test_scene_warning_ignores_reference_image_clipping():
    """场景引用被能力上限裁掉不改变判定：这条问的是作者写没写引用，不是发出去几张图。"""
    preview = build_script_preview(
        "@[张三] 推门进 @[酒馆]。",
        PROJECT,
        _SOFT,
    )
    assert keys(preview) == []


PROJECT_WITH_DERIVATIVE = {
    **PROJECT_WITHOUT_SCENES,
    "characters": {**PROJECT["characters"], "张三": {"derivatives": {"劲装": {}}}},
}


class TestDerivativeWarnings:
    """``@[角色/衍生]`` 在编辑器只警告、不阻断（ADR 0009）。"""

    def test_same_unregistered_derivative_written_in_both_slots_warns_once(self):
        """记号之外与说话人位是两处独立去重的来源，同一个名字只该报一条。"""
        preview = build_script_preview("@[张三/夜行衣] 推门。@[张三/夜行衣]{我来了}", PROJECT_WITH_DERIVATIVE, _SOFT)

        assert keys(preview) == [WARN_UNREGISTERED_MENTION]
        assert preview.warnings[0]["params"] == {"name": "张三/夜行衣"}

    def test_derivative_speaker_binds_the_base_voice(self):
        preview = build_script_preview(
            "开场。\n@[张三/劲装]{我来了}",
            PROJECT_WITH_DERIVATIVE,
            VoiceRenderSettings(voice_consistency="native", max_reference_audio=3),
        )

        assert [u.speaker for u in preview.utterances] == ["张三"]
        assert keys(preview) == [WARN_SPEAKER_WITHOUT_AUDIO]


def test_warn_speaker_without_reference_audio_only_on_native():
    text = "开场。\n@[李四]：{你迟到了}"
    native = build_script_preview(
        text, PROJECT_WITHOUT_SCENES, VoiceRenderSettings(voice_consistency="native", max_reference_audio=3)
    )
    assert keys(native) == [WARN_SPEAKER_WITHOUT_AUDIO]
    soft = build_script_preview(text, PROJECT_WITHOUT_SCENES, VoiceRenderSettings(voice_consistency="soft"))
    assert keys(soft) == []


def test_warn_speaker_audio_unavailable_distinguished_from_unset():
    """``audio_ready`` 非 None 时，字段有值但音频不可用（不在 audio_ready 内）与字段未设置
    要发不同的 warning：前者字段已填好、该去查它指向的音频，后者该去角色设置里补音频。"""
    text = "开场。\n@[张三]：{我来了}\n@[李四]：{你迟到了}"
    preview = build_script_preview(
        text, PROJECT, VoiceRenderSettings(voice_consistency="native", max_reference_audio=3)
    )
    bindings = derive_voice_bindings(
        preview.utterances,
        PROJECT["characters"],
        VoiceRenderSettings(
            voice_consistency="native",
            max_reference_audio=3,
            audio_ready=set(),
        ),
    )
    assert {"key": WARN_SPEAKER_AUDIO_UNAVAILABLE, "params": {"name": "张三"}} in bindings.warnings
    assert {"key": WARN_SPEAKER_WITHOUT_AUDIO, "params": {"name": "张三"}} not in bindings.warnings
    assert {"key": WARN_SPEAKER_WITHOUT_AUDIO, "params": {"name": "李四"}} in bindings.warnings
    assert {"key": WARN_SPEAKER_AUDIO_UNAVAILABLE, "params": {"name": "李四"}} not in bindings.warnings


@pytest.mark.parametrize("registered", [_NAME_NFC, _NAME_NFD], ids=["登记NFC", "登记NFD"])
@pytest.mark.parametrize("written", [_NAME_NFC, _NAME_NFD], ids=["出场NFC", "出场NFD"])
def test_combining_char_speaker_binds_audio_in_every_encoding_pairing(registered: str, written: str):
    """组合字符角色名的四种 NFC/NFD 配对绑定结果一致：不得因编码形式差异静默降级。

    「未登记」与「无可用音频」两条 warning 都不发——它们不阻断生成，漏发的后果是用户拿到
    一条没绑上音色的成片，而不是一个能排查的报错。
    """
    project = {
        "characters": {registered: {"reference_audio": "assets/audio/x.wav"}},
        "scenes": {},
        "props": {},
    }
    text = f"开场。\n@[{written}]：{{Tôi đến rồi.}}"

    preview = build_script_preview(
        text, project, VoiceRenderSettings(voice_consistency="native", max_reference_audio=3)
    )
    assert keys(preview) == []

    bindings = derive_voice_bindings(
        preview.utterances,
        project["characters"],
        VoiceRenderSettings(
            voice_consistency="native",
            max_reference_audio=3,
            audio_ready={registered},
            requires_reference_image=True,
        ),
        speakers_with_reference_image={registered},
    )
    assert bindings.speakers == [_NAME_NFC]
    assert bindings.audio_speakers == [_NAME_NFC]
    assert bindings.warnings == []


def test_derive_voice_bindings_degrades_on_malformed_character_entry():
    """执行层传入 ``audio_ready`` 时，角色条目非 dict（外部写坏 project.json）不得崩溃——
    只是 audio_field_set 判定不到值，按「未设置」降级，而不是让 ``.get`` 抛 AttributeError。"""
    text = "开场。\n@[张三]：{我来了}"
    preview = build_script_preview(
        text, {"characters": {"张三": "bad"}}, VoiceRenderSettings(voice_consistency="native")
    )
    bindings = derive_voice_bindings(
        preview.utterances,
        {"张三": "bad"},
        VoiceRenderSettings(voice_consistency="native", max_reference_audio=3, audio_ready=set()),
    )
    assert {"key": WARN_SPEAKER_WITHOUT_AUDIO, "params": {"name": "张三"}} in bindings.warnings


def test_warn_speaker_audio_needs_image_when_backend_requires_per_image_attachment():
    """纯画外 speaker（台词记号的 speaker 位不产生参考图）遇到要求逐图挂载音频的 backend
    （如 wan2.7-r2v）时须与执行层同一份判定：预览不能显示已绑定，执行时才降级。"""
    text = "@[张三]：{我来了}"
    preview = build_script_preview(
        text,
        PROJECT_WITHOUT_SCENES,
        VoiceRenderSettings(voice_consistency="native", max_reference_audio=3, requires_reference_image=True),
    )
    assert keys(preview) == [WARN_SPEAKER_AUDIO_NEEDS_IMAGE]
    assert preview.warnings[0]["params"] == {"name": "张三"}


def test_warn_reference_audio_overflow():
    text = "开场。\n@[张三]：{我来了}\n@[旁白者]：{我也在}"
    preview = build_script_preview(
        text, PROJECT_WITHOUT_SCENES, VoiceRenderSettings(voice_consistency="native", max_reference_audio=1)
    )
    assert keys(preview) == [WARN_REFERENCE_AUDIO_OVERFLOW]
    assert preview.warnings[0]["params"] == {"limit": 1, "name": "旁白者"}


def test_silent_episode_drops_audio_bindings_on_native_model():
    """无声开关关掉后，A 类模型也不再绑定参考音频——请求里不会带音频段。"""
    text = "开场。\n@[张三]：{我来了}"
    bindings = derive_voice_bindings(
        derive_utterances(text)[0],
        PROJECT["characters"],
        VoiceRenderSettings(voice_consistency="native", requested_generate_audio=False, max_reference_audio=3),
    )
    assert bindings.audio_speakers == []
    assert bindings.speakers == ["张三"]
    assert [w["key"] for w in bindings.warnings] == [WARN_SILENT_EPISODE]


def test_silent_episode_notice_takes_precedence_over_silent_model():
    preview = build_script_preview(
        "开场。\n@[张三]：{我来了}",
        PROJECT_WITHOUT_SCENES,
        VoiceRenderSettings(voice_consistency="none", requested_generate_audio=False, model_id="minimax-01"),
    )
    assert keys(preview) == [WARN_SILENT_EPISODE]


def test_silent_episode_keeps_utterances_for_lip_sync():
    """台词照常派生：无声视频里台词仍下发，供应商可用作口型参考。"""
    preview = build_script_preview(
        "开场。\n@[张三]：{我来了}",
        PROJECT,
        VoiceRenderSettings(voice_consistency="native", requested_generate_audio=False),
    )
    assert [u.text for u in preview.utterances] == ["我来了"]


WARNING_KEYS = [
    WARN_UNREGISTERED_MENTION,
    WARN_UNCLOSED_BRACE,
    WARN_BRACES_NOT_SPEECH,
    WARN_MALFORMED_SPEECH,
    WARN_UNREGISTERED_SPEAKER,
    WARN_SPEAKER_WITHOUT_AUDIO,
    WARN_REFERENCE_AUDIO_OVERFLOW,
    WARN_SILENT_MODEL,
    WARN_SILENT_EPISODE,
    WARN_SPEAKER_AUDIO_NEEDS_IMAGE,
]

WARNING_PARAMS = {
    WARN_UNREGISTERED_MENTION: {"name": "王五"},
    WARN_UNCLOSED_BRACE: {"line": 1, "excerpt": "他说 {我来了。"},
    WARN_BRACES_NOT_SPEECH: {"line": 2},
    WARN_MALFORMED_SPEECH: {"line": 1, "excerpt": '<say who="张三">未闭合'},
    WARN_UNREGISTERED_SPEAKER: {"name": "王五"},
    WARN_SPEAKER_WITHOUT_AUDIO: {"name": "李四"},
    WARN_REFERENCE_AUDIO_OVERFLOW: {"limit": 3, "name": "李四"},
    WARN_SILENT_MODEL: {"provider": "", "model": "minimax-01"},
    WARN_SILENT_EPISODE: {},
    WARN_SPEAKER_AUDIO_NEEDS_IMAGE: {"name": "李四"},
}


@pytest.mark.parametrize("locale", ["zh", "en", "vi"])
@pytest.mark.parametrize("key", WARNING_KEYS)
def test_warning_messages_render_in_all_locales(locale: str, key: str):
    assert key in MESSAGES[locale]
    text = _(key, locale=locale, **WARNING_PARAMS[key])
    assert text != key
    for param in WARNING_PARAMS[key]:
        assert f"{{{param}}}" not in text


def test_prebuilt_catalog_matches_default_and_skips_rebuilds(monkeypatch):
    from lib.references.reference_catalog import build_reference_catalog
    from lib.script.reference_video import script_preview, text_parser
    from lib.script.reference_video.script_preview import unit_lacks_scene_reference

    project = {
        **PROJECT,
        "characters": {
            **PROJECT["characters"],
            "张三": {"reference_audio": "assets/audio/zhangsan.wav", "derivatives": {"劲装": {}}},
        },
    }
    text_with_scene = "@[酒馆] 里，@[张三/劲装] 与 @[未知] 碰面。\n@[张三/夜行衣]{我来了}\n@[李四]{你迟到了}"
    text_without_scene = "@[张三] 推门。\n@[张三]{我来了}"
    settings = VoiceRenderSettings(voice_consistency="native", max_reference_audio=3)
    catalog = build_reference_catalog(project)

    calls = 0

    def _counting_build(proj):
        nonlocal calls
        calls += 1
        return build_reference_catalog(proj)

    monkeypatch.setattr(script_preview, "build_reference_catalog", _counting_build)
    monkeypatch.setattr(text_parser, "build_reference_catalog", _counting_build)

    default_with_scene = build_script_preview(text_with_scene, project, settings)
    assert calls == 1
    calls = 0
    default_without_scene = build_script_preview(text_without_scene, project, settings)
    assert calls == 1

    calls = 0
    assert build_script_preview(text_with_scene, project, settings, catalog=catalog) == default_with_scene
    assert build_script_preview(text_without_scene, project, settings, catalog=catalog) == default_without_scene
    assert unit_lacks_scene_reference(text_with_scene, project, catalog=catalog) is False
    assert unit_lacks_scene_reference(text_without_scene, project, catalog=catalog) is True
    assert calls == 0
