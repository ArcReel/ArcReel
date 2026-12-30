import unicodedata

import pytest

from lib.project.asset_types import DERIVATIVES_FIELD
from lib.script.reference_video.text_parser import (
    canonicalize_speech_tags,
    dialogue_speakers,
    escape_plain_prompt_text,
    extract_mentions,
    format_say_tag,
    inspect_say_residue,
    line_speech_marks,
    normalize_prompt_source,
    referenced_asset_names,
    remap_mentions,
    render_mentions,
    render_mentions_as_subjects,
    resolve_references,
    rewrite_mentions,
    split_prompt_lines,
    split_speech_line,
    strip_speech_marks,
    unescape_speech_xml,
)


def _marks(line: str) -> list[tuple[str, str]]:
    return [(mark.speaker, mark.text) for mark in line_speech_marks(line)]


def test_extract_mentions_ordered_unique():
    """顺序即执行期参考图编号：重复提及去重，保留首次出现顺序。"""
    text = "@张三 看向 @酒馆\n@张三 拔剑 @长剑"
    assert extract_mentions(text) == ["张三", "酒馆", "长剑"]


def test_extract_mentions_covers_multiple_characters_across_lines():
    text = "@[张三] 与 @[李四] 对峙。\n@[王五] 从门外进来。"
    assert extract_mentions(text) == ["张三", "李四", "王五"]


def test_extract_mentions_strips_wrapped_names_before_deduplication():
    assert extract_mentions("@[ Hero ] 走向 @[Hero]，随后 @Hero 转身") == ["Hero"]


def test_extract_mentions_supports_wrapped_names():
    text = "@[角色甲（成年）] 引导@[角色乙]靠近@[载具甲]区域，使用@[道具甲]完成动作"
    assert extract_mentions(text) == ["角色甲（成年）", "角色乙", "载具甲", "道具甲"]


def test_extract_mentions_supports_punctuation_in_wrapped_scene_name():
    assert extract_mentions("@[载具甲]移动到@[地点甲·版本A]") == ["载具甲", "地点甲·版本A"]


def test_extract_mentions_without_any_mention():
    assert extract_mentions("没有任何提及") == []
    assert extract_mentions("") == []


def test_extract_mentions_keeps_unregistered_names():
    """解析层不认识资产表：未登记的名字照常派生，登记判定归 ``resolve_references``。"""
    assert extract_mentions("@张三 看向 @未登记的东西") == ["张三", "未登记的东西"]


def test_extract_mentions_rejects_non_ascii_legacy_letters():
    assert extract_mentions("@éclair @한글 @张三 @abc_123") == ["张三", "abc_123"]


def test_extract_mentions_rejects_curly_wrapped_form():
    assert extract_mentions("@[角色甲（成年）] 与 @{道具甲}") == ["角色甲（成年）"]


def test_speaker_only_inside_say_tag_is_excluded_from_references():
    assert extract_mentions('@[酒馆] 内景。<say who="张三">我来了</say>') == ["酒馆"]
    assert extract_mentions('@[张三] 推门。<say who="张三">我来了</say>') == ["张三"]
    assert extract_mentions('<say who="张三">我来了</say>\n<say who="李四">你也来了</say>') == []


def test_mention_ignores_email_like_prefix():
    """email 左侧是 \\w，不应被当成 mention。"""
    assert extract_mentions("contact a@张三 for help") == []
    assert extract_mentions("email: test@domain.com") == []
    assert extract_mentions("alice@example.com 和 bob@foo.io") == []
    assert extract_mentions("room9@张三") == []
    assert extract_mentions("user123@李四") == []


def test_mention_accepts_chinese_prefix():
    """中文左侧字符（\\u4e00-\\u9fff）不是 \\w，合法 mention 用法。"""
    assert extract_mentions("你好@张三") == ["张三"]
    assert extract_mentions("（对面）@李四 抬眼") == ["李四"]


def test_mention_accepts_whitespace_and_line_start():
    """空白字符 / 行首 / 标点前缀都应识别。"""
    assert extract_mentions("@张三") == ["张三"]
    assert extract_mentions("之后 @张三 回头") == ["张三"]
    assert extract_mentions("内景。\n@张三 开门") == ["张三"]
    assert extract_mentions("台词：@张三 起身") == ["张三"]


def test_mention_underscore_prefix_is_rejected():
    """underscore 属 \\w，`foo_@张三` 类打字错误不应触发 mention。"""
    assert extract_mentions("prefix_@张三") == []


def test_normalize_prompt_source_strips_control_bytes_and_normalizes_line_breaks_and_nfc():
    raw = unicodedata.normalize(
        "NFD",
        "\ufeff第一行\x00\x1f\r\n\ufeff@[Hiếu]\x7f\r第二行\x85第三行\u2028第四行\u2029第五行",
    )
    assert normalize_prompt_source(raw) == "第一行\n@[Hiếu]\n第二行\n第三行\n第四行\n第五行"
    assert split_prompt_lines(raw) == ["第一行", "@[Hiếu]", "第二行", "第三行", "第四行", "第五行"]


def test_bom_and_control_bytes_around_say_tag_and_mentions_are_normalized():
    line = '\ufeff<say who="\ufeff 张三 \x1f">我来了</say>'
    assert _marks(line) == [("张三", "我来了")]
    assert line_speech_marks(line)[0].raw == '<say who=" 张三 ">我来了</say>'
    assert extract_mentions("@酒馆 内景。\n" + line) == ["酒馆"]
    assert extract_mentions("\ufeff@[\ufeff张三] 站着。") == ["张三"]


def test_render_mentions_replaces_mentions():
    text = "中景，@张三 走进 @酒馆 找 @长剑。"
    rendered = render_mentions_as_subjects(text, {"张三", "酒馆", "长剑"})
    assert rendered == "中景，<张三> 走进 <酒馆> 找 <长剑>。"


def test_render_mentions_replaces_wrapped_mentions_without_spacing():
    text = "@[角色甲（成年）]引导@[角色乙]靠近@[载具甲]区域，使用@[道具甲]完成动作。"
    rendered = render_mentions_as_subjects(text, {"角色甲（成年）", "角色乙", "载具甲", "道具甲"})
    assert rendered == "<角色甲（成年）>引导<角色乙>靠近<载具甲>区域，使用<道具甲>完成动作。"


def test_render_mentions_unknown_mention_kept():
    text = "@张三 和 @未知 对话"
    rendered = render_mentions_as_subjects(text, {"张三"})
    assert "<张三>" in rendered
    assert "@未知" in rendered


def test_render_mentions_across_multiple_lines():
    text = "@张三 推门\n@张三 坐下"
    rendered = render_mentions_as_subjects(text, {"张三"})
    assert rendered == "<张三> 推门\n<张三> 坐下"


def test_render_mentions_as_subjects_strips_comparison_whitespace():
    assert render_mentions_as_subjects("@[ Hero ] 推门而入", ["Hero"]) == "<Hero> 推门而入"


def _proj(characters=None, scenes=None, props=None):
    return {
        "characters": characters or {},
        "scenes": scenes or {},
        "props": props or {},
    }


def test_resolve_references_character():
    proj = _proj(characters={"张三": {}})
    refs, missing = resolve_references(["张三"], proj)
    assert len(refs) == 1
    assert refs[0].type == "character"
    assert refs[0].name == "张三"
    assert missing == []


def test_resolve_references_scene_and_prop():
    proj = _proj(scenes={"酒馆": {}}, props={"长剑": {}})
    refs, missing = resolve_references(["酒馆", "长剑"], proj)
    types = {r.name: r.type for r in refs}
    assert types == {"酒馆": "scene", "长剑": "prop"}
    assert missing == []


def test_resolve_references_missing_reports_name():
    refs, missing = resolve_references(["张三", "未知"], _proj(characters={"张三": {}}))
    assert len(refs) == 1
    assert missing == ["未知"]


def test_resolve_references_preserves_order():
    proj = _proj(characters={"B": {}}, scenes={"A": {}}, props={"C": {}})
    refs, _ = resolve_references(["A", "B", "C"], proj)
    assert [r.name for r in refs] == ["A", "B", "C"]


def test_resolve_references_deduplicates_shared_comparison_key():
    refs, missing = resolve_references(["Hero", " Hero "], _proj(characters={"Hero": {}}))

    assert [(ref.type, ref.name) for ref in refs] == [("character", "Hero")]
    assert missing == []


def test_resolve_references_empty_input():
    refs, missing = resolve_references([], _proj())
    assert refs == []
    assert missing == []


def test_resolve_references_uses_priority_for_corrupt_shared_namespace():
    project = _proj(characters={"Shared": {}}, scenes={"Shared": {}})

    refs, missing = resolve_references(["Shared"], project)

    assert [(ref.type, ref.name) for ref in refs] == [("character", "Shared")]
    assert missing == []


_NAME_NFC = unicodedata.normalize("NFC", "Hiếu")
_NAME_NFD = unicodedata.normalize("NFD", "Hiếu")


@pytest.mark.parametrize("registered", [_NAME_NFC, _NAME_NFD], ids=["登记NFC", "登记NFD"])
@pytest.mark.parametrize("written", [_NAME_NFC, _NAME_NFD], ids=["出场NFC", "出场NFD"])
def test_resolve_references_matches_across_encoding_forms(registered: str, written: str):
    refs, missing = resolve_references([written], _proj(characters={registered: {}}))
    assert [(r.type, r.name) for r in refs] == [("character", _NAME_NFC)]
    assert missing == []


@pytest.mark.parametrize("registered", [_NAME_NFC, _NAME_NFD], ids=["登记NFC", "登记NFD"])
@pytest.mark.parametrize("written", [_NAME_NFC, _NAME_NFD], ids=["出场NFC", "出场NFD"])
def test_render_mentions_as_subjects_matches_across_encoding_forms(registered: str, written: str):
    assert render_mentions_as_subjects(f"@[{written}] 推门而入", [registered]) == f"<{_NAME_NFC}> 推门而入"


def test_strip_speech_marks_is_the_other_half_of_a_lossless_split():
    line = '@[张三] 推门。<say who="张三">我来了</say>屋里安静。'
    parts = split_speech_line(line)
    joined = "".join(part if isinstance(part, str) else part.raw for part in parts)
    assert joined == line
    assert strip_speech_marks(line) == "@[张三] 推门。屋里安静。"


def test_speech_marks_normalize_to_nfc():
    line = unicodedata.normalize("NFD", '<say who="Nguyễn">Chào</say>')
    assert _marks(line) == [("Nguyễn", "Chào")]


def test_extract_mentions_does_not_fuse_ascii_prefix_across_speech_mark():
    assert extract_mentions('0<say who="主角">!</say>@[主角]') == ["主角"]


def _proj_with_derivatives(**by_character: list[str]) -> dict:
    return _proj(
        characters={
            name: {DERIVATIVES_FIELD: {derivative: {} for derivative in derivatives}}
            for name, derivatives in by_character.items()
        }
    )


class TestDerivativeReferenceParsing:
    def test_scene_view_mentions_resolve_only_registered_views(self):
        project = {"scenes": {"客厅": {"derivatives": {"反打视角": {}}}}}
        refs, missing = resolve_references(
            extract_mentions("@[客厅] 切到 @[客厅/反打视角] 再切到 @[客厅/窗边]"), project
        )
        assert [(ref.type, ref.name) for ref in refs] == [("scene", "客厅"), ("scene", "客厅/反打视角")]
        assert missing == ["客厅/窗边"]

    def test_registered_derivative_resolves_to_a_character_reference(self):
        refs, missing = resolve_references(["张三/劲装"], _proj_with_derivatives(张三=["劲装"]))

        assert [(ref.type, ref.name) for ref in refs] == [("character", "张三/劲装")]
        assert missing == []

    def test_unregistered_derivative_is_reported_missing(self):
        refs, missing = resolve_references(["张三/夜行衣"], _proj_with_derivatives(张三=["劲装"]))

        assert refs == []
        assert missing == ["张三/夜行衣"]

    def test_base_and_derivative_are_two_references(self):
        refs, missing = resolve_references(["张三", "张三/劲装"], _proj_with_derivatives(张三=["劲装"]))

        assert [ref.name for ref in refs] == ["张三", "张三/劲装"]
        assert missing == []

    def test_derivative_mention_in_the_body_is_extracted(self):
        assert extract_mentions("@[张三/劲装] 推开门") == ["张三/劲装"]


class TestDerivativeSpeakerSlot:
    def test_speaker_normalizes_any_look_suffix_to_base_character(self):
        marks = line_speech_marks('<say who="张三/劲装">我来了</say>')

        assert [(mark.speaker, mark.text) for mark in marks] == [("张三", "我来了")]
        assert format_say_tag("张三/劲装", "我来了") == '<say who="张三">我来了</say>'
        assert (
            canonicalize_speech_tags('@[张三/劲装] 推门 <say who="张三/劲装">我来了</say>')
            == '@[张三/劲装] 推门 <say who="张三">我来了</say>'
        )

    def test_base_speaker_stays_unchanged(self):
        marks = line_speech_marks('<say who="张三">我来了</say>')

        assert [(mark.speaker, mark.text) for mark in marks] == [("张三", "我来了")]

    def test_speaker_slot_without_a_base_name_is_not_a_mark(self):
        assert _marks('<say who="/劲装">我来了</say>') == []

    def test_speaker_slot_is_still_excluded_from_reference_images(self):
        assert extract_mentions('<say who="张三/劲装">我来了</say>') == []

    def test_dialogue_speakers_report_base_characters_in_order(self):
        text = '<say who="张三/劲装">我来了</say>\n<say who="李四">你好</say>\n<say who="张三">再来</say>'

        assert dialogue_speakers(text) == ["张三", "李四"]


class TestReferencedAssetNames:
    def test_referenced_asset_names_include_base_speaker_not_look(self):
        assert referenced_asset_names('<say who="张三/劲装">我来了</say>@[酒馆]') == ["张三", "酒馆"]

    def test_referenced_asset_names_deduplicate_in_first_appearance_order(self):
        assert referenced_asset_names("@[乙] @[甲]\n@[甲]") == ["乙", "甲"]


class TestRewriteDerivativeMentions:
    def test_character_rename_rewrites_the_derivative_form(self):
        assert rewrite_mentions("@[张三] 与 @[张三/劲装]", "张三", "李四") == ("@[李四] 与 @[李四/劲装]", 2)

    def test_derivative_rename_only_touches_that_form(self):
        text = '@[张三] @[张三/劲装] @[张三/兽化] <say who="张三">出发</say>'

        assert rewrite_mentions(text, "张三/劲装", "张三/夜行衣") == (
            '@[张三] @[张三/夜行衣] @[张三/兽化] <say who="张三">出发</say>',
            1,
        )

    def test_speaker_slot_say_who_is_rewritten_to_base_character(self):
        assert rewrite_mentions('<say who="张三">我来了</say>', "张三", "李四") == (
            '<say who="李四">我来了</say>',
            1,
        )

    def test_other_characters_derivatives_are_untouched(self):
        assert rewrite_mentions("@[王五/劲装]", "张三", "李四") == ("@[王五/劲装]", 0)


def test_render_mentions_hands_each_name_to_the_renderer_in_comparison_form():
    mapping = {"张三": "图1", "张三/黑化": "图2"}
    text = "@[张三]坐在窗边，@[怀表]与 @[李四] 同框；@[张三/黑化]立在门口"
    assert render_mentions(text, lambda name: mapping.get(name, name)) == "图1坐在窗边，怀表与 李四 同框；图2立在门口"


def test_render_mentions_matches_across_unicode_forms():
    nfc = unicodedata.normalize("NFC", "Hiếu")
    nfd = unicodedata.normalize("NFD", "Hiếu")
    assert render_mentions(f"@[{nfd}] 抬头", lambda name: "图1" if name == nfc else name) == "图1 抬头"


def test_render_mentions_without_mentions_returns_the_exact_text():
    nfd_text = unicodedata.normalize("NFD", "Hiếu 抬头看向窗外")
    assert render_mentions(nfd_text, lambda name: "图1") is nfd_text


def test_render_mentions_matches_char_by_char_reference_across_edge_and_random_inputs():
    import random

    from lib.project.asset_types import asset_name_comparison_key

    def reference_render(raw_text: str) -> str:
        text = normalize_prompt_source(raw_text)

        def ascii_word(ch: str) -> bool:
            return ch == "_" or (ch.isascii() and ch.isalnum())

        def legacy(ch: str) -> bool:
            return ch == "_" or (ch.isascii() and ch.isalnum()) or ("\u4e00" <= ch <= "\u9fff")

        parts: list[str] = []
        matched = False
        i = 0
        n = len(text)
        while i < n:
            if text[i] != "@" or (i > 0 and ascii_word(text[i - 1])) or i + 1 >= n:
                parts.append(text[i])
                i += 1
                continue
            if text[i + 1] == "[":
                start = i + 2
                close = text.find("]", start)
                lf = text.find("\n", start)
                line_end = n if lf == -1 else lf
                if close != -1 and start < close < line_end:
                    parts.append(f"<<{asset_name_comparison_key(text[start:close])}>>")
                    matched = True
                    i = close + 1
                    continue
                parts.append(text[i])
                i += 1
                continue
            j = i + 1
            while j < n and legacy(text[j]):
                j += 1
            if j > i + 1:
                parts.append(f"<<{asset_name_comparison_key(text[i + 1 : j])}>>")
                matched = True
                i = j
                continue
            parts.append(text[i])
            i += 1
        return "".join(parts) if matched else raw_text

    cases = [
        "",
        "@",
        "@[",
        "@[]",
        "@[]]",
        "a@b",
        "x @[角色/衍生] 说 @hero, @[场景 A]",
        "@[跨\n行]",
        "@[跨\r行] @[ok]",
        "@@[a]@[b]@c_1@中文名 末尾@",
        "email foo@bar.com and @[x]]",
        "@[a@[b]] @[",
        "@[x\n@[y] @[z\r]",
        "@[" * 50 + "\n" + "]" + "@[" * 50 + "]",
        "@[ @角色 @[ok]",
    ]
    for text in cases:
        assert render_mentions(text, lambda name: f"<<{name}>>") == reference_render(text), repr(text)

    rng = random.Random(20261208)
    alphabet = ["@", "[", "]", "\n", "\r", " ", "a", "Z", "_", "1", "中", "：", "{", "}", "/", ".", "é"]
    for _ in range(1000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        assert render_mentions(text, lambda name: f"<<{name}>>") == reference_render(text), repr(text)


class TestInlineSayTagContract:
    def test_say_tag_parses_inline_and_excludes_offscreen_speaker_from_visual_mentions(self):
        line = '中景，@[酒馆] 木门推开，<say who="张三">钥匙呢？</say> 吧台后 <say who="李四">丢了。</say>'
        marks = line_speech_marks(line)
        assert [(m.speaker, m.text) for m in marks] == [
            ("张三", "钥匙呢？"),
            ("李四", "丢了。"),
        ]
        assert extract_mentions(line) == ["酒馆"]
        assert dialogue_speakers(line) == ["张三", "李四"]
        assert referenced_asset_names(line) == ["酒馆", "张三", "李四"]

    def test_say_tag_roundtrips_xml_special_characters_and_literal_plain_tags(self):
        tag = format_say_tag('张三 "A&B"', "看 <3米> & </say> 标签")
        assert tag == '<say who="张三 &quot;A&amp;B&quot;">看 &lt;3米&gt; &amp; &lt;/say&gt; 标签</say>'
        marks = line_speech_marks(tag)
        assert [(m.speaker, m.text) for m in marks] == [('张三 "A&B"', "看 <3米> & </say> 标签")]

        literal_prose = escape_plain_prompt_text('距离 < 3米，字面写 <say who="x">y</say> 与 &lt;tag&gt;')
        assert line_speech_marks(literal_prose) == []
        assert inspect_say_residue(literal_prose) is None
        assert unescape_speech_xml(literal_prose) == '距离 < 3米，字面写 <say who="x">y</say> 与 &lt;tag&gt;'

    def test_curly_braces_are_ordinary_prose_in_1_0_runtime(self):
        from lib.script.reference_video.script_preview import derive_utterances
        from lib.speech.speech_composition import SpeechMode, admit_script_unit

        for prose in (
            "@[林晓]（焦急）：{快跑！}",
            "@[酒馆] 内景。旁白：{那年冬天}",
            "特写，密码锁显示 {0421}，未闭合 {花括号",
        ):
            assert line_speech_marks(prose) == []
            assert strip_speech_marks(prose) == prose
            assert derive_utterances(prose) == ([], [])
            admission = admit_script_unit("video_units", {"unit_id": "E1U1", "text": prose})
            assert admission.allowed is True
            assert admission.mode is SpeechMode.SILENT

        assert extract_mentions("@[林晓]：{快跑！}") == ["林晓"]
        assert extract_mentions("@[海报 旁白：{你好}]") == ["海报 旁白：{你好}"]
        pan_say_mention = 'Pan<say who="甲">回头</say>@[海报 旁白：{你好}]'
        pan_admission = admit_script_unit("video_units", {"unit_id": "E1U1b", "text": pan_say_mention})
        assert pan_admission.problems == ()
        assert [(u.speaker, u.text) for u in derive_utterances(pan_say_mention)[0]] == [("甲", "回头")]
        cjk_say_body = '开场<say who="甲">请读<say中文></say>'
        assert [(m.speaker, m.text) for m in line_speech_marks(cjk_say_body)] == [("甲", "请读<say中文>")]
        assert render_mentions_as_subjects("@[A&amp;B] 与 &lt;光&gt;", ["A&amp;B"]) == "<A&amp;B> 与 <光>"

    @pytest.mark.parametrize(
        ("bad", "expected_kind"),
        [
            ('<say who="">无名台词</say>', "empty_speaker"),
            ('<say who="   ">空白说话人</say>', "empty_speaker"),
            ('<say who="张三">未闭合台词', "parse_failed"),
            ("<say>缺少who属性</say>", "parse_failed"),
            ('<say who="张三">   </say>', "parse_failed"),
            ('<say who="/劲装">缺少本体</say>', "parse_failed"),
            ("多余闭合标签 </say>", "parse_failed"),
            ('＜say who="张三"＞全角标签＜/say＞', "parse_failed"),
        ],
    )
    def test_malformed_or_empty_speaker_say_residue_is_classified(self, bad: str, expected_kind: str):
        parts = split_speech_line(bad)
        assert [p for p in parts if not isinstance(p, str)] == []
        rest = "".join(p for p in parts if isinstance(p, str))
        issue = inspect_say_residue(rest)
        assert issue is not None
        assert issue[0] == expected_kind

    def test_rewrite_and_remap_mentions_update_say_who_and_derivatives(self):
        source = '@[张三/劲装] 拔剑，<say who="张三">来吧！</say>'
        rewritten, count = rewrite_mentions(source, "张三", "赵六")
        assert count == 2
        assert rewritten == '@[赵六/劲装] 拔剑，<say who="赵六">来吧！</say>'

        remapped = remap_mentions(
            source,
            lambda name, is_speaker: "@[王五]" if (name == "张三" and is_speaker) else None,
        )
        assert remapped == '@[张三/劲装] 拔剑，<say who="王五">来吧！</say>'

    def test_rewrite_mentions_preserves_spoken_text_inside_say_body_and_normalizes_multiline_say(self):
        source = '@[站台] 远景，<say who="张三">快去@[站台]集合</say>'
        rewritten, count = rewrite_mentions(source, "站台", "月台")
        assert count == 1
        assert rewritten == '@[月台] 远景，<say who="张三">快去@[站台]集合</say>'

        multiline_tag = format_say_tag("张三", "第一句\r\n第二句\u2028第三句\u2029第四句")
        assert len(multiline_tag.splitlines()) == 1
        assert [(m.speaker, m.text) for m in line_speech_marks(multiline_tag)] == [
            ("张三", "第一句 第二句 第三句 第四句")
        ]

        single_quoted = "<say who='Old'>你好</say>"
        renamed_single, single_count = rewrite_mentions(single_quoted, "Old", "O'Neil")
        assert single_count == 1
        assert renamed_single == '<say who="O\'Neil">你好</say>'
        assert [(m.speaker, m.text) for m in line_speech_marks(renamed_single)] == [("O'Neil", "你好")]
