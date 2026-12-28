"""视频单元正文的发声记号派生与降级可见性 warning。"""

import unicodedata

import pytest

from lib.i18n import MESSAGES, _
from lib.script.reference_video.script_preview import (
    WARN_MALFORMED_SPEECH,
    WARN_REFERENCE_AUDIO_OVERFLOW,
    WARN_SILENT_EPISODE,
    WARN_SILENT_MODEL,
    WARN_SPEAKER_AUDIO_NEEDS_IMAGE,
    WARN_SPEAKER_AUDIO_UNAVAILABLE,
    WARN_SPEAKER_WITHOUT_AUDIO,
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


def test_normative_lines_derive_dialogue_and_dedicated_voiceover():
    text = '@[张三] 推门进来。\n<say who="张三">我来了</say>\n@[李四] 抬眼。\n<say who="李四">你迟到了</say>'
    preview = build_script_preview(text, PROJECT, _SOFT, voiceover="那年冬天格外冷")
    assert [(u.kind, u.speaker, u.text) for u in preview.utterances] == [
        ("dialogue", "张三", "我来了"),
        ("dialogue", "李四", "你迟到了"),
        ("voiceover", None, "那年冬天格外冷"),
    ]


def test_marks_recognized_on_a_line_do_not_suppress_residual_say_warning_while_braces_are_prose():
    preview = build_script_preview(
        '中景。<say who="张三">我来了</say> 然后 <say who="李四">未闭合',
        PROJECT_WITHOUT_SCENES,
        _SOFT,
    )
    assert [u.text for u in preview.utterances] == ["我来了"]
    assert keys(preview) == [WARN_MALFORMED_SPEECH]

    brace_prose = build_script_preview("中景，黑板写着 {公式} 与未闭合 {括号", PROJECT_WITHOUT_SCENES, _SOFT)
    assert brace_prose.utterances == []
    assert brace_prose.warnings == []


def test_padded_speaker_uses_registered_character_without_warning():
    preview = build_script_preview(
        '开场。\n<say who=" 张三 ">我来了</say>',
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
    def test_unregistered_derivative_in_visual_mention_warns_once(self):
        preview = build_script_preview(
            '@[张三/夜行衣] 推门。<say who="张三">我来了</say>',
            PROJECT_WITH_DERIVATIVE,
            _SOFT,
        )

        assert keys(preview) == [WARN_UNREGISTERED_MENTION]
        assert preview.warnings[0]["params"] == {"name": "张三/夜行衣"}

    def test_onscreen_derivative_satisfies_reference_image_requirement_for_base_speaker(self):
        project = {
            **PROJECT,
            "characters": {
                **PROJECT["characters"],
                "张三": {
                    "reference_audio": "characters/refs_audio/张三.wav",
                    "derivatives": {"劲装": {}},
                },
            },
        }
        preview = build_script_preview(
            '@[酒馆] @[张三/劲装] 推门。\n<say who="张三">我来了</say>',
            project,
            VoiceRenderSettings(
                voice_consistency="native",
                max_reference_audio=3,
                requires_reference_image=True,
                audio_ready={"张三"},
            ),
        )

        assert [u.speaker for u in preview.utterances] == ["张三"]
        assert keys(preview) == []


def test_warn_speaker_without_reference_audio_only_on_native():
    text = '开场。\n<say who="李四">你迟到了</say>'
    native = build_script_preview(
        text, PROJECT_WITHOUT_SCENES, VoiceRenderSettings(voice_consistency="native", max_reference_audio=3)
    )
    assert keys(native) == [WARN_SPEAKER_WITHOUT_AUDIO]
    soft = build_script_preview(text, PROJECT_WITHOUT_SCENES, VoiceRenderSettings(voice_consistency="soft"))
    assert keys(soft) == []


def test_warn_speaker_audio_unavailable_distinguished_from_unset():
    text = '开场。\n<say who="张三">我来了</say>\n<say who="李四">你迟到了</say>'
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
    project = {
        "characters": {registered: {"reference_audio": "assets/audio/x.wav"}},
        "scenes": {},
        "props": {},
    }
    text = f'开场。\n<say who="{written}">Tôi đến rồi.</say>'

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
    text = '开场。\n<say who="张三">我来了</say>'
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
    text = '<say who="张三">我来了</say>'
    preview = build_script_preview(
        text,
        PROJECT_WITHOUT_SCENES,
        VoiceRenderSettings(voice_consistency="native", max_reference_audio=3, requires_reference_image=True),
    )
    assert keys(preview) == [WARN_SPEAKER_AUDIO_NEEDS_IMAGE]
    assert preview.warnings[0]["params"] == {"name": "张三"}


def test_warn_reference_audio_overflow():
    text = '开场。\n<say who="张三">我来了</say>\n<say who="旁白者">我也在</say>'
    preview = build_script_preview(
        text, PROJECT_WITHOUT_SCENES, VoiceRenderSettings(voice_consistency="native", max_reference_audio=1)
    )
    assert keys(preview) == [WARN_REFERENCE_AUDIO_OVERFLOW]
    assert preview.warnings[0]["params"] == {"limit": 1, "name": "旁白者"}


def test_silent_episode_drops_audio_bindings_on_native_model():
    text = '开场。\n<say who="张三">我来了</say>'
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
        '开场。\n<say who="张三">我来了</say>',
        PROJECT_WITHOUT_SCENES,
        VoiceRenderSettings(voice_consistency="none", requested_generate_audio=False, model_id="minimax-01"),
    )
    assert keys(preview) == [WARN_SILENT_EPISODE]


def test_silent_episode_keeps_utterances_for_lip_sync():
    preview = build_script_preview(
        '开场。\n<say who="张三">我来了</say>',
        PROJECT,
        VoiceRenderSettings(voice_consistency="native", requested_generate_audio=False),
    )
    assert [u.text for u in preview.utterances] == ["我来了"]


WARNING_KEYS = [
    WARN_UNREGISTERED_MENTION,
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
    text_with_scene = (
        '@[酒馆] 里，@[张三/劲装] 与 @[未知] 碰面。\n<say who="张三">我来了</say>\n<say who="李四">你迟到了</say>'
    )
    text_without_scene = '@[张三] 推门。\n<say who="张三">我来了</say>'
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
