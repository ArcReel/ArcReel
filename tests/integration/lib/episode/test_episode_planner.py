"""分集规划服务的行为测试（mock 文本后端，不触真实 LLM）。

只断言外部行为：账本内容、派生文件、由账本推导的规划起点、报错与返回摘要；prompt 仅在明确的
逐字兼容契约下锁定，内部调用次数仅在重试语义下断言。
"""

import asyncio
import json
import unicodedata
from collections.abc import Callable
from pathlib import Path

import pytest

from lib.episode.episode_planner import (
    EpisodePlanner,
    EpisodePlanningError,
    PlanningConflictError,
)
from lib.episode.episode_source_commands import EpisodeSourceError
from tests.fakes import FakeTextGenerator

SOURCE = (
    "第一章 山村少年。李恒在山村长大，自幼习得吐纳之法。"
    "一日他在后山偶得一枚古玉，玉中藏着剑诀。"
    "第二章 下山。李恒辞别师父，踏上去往青云城的路。"
    "城门口他撞见了被追杀的少女。"
    "第三章 风波。少女身份成谜，李恒被卷入漩涡之中。"
)

ANCHOR_EP1 = "玉中藏着剑诀。"
ANCHOR_EP2 = "被追杀的少女。"
ANCHOR_EP3 = "卷入漩涡之中。"

_THREE_EPISODE_DRAFT = [
    {"title": "甲", "hook": "甲", "end_anchor": ANCHOR_EP1},
    {"title": "乙", "hook": "乙", "end_anchor": ANCHOR_EP2},
    {"title": "丙", "hook": "丙", "end_anchor": ANCHOR_EP3},
]

_TARGET_VOLUME_UNSET_LINE = "- 每集目标体量：未设置，请按短视频节奏自行把握（以剧情弧完整优先）"


def _expected_planning_prompt(
    target_volume_line: str, *, content_mode: str, source_kind: str, output_language: str
) -> str:
    """完整锁住目标体量三种来源之外的既有 planning prompt。"""
    screenplay = source_kind == "screenplay"
    if screenplay:
        lines = [
            "你是短视频分集规划师。下面是作者已写好的成品剧本片段，请保留作者原有的分集结构，直接提取而非重新切分。"
        ]
    else:
        lines = [
            "你是短视频分集规划师。请把下面的小说原文片段切分为若干集，每一集都必须是一个完整的剧情弧，",
            "并在集尾留下让观众想看下一集的钩子。",
        ]
    lines += [
        "",
        "# 项目信息",
        f"- 创作类型：{'剧情演绎（drama）' if content_mode == 'drama' else '旁白/解说（narration）'}",
        f"- 标题、钩子、故事节点和下集预告的输出语言：{output_language}。",
        target_volume_line,
        f"- 本批最多规划 {64 if content_mode == 'drama' else 160} 集",
        "",
        "# 切分规则",
        "- 每一集给出 title（吸引人的短标题）、hook（集尾钩子说明：为何在此处切分、给观众留下了什么悬念）、",
        "  end_anchor（本集结尾处的原文片段，10～30 个字符，必须从下方原文中逐字摘抄、含标点，且在整段原文中唯一出现；",
        "  本集内容 = 上一集结尾之后到该片段末尾为止的全部原文）。",
    ]
    if screenplay:
        lines.append(
            "- 剧本自带分集时照用作者的分集：一集 = 从本集开头到下一集开头之前的全部文字，"
            "作者写在两集开头之间的文字都归属前一集，end_anchor 取这段文字末尾的原文片段；"
            "title / hook 也取自剧本（作者写明的集标题、集尾钩子）。"
            "剧本未分集时按完整剧情弧切分，每一集都是一个完整的故事段落。"
        )
    if content_mode == "drama":
        lines.append(
            "- 每一集另给出 story_beats（本集故事节点列表，按顺序）"
            "与 next_episode_teaser（下集预告语；最后一集若后续未知可为 null）"
            + (
                "；剧本已写明本集节点 / 下集预告时沿用原文，语言不同时译为输出语言。未写明时自行提炼。"
                if screenplay
                else "。"
            )
        )
    lines += [
        "- 各集按顺序排列，end_anchor 位置必须严格递增（范围连续、不重叠、不留空洞）。",
        "- 这段原文已包含全文结尾：请规划到结尾，最后一集的 end_anchor 取全文结尾处的片段，不要留尾巴。",
        "- 如果本段原文中找不到任何剧情弧完整的切分点，请返回空的 episodes 列表，切勿强行切分。",
        "- 只输出符合 schema 的 JSON，不要输出其他内容。",
        "",
        "# 剧本原文片段" if screenplay else "# 小说原文片段",
        "---",
        SOURCE,
        "---",
    ]
    return "\n".join(lines)


def _end_of(anchor: str, text: str = SOURCE) -> int:
    return text.index(anchor) + len(anchor)


def _fake_generator(responses: list[str | BaseException], *, planning_output_budget: int = 64000) -> FakeTextGenerator:
    fake = FakeTextGenerator(*responses)
    fake.planning_output_budget = planning_output_budget
    return fake


def _write_project(
    tmp_path: Path,
    *,
    content_mode: str = "narration",
    episodes: list | None = None,
    extra: dict | None = None,
    source_text: str = SOURCE,
    whole_source: tuple[str, ...] = ("novel.txt",),
    source_kinds: tuple[str, ...] | None = None,
) -> Path:
    """``source_kinds`` 与 ``whole_source`` 逐个对应，记在整本源文清单项上；缺省不记。"""
    project_dir = tmp_path / "projects" / "demo-proj"
    (project_dir / "source").mkdir(parents=True)
    project = {
        "schema_version": 22,
        "title": "测试项目",
        "content_mode": content_mode,
        "generation_mode": "storyboard",
        "characters": {},
        "scenes": {},
        "props": {},
        "episodes": episodes or [],
        "whole_source_files": [
            {"source_file": f"source/{name}", **({} if source_kinds is None else {"source_kind": source_kinds[i]})}
            for i, name in enumerate(whole_source)
        ],
    }
    if extra:
        project.update(extra)
    (project_dir / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    (project_dir / "source" / "novel.txt").write_text(source_text, encoding="utf-8")
    return project_dir


def _load_project(project_dir: Path) -> dict:
    return json.loads((project_dir / "project.json").read_text(encoding="utf-8"))


async def _rewrite_project_elsewhere(project_dir: Path, mutate: Callable[[dict], None]) -> str:
    """模拟模型调用期间另一个写方改写 project.json，返回改写后的全文。

    另一个写方不在被测调用的事件循环上，改写放进工作线程。
    """

    def _rewrite() -> str:
        project = _load_project(project_dir)
        mutate(project)
        text = json.dumps(project, ensure_ascii=False)
        (project_dir / "project.json").write_text(text, encoding="utf-8")
        return text

    return await asyncio.to_thread(_rewrite)


def _plan_response(episodes: list[dict]) -> str:
    return json.dumps({"episodes": episodes}, ensure_ascii=False)


class TestPlan:
    @pytest.mark.parametrize(
        ("bad_raw", "expected_reason", "redacted_tokens", "expected_log_token"),
        [
            (
                '{"episodes": [{"title": "他说"你好"", "hook": "h", "end_anchor": "锚点"}]}',
                "不是合法 JSON",
                ("你好",),
                None,
            ),
            (
                json.dumps({"合成字段标记": ANCHOR_EP1}, ensure_ascii=False),
                "不符合 schema",
                (ANCHOR_EP1, "合成字段标记"),
                "episodes",
            ),
        ],
        ids=["malformed_json_unescaped_quote", "bare_episode_dict"],
    )
    async def test_plan_retries_on_unparseable_or_schema_invalid_draft_and_redacts_warning_log(
        self,
        tmp_path: Path,
        caplog,
        bad_raw: str,
        expected_reason: str,
        redacted_tokens: tuple[str, ...],
        expected_log_token: str | None,
    ):
        """解析层拒绝非法 JSON 与裸对象：转为重试反馈回传模型，警告日志仅记摘要不泄正文。"""
        project_dir = _write_project(tmp_path)
        fake = _fake_generator(
            [bad_raw, _plan_response([{"title": "山村少年", "hook": "h", "end_anchor": ANCHOR_EP1}])]
        )

        with caplog.at_level("WARNING", logger="lib.episode.episode_planner"):
            result = await EpisodePlanner(project_dir, generator=fake).plan()

        assert len(fake.requests) == 2
        assert expected_reason in fake.requests[1].prompt
        if expected_log_token is not None:
            assert expected_log_token in fake.requests[1].prompt
            assert expected_log_token in caplog.text
        assert f"response_chars={len(bad_raw)}" in caplog.text
        for token in redacted_tokens:
            assert token not in caplog.text
        assert [s.title for s in result.episodes] == ["山村少年"]

    async def test_plan_writes_independent_episodes_and_advances_cursor(self, tmp_path: Path):
        project_dir = _write_project(tmp_path)
        fake = _fake_generator(
            [
                _plan_response(
                    [
                        {"title": "古玉藏诀", "hook": "玉中剑诀来历成谜", "end_anchor": ANCHOR_EP1},
                        {"title": "城门遇袭", "hook": "少女为何被追杀", "end_anchor": ANCHOR_EP2},
                    ]
                )
            ]
        )
        planner = EpisodePlanner(project_dir, generator=fake)

        result = await planner.plan()

        project = _load_project(project_dir)
        eps = project["episodes"]
        assert [e["episode"] for e in eps] == [1, 2]
        assert eps[0]["title"] == "古玉藏诀"
        assert eps[0]["hook"] == "玉中剑诀来历成谜"
        assert eps[0]["source_origin"] == "own"
        assert (
            project["split_position"]
            == result.cursor
            == {"source_file": "source/novel.txt", "offset": _end_of(ANCHOR_EP2)}
        )
        ep1 = (project_dir / "source" / "episode_1.txt").read_text(encoding="utf-8")
        ep2 = (project_dir / "source" / "episode_2.txt").read_text(encoding="utf-8")
        assert ep1 == SOURCE[: _end_of(ANCHOR_EP1)]
        assert ep2 == SOURCE[_end_of(ANCHOR_EP1) : _end_of(ANCHOR_EP2)]

        assert [s.episode for s in result.episodes] == [1, 2]
        assert result.episodes[0].title == "古玉藏诀"
        assert result.episodes[0].hook == "玉中剑诀来历成谜"
        assert result.episodes[0].reading_units > 0
        assert result.source_exhausted is False

    async def test_plan_retries_on_ambiguous_and_non_monotonic_anchors(self, tmp_path: Path):
        """锚点不唯一 / 范围不连续同样触发重试，失败原因可区分。"""
        repeated = "李恒抬头看了看天。"
        source = "山中清晨。" + repeated + "他继续赶路。" + repeated + "夜幕降临，他找到了破庙。"
        project_dir = _write_project(tmp_path, source_text=source)
        fake = _fake_generator(
            [
                _plan_response([{"title": "甲", "hook": "甲", "end_anchor": repeated}]),
                _plan_response(
                    [
                        {"title": "甲", "hook": "甲", "end_anchor": "他继续赶路。"},
                        {"title": "乙", "hook": "乙", "end_anchor": "山中清晨。"},
                    ]
                ),
                _plan_response([{"title": "丙", "hook": "丙", "end_anchor": "他继续赶路。"}]),
            ]
        )

        result = await EpisodePlanner(project_dir, generator=fake).plan()

        assert len(fake.requests) == 3
        assert "2 次" in fake.requests[1].prompt
        assert "连续" in fake.requests[2].prompt
        assert [s.title for s in result.episodes] == ["丙"]

    async def test_plan_rejects_overlapping_anchor_occurrences_as_ambiguous(self, tmp_path: Path):
        """锚点重叠出现同样判不唯一：非重叠计数会把 "哪哪哪" 中的 "哪哪" 误判为唯一定位。"""
        source = "天哪哪哪，山里炸开了锅。李恒收剑而立。"
        project_dir = _write_project(tmp_path, source_text=source)
        fake = _fake_generator(
            [
                _plan_response([{"title": "甲", "hook": "甲", "end_anchor": "哪哪"}]),
                _plan_response([{"title": "乙", "hook": "乙", "end_anchor": "李恒收剑而立。"}]),
            ]
        )

        result = await EpisodePlanner(project_dir, generator=fake).plan()

        assert len(fake.requests) == 2
        assert "2 次" in fake.requests[1].prompt
        assert [s.title for s in result.episodes] == ["乙"]

    @pytest.mark.parametrize(
        ("source", "matched_sub", "anchor", "content_mode"),
        [
            pytest.param(SOURCE, ANCHOR_EP1, "古玉,玉中藏着剑诀.", "narration", id="halfwidth_punctuation"),
            pytest.param(SOURCE, ANCHOR_EP2, "被追杀的少女.", "drama", id="drama_punctuation_width"),
            pytest.param(
                "The hero\u3000rose at dawn. Then darkness fell over the land.",
                "dawn.",
                "The hero rose at dawn.",
                "narration",
                id="whitespace_width",
            ),
            pytest.param(
                unicodedata.normalize("NFC", "Tôi yêu tiếng Việt. Hôm nay trời đẹp lắm."),
                "Tôi yêu tiếng Việt.",
                unicodedata.normalize("NFD", "Tôi yêu tiếng Việt."),
                "narration",
                id="unicode_nfd_vs_nfc",
            ),
            pytest.param(
                "Tôi yêu tiếng Việt.\nHôm nay trời đẹp lắm. Mọi thứ thật tuyệt vời.",
                "Tôi yêu tiếng Việt.\nHôm nay",
                unicodedata.normalize("NFD", "Tôi yêu tiếng Việt.\nHôm nay").replace("\n", "\r\n"),
                "narration",
                id="crlf_and_combining_length_change",
            ),
            pytest.param(
                "他说：“古玉里藏着剑诀。”少女沉默不语。",
                "“古玉里藏着剑诀。”",
                '"古玉里藏着剑诀。"',
                "narration",
                id="curly_double_quote_to_straight",
            ),
            pytest.param(
                '他说："古玉里藏着剑诀。"少女沉默不语。',
                '"古玉里藏着剑诀。"',
                "“古玉里藏着剑诀。”",
                "narration",
                id="straight_double_quote_to_curly",
            ),
            pytest.param(
                "少女低声说：‘我不是坏人。’李恒不再追问。",
                "‘我不是坏人。’",
                "'我不是坏人。'",
                "narration",
                id="curly_single_quote_to_straight",
            ),
            pytest.param(
                "古玉估价约〜百金，来历不明。少女转身离去。",
                "约〜百金，来历不明。",
                "约～百金，来历不明。",
                "narration",
                id="cjk_wave_dash_to_fullwidth",
            ),
            pytest.param(
                "古玉估价约〜百金，来历不明。少女转身离去。",
                "约〜百金，来历不明。",
                "约~百金，来历不明。",
                "narration",
                id="cjk_wave_dash_to_halfwidth",
            ),
            pytest.param(
                "少女喊道：＂别跑，＇等等我＇！＂李恒停下脚步。",
                "＂别跑，＇等等我＇！＂",
                "\"别跑，'等等我'！\"",
                "narration",
                id="fullwidth_straight_quote_to_halfwidth",
            ),
        ],
    )
    async def test_plan_resolves_anchor_with_folded_variant(
        self, tmp_path: Path, source: str, matched_sub: str, anchor: str, content_mode: str
    ):
        """锚点与源文在标点/空白/引号/波浪号/NFC+CRLF 上存在等价差异时，折叠容错还原精确源文偏移，一次通过不重试。"""
        project_dir = _write_project(tmp_path, content_mode=content_mode, source_text=source)
        draft: dict[str, object] = {"title": "甲", "hook": "hook", "end_anchor": anchor}
        if content_mode == "drama":
            draft |= {"story_beats": ["辞别师父", "城门遇袭"], "next_episode_teaser": "风波将起"}
        fake = _fake_generator([_plan_response([draft])])

        result = await EpisodePlanner(project_dir, generator=fake).plan()

        assert len(fake.requests) == 1
        end = source.index(matched_sub) + len(matched_sub)
        eps = _load_project(project_dir)["episodes"]
        if content_mode == "drama":
            assert eps[0]["outline"]["story_beats"] == ["辞别师父", "城门遇袭"]
        assert (project_dir / "source" / "episode_1.txt").read_text(encoding="utf-8") == source[:end]
        assert [s.title for s in result.episodes] == ["甲"]

    async def test_plan_rejects_anchor_ambiguous_after_punctuation_folding(self, tmp_path: Path):
        """折叠后仍命中多处：维持「无法唯一定位」拒绝并重试，不静默挑第一处。"""
        source = "他说好的。她说好的。后来他离开了。"
        project_dir = _write_project(tmp_path, source_text=source)
        fake = _fake_generator(
            [
                _plan_response([{"title": "甲", "hook": "甲", "end_anchor": "说好的."}]),
                _plan_response([{"title": "乙", "hook": "乙", "end_anchor": "后来他离开了。"}]),
            ]
        )

        result = await EpisodePlanner(project_dir, generator=fake).plan()

        assert len(fake.requests) == 2
        assert "无法唯一定位" in fake.requests[1].prompt
        assert "2 次" in fake.requests[1].prompt
        assert [s.title for s in result.episodes] == ["乙"]

    async def test_plan_raises_and_leaves_project_untouched_after_retry_exhaustion(self, tmp_path: Path):
        """重试耗尽：抛 EpisodePlanningError，账本与文件零变更（原子性）。"""
        project_dir = _write_project(tmp_path)
        before = (project_dir / "project.json").read_text(encoding="utf-8")
        bad = _plan_response([{"title": "坏", "hook": "坏", "end_anchor": "不在原文里"}])
        fake = _fake_generator([bad, bad, bad])

        with pytest.raises(EpisodePlanningError):
            await EpisodePlanner(project_dir, generator=fake).plan()

        assert (project_dir / "project.json").read_text(encoding="utf-8") == before
        assert not list((project_dir / "source").glob("episode_*.txt"))

    async def test_plan_raises_planning_conflict_when_ledger_advances_during_call(self, tmp_path: Path):
        """请求在途时账本被另一次调用抢先提交、有效起点前移：锁内复核发现不一致，整批作废，账本与磁盘均无写入。"""
        project_dir = _write_project(tmp_path)
        after_concurrent_commit: list[str] = []

        class _ConcurrentCommitGenerator(FakeTextGenerator):
            async def generate(self, request, project_name=None, *, require_complete: bool = False):
                def _commit_concurrently(project: dict) -> None:
                    project["split_position"] = {"source_file": "source/novel.txt", "offset": _end_of(ANCHOR_EP1)}

                after_concurrent_commit.append(await _rewrite_project_elsewhere(project_dir, _commit_concurrently))
                return await super().generate(request, project_name, require_complete=require_complete)

        fake = _ConcurrentCommitGenerator(
            _plan_response([{"title": "古玉藏诀", "hook": "玉中剑诀来历成谜", "end_anchor": ANCHOR_EP1}])
        )

        with pytest.raises(PlanningConflictError, match="并发"):
            await EpisodePlanner(project_dir, generator=fake).plan()

        assert (project_dir / "project.json").read_text(encoding="utf-8") == after_concurrent_commit[0]
        assert not list((project_dir / "source").glob("episode_*.txt"))

    async def test_truncation_halves_prompt_and_commit_limit_within_one_window(self, tmp_path, caplog):
        from lib.backends.text_backends.base import TextOutputTruncatedError

        marker = "合成无效锚点"
        invalid = _plan_response([{"title": "甲", "hook": "甲", "end_anchor": marker}])
        fake = FakeTextGenerator(
            invalid, TextOutputTruncatedError(provider="fake", model="fake-model"), _plan_response(_THREE_EPISODE_DRAFT)
        )
        fake.planning_output_budget = 800
        enqueued: list[bool] = []

        async def _enqueue() -> None:
            enqueued.append(True)

        result = await EpisodePlanner(_write_project(tmp_path), generator=fake).plan(on_more_to_plan=_enqueue)
        prompts = [request.prompt for request in fake.requests]
        assert len(prompts) == 3
        assert "本批最多规划 2 集" in prompts[1]
        assert marker in prompts[1]
        assert "本批最多规划 1 集" in prompts[2]
        assert marker not in prompts[2]
        assert [episode.title for episode in result.episodes] == ["甲"]
        assert result.cursor["offset"] == _end_of(ANCHOR_EP1)
        assert enqueued == [True]
        assert marker not in caplog.text

    async def test_plan_screenplay_respects_author_divisions(self, tmp_path: Path):
        """screenplay：mock 返回尊重作者分集的规划 → 账本落作者的边界 / 标题 / 钩子 / 大纲。"""
        project_dir = _write_project(tmp_path, content_mode="drama", source_kinds=("screenplay",))
        fake = _fake_generator(
            [
                _plan_response(
                    [
                        {
                            "title": "山村少年",
                            "hook": "古玉剑诀来历成谜",
                            "end_anchor": ANCHOR_EP1,
                            "story_beats": ["山村习武", "后山得玉"],
                            "next_episode_teaser": "下集李恒下山",
                        },
                        {
                            "title": "下山",
                            "hook": "少女为何被追杀",
                            "end_anchor": ANCHOR_EP2,
                            "story_beats": ["辞别师父", "城门遇袭"],
                            "next_episode_teaser": "下集风波将起",
                        },
                    ]
                )
            ]
        )

        await EpisodePlanner(project_dir, generator=fake).plan()

        eps = _load_project(project_dir)["episodes"]
        assert [e["title"] for e in eps] == ["山村少年", "下山"]
        assert eps[0]["hook"] == "古玉剑诀来历成谜"
        assert eps[0]["outline"] == {"story_beats": ["山村习武", "后山得玉"], "next_episode_teaser": "下集李恒下山"}

    @pytest.mark.parametrize("cursor", ["novel.txt", "missing.txt"])
    async def test_unreadable_cursor_or_next_file_blocks_planning(self, tmp_path: Path, cursor: str):
        project_dir = _write_project(
            tmp_path,
            whole_source=("novel.txt", "missing.txt", "later.txt"),
            extra={"split_position": {"source_file": f"source/{cursor}", "offset": len(SOURCE)}},
        )
        (project_dir / "source/later.txt").write_text(SOURCE, encoding="utf-8")
        fake = _fake_generator([_plan_response(_THREE_EPISODE_DRAFT)])

        with pytest.raises(EpisodeSourceError) as error:
            await EpisodePlanner(project_dir, generator=fake).plan()

        assert error.value.code == "whole_source_unavailable"
        assert not fake.requests

    async def test_each_whole_source_file_is_planned_by_its_own_source_kind(self, tmp_path: Path):
        """剧情演绎里小说文件与剧本文件各按自己的类型规划，一个窗口只取一个文件的原文。"""
        source2 = "第一场 夜 山门\n李恒：师父，我走了。\n"
        project_dir = _write_project(
            tmp_path,
            content_mode="drama",
            whole_source=("novel.txt", "novel2.txt"),
            source_kinds=("novel", "screenplay"),
        )
        (project_dir / "source" / "novel2.txt").write_text(source2, encoding="utf-8")
        fake = _fake_generator(
            [
                _plan_response([{"title": "甲", "hook": "甲", "end_anchor": "卷入漩涡之中。", "story_beats": ["甲"]}]),
                _plan_response([{"title": "乙", "hook": "乙", "end_anchor": "我走了。", "story_beats": ["乙"]}]),
            ]
        )
        planner = EpisodePlanner(project_dir, generator=fake)

        first = await planner.plan()
        second = await planner.plan()

        novel_prompt, screenplay_prompt = (request.prompt for request in fake.requests)
        assert "# 小说原文片段" in novel_prompt
        assert "李恒：师父" not in novel_prompt
        assert "# 剧本原文片段" in screenplay_prompt
        assert "卷入漩涡之中。" not in screenplay_prompt
        assert first.cursor == {"source_file": "source/novel.txt", "offset": len(SOURCE)}
        assert second.source_exhausted is True
        eps = _load_project(project_dir)["episodes"]
        assert [e["source_kind"] for e in eps] == ["novel", "screenplay"]

    @pytest.mark.parametrize(
        ("content_mode", "source_kind", "project_language", "output_language"),
        [
            ("narration", "novel", None, "源文语言"),
            ("drama", "novel", "vi", "vi"),
            ("drama", "screenplay", "en", "en"),
        ],
    )
    async def test_plan_prompt_locks_each_content_mode_and_source_kind(
        self, tmp_path: Path, content_mode: str, source_kind: str, project_language: str | None, output_language: str
    ):
        """规划请求传递项目语言、原文摘抄规则与每种创作类型的切分要求。"""
        project_dir = _write_project(
            tmp_path,
            content_mode=content_mode,
            source_kinds=(source_kind,),
            extra={"source_language": project_language} if project_language else None,
        )
        draft = {"title": "古玉藏诀", "hook": "剑诀来历成谜", "end_anchor": ANCHOR_EP1}
        if content_mode == "drama":
            draft |= {"story_beats": ["李恒获得古玉"], "next_episode_teaser": None}
        fake = _fake_generator([_plan_response([draft])])

        await EpisodePlanner(project_dir, generator=fake).plan()

        assert fake.requests[0].prompt == _expected_planning_prompt(
            _TARGET_VOLUME_UNSET_LINE,
            content_mode=content_mode,
            source_kind=source_kind,
            output_language=output_language,
        )
