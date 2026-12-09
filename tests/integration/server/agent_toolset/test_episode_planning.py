"""分集规划工具（plan_episodes / reset_episode_planning）经声明入口的 ``ToolOutcome``。

规划器经 handler 关键字参数注入替身以隔离 LLM 调用，重置走真实 ``ProjectManager`` 与磁盘文件；
请求校验与迁移阻断走两宿主共用的声明入口。
"""

from pathlib import Path
from typing import Any

import pytest
from mcp import types

from lib.config.resolver import ConfigResolver
from lib.db import async_session_factory
from lib.episode.episode_ledger import SOURCE_FINGERPRINTS_KEY, compute_source_fingerprints
from lib.episode.episode_planner import (
    EpisodePlanningError,
    EpisodePlanSummary,
    LedgerStats,
    PlanResult,
)
from lib.episode.episode_sources import discover_sources
from lib.episode.episode_target_volume import EpisodeTargetVolume
from lib.generation.generation_queue import GenerationQueue
from lib.project.project_manager import ProjectManager
from server.agent_toolset.episode_planning import PLAN_EPISODES, RESET_EPISODE_PLANNING
from server.agent_toolset.remote import remote_tool
from server.services.episodes.planning import PlanEpisodesResult, ResetEpisodePlanningResult
from server.services.project.workflow_planner import WorkflowPlanner
from server.services.runtime import CallerContext, Services, ToolOutcome
from server.text_generation import MAX_INSTRUCTIONS_LEN
from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool


def _fake_planner_cls(result: PlanResult | BaseException, captured: dict[str, Any] | None = None) -> Any:
    """EpisodePlanner 替身：create() 工厂 + plan() 返回预置结果或抛出预置异常。"""

    class _FakePlanner:
        @classmethod
        async def create(cls, project_path: Path) -> _FakePlanner:
            if captured is not None:
                captured["project_path"] = project_path
            return cls()

        async def plan(self, instructions: str | None = None, gap: tuple[str, int] | None = None) -> PlanResult:
            if captured is not None:
                captured["plan_instructions"] = instructions
            if isinstance(result, BaseException):
                raise result
            return result

    return _FakePlanner


def _episode(episode: int, title: str = "第一章", **overrides: Any) -> EpisodePlanSummary:
    fields: dict[str, Any] = {
        "episode": episode,
        "title": title,
        "hook": "悬念",
        "reading_units": 800,
        "ledger_status": "planned",
        "first_sentence": "首句。",
        "last_sentence": "尾句。",
    }
    fields.update(overrides)
    return EpisodePlanSummary(**fields)


@pytest.fixture(autouse=True)
def whole_source(request: pytest.FixtureRequest) -> None:
    """分集规划的准入要求整本源文：用到 ``fake_ctx`` 的用例都先放一份。"""
    if "fake_ctx" in request.fixturenames:
        ctx: ToolHarness = request.getfixturevalue("fake_ctx")
        _write_whole_source(ctx.project_path)
        _register_whole_source(ctx)


def _write_whole_source(project_path: Path) -> None:
    source = project_path / "source"
    source.mkdir(parents=True, exist_ok=True)
    (source / "novel.txt").write_text("第一章\n原文", encoding="utf-8")


def _register_whole_source(ctx: ToolHarness) -> None:
    ctx.pm.project_payload["whole_source_files"] = [{"source_file": "source/novel.txt"}]


def _seed_ledger(ctx: ToolHarness, *episodes: tuple[int, str]) -> None:
    """按播出顺序写入账本条目（集 ID, 标题）。"""

    ctx.pm.project_payload["episodes"] = [
        {"episode": num, "title": title, "source_origin": "whole_source"} for num, title in episodes
    ]


def _plan_value(outcome: ToolOutcome[Any]) -> PlanEpisodesResult:
    assert outcome.problem is None
    assert isinstance(outcome.value, PlanEpisodesResult)
    return outcome.value


async def test_plan_episodes_reports_each_planned_episode_for_boundary_review(fake_ctx: ToolHarness) -> None:
    captured: dict[str, Any] = {}
    result = PlanResult(
        episodes=[
            _episode(
                1,
                "古玉藏诀",
                hook="剑诀来历成谜",
                reading_units=812,
                first_sentence="第一章 山村少年。",
                last_sentence="玉中藏着剑诀。",
            ),
            _episode(
                2,
                "城门遇袭",
                hook="少女是谁",
                reading_units=903,
                first_sentence="第二章 下山。",
                last_sentence="城门口他撞见了被追杀的少女。",
            ),
        ],
        cursor={"source_file": "source/novel.txt", "offset": 1715},
    )
    _seed_ledger(fake_ctx, (1, "古玉藏诀"), (2, "城门遇袭"))

    value = _plan_value(
        await run_declared_tool(PLAN_EPISODES, fake_ctx, {}, planner_cls=_fake_planner_cls(result, captured))
    )

    for fragment in (
        "《古玉藏诀》（第 1 个，id=1）",
        "剑诀来历成谜",
        "812",
        "《城门遇袭》（第 2 个，id=2）",
        "首句：第一章 山村少年。",
        "尾句：城门口他撞见了被追杀的少女。",
    ):
        assert fragment in value.message
    assert [episode["title"] for episode in value.episodes] == ["古玉藏诀", "城门遇袭"]
    assert captured["project_path"] == fake_ctx.project_path
    assert captured["plan_instructions"] is None


@pytest.mark.parametrize(
    ("instructions", "forwarded"),
    [
        pytest.param("  按章节对齐切分  ", "按章节对齐切分", id="stripped"),
        pytest.param("   \n ", None, id="blank-is-absent"),
        pytest.param("章" * MAX_INSTRUCTIONS_LEN, "章" * MAX_INSTRUCTIONS_LEN, id="at-limit"),
    ],
)
async def test_plan_episodes_forwards_normalized_instructions_to_the_planner(
    fake_ctx: ToolHarness, instructions: str, forwarded: str | None
) -> None:
    captured: dict[str, Any] = {}
    planner = _fake_planner_cls(PlanResult(episodes=[_episode(1)], cursor=None), captured)

    _plan_value(await run_declared_tool(PLAN_EPISODES, fake_ctx, {"instructions": instructions}, planner_cls=planner))

    assert captured["plan_instructions"] == forwarded


@pytest.mark.parametrize(
    "instructions",
    [pytest.param(["按章切"], id="not-a-string"), pytest.param("章" * (MAX_INSTRUCTIONS_LEN + 1), id="too-long")],
)
async def test_plan_episodes_rejects_bad_instructions_before_planning(fake_ctx: ToolHarness, instructions: Any) -> None:
    captured: dict[str, Any] = {}
    planner = _fake_planner_cls(PlanResult(episodes=[], cursor=None), captured)

    outcome = await run_declared_tool(PLAN_EPISODES, fake_ctx, {"instructions": instructions}, planner_cls=planner)

    assert outcome.problem is not None
    assert outcome.problem.code == "invalid_request"
    assert outcome.problem.params is not None
    assert outcome.problem.params["errors"][0]["loc"][0] == "instructions"
    assert captured == {}


@pytest.mark.parametrize(
    ("raised", "code"),
    [
        pytest.param(EpisodePlanningError("校验耗尽"), "episode_planning_failed", id="planning-error"),
        pytest.param(ValueError("未找到可用的 text 供应商"), "episode_planning_failed", id="provider-error"),
        pytest.param(RuntimeError("HTTP 429"), "episode_planning_failed", id="model-error"),
    ],
)
async def test_plan_episodes_reports_planner_failures_without_blaming_the_request(
    fake_ctx: ToolHarness, raised: BaseException, code: str
) -> None:
    outcome = await run_declared_tool(PLAN_EPISODES, fake_ctx, {}, planner_cls=_fake_planner_cls(raised))

    assert outcome.problem is not None
    assert outcome.problem.code == code
    assert str(raised) in outcome.problem.detail


async def test_plan_episodes_reports_an_exhausted_source(fake_ctx: ToolHarness) -> None:
    result = PlanResult(episodes=[], cursor=None, source_exhausted=True)

    value = _plan_value(await run_declared_tool(PLAN_EPISODES, fake_ctx, {}, planner_cls=_fake_planner_cls(result)))

    assert value.source_exhausted is True
    assert "全部规划" in value.message


async def test_plan_episodes_attaches_global_volume_review_when_the_source_is_exhausted(
    fake_ctx: ToolHarness,
) -> None:
    volume = EpisodeTargetVolume(units=800, unit_noun="字", source="units")
    stats = LedgerStats(total_episodes=30, smallest=[(30, 57), (12, 640)], median_units=812, target_volume=volume)
    result = PlanResult(episodes=[], cursor=None, source_exhausted=True, ledger_stats=stats)
    _seed_ledger(fake_ctx, *((num, f"第{num}回") for num in range(1, 31)))

    value = _plan_value(await run_declared_tool(PLAN_EPISODES, fake_ctx, {}, planner_cls=_fake_planner_cls(result)))

    for fragment in (
        "累计总集数：30",
        "《第30回》（第 30 个，id=30）（约 57）",
        "《第12回》（第 12 个，id=12）（约 640）",
        "中位数：约 812",
        "目标体量设置：约 800",
        "有偏差须向用户明确说明",
    ):
        assert fragment in value.message
    assert "折算" not in value.message
    assert value.ledger_stats is not None
    assert value.ledger_stats["target_units"] == 800
    assert value.ledger_stats["target_units_source"] == "units"
    assert value.ledger_stats["target_seconds"] is None


async def test_plan_episodes_marks_a_target_volume_derived_from_duration(fake_ctx: ToolHarness) -> None:
    """折算而来的目标体量在核对材料里标明来源：主 Agent 不能把估算值当成用户给的硬指标。"""
    volume = EpisodeTargetVolume(units=450, unit_noun="字", source="duration", seconds=90, units_per_second=5.0)
    stats = LedgerStats(total_episodes=30, smallest=[], median_units=812, target_volume=volume)
    result = PlanResult(episodes=[], cursor=None, source_exhausted=True, ledger_stats=stats)

    value = _plan_value(await run_declared_tool(PLAN_EPISODES, fake_ctx, {}, planner_cls=_fake_planner_cls(result)))

    assert "目标体量设置：约 450（按单集目标时长 90 秒折算）" in value.message
    assert value.ledger_stats is not None
    assert value.ledger_stats["target_units"] == 450
    assert value.ledger_stats["target_units_source"] == "duration"
    assert value.ledger_stats["target_seconds"] == 90


async def test_plan_episodes_normal_batch_reports_only_the_running_total(fake_ctx: ToolHarness) -> None:
    result = PlanResult(
        episodes=[_episode(5, "第五集")],
        cursor={"source_file": "source/novel.txt", "offset": 4000},
        source_exhausted=False,
        total_planned=5,
        ledger_stats=None,
    )

    value = _plan_value(await run_declared_tool(PLAN_EPISODES, fake_ctx, {}, planner_cls=_fake_planner_cls(result)))

    assert "累计已规划 5 集。" in value.message
    assert "累计总集数" not in value.message
    assert "体量最小的几集" not in value.message


async def test_remote_plan_episodes_returns_the_generation_batch_handle(tmp_path: Path, db_factory) -> None:
    projects = ProjectManager(tmp_path / "projects")
    projects.create_project("demo", content_mode="narration")
    projects.create_project_metadata("demo", "Demo", "", "narration")
    _write_whole_source(projects.get_project_path("demo"))
    projects.update_project("demo", lambda p: p.update(whole_source_files=[{"source_file": "source/novel.txt"}]))
    queue = GenerationQueue(session_factory=db_factory, project_manager=projects)
    assert await queue.acquire_or_renew_worker_lease(name="default", owner_id="test-worker", ttl_seconds=60)
    services = Services(
        projects=projects,
        workflow_planner=WorkflowPlanner(projects),
        capabilities=ConfigResolver(async_session_factory),
        queue=queue,
    )
    tool = remote_tool(
        PLAN_EPISODES, projects=projects, services=services, caller=lambda: CallerContext(user_id="u1", source="mcp")
    )

    result = await tool.run({"project": "demo"})

    assert isinstance(result, types.CallToolResult)
    assert result.is_error is False
    assert result.structured_content is not None
    assert set(result.structured_content) == {"generation_batch"}
    handle = result.structured_content["generation_batch"]
    assert handle["done"] is False
    assert handle["poll_after_seconds"] is not None


def _reset_value(outcome: ToolOutcome[Any]) -> ResetEpisodePlanningResult:
    assert outcome.problem is None
    assert isinstance(outcome.value, ResetEpisodePlanningResult)
    return outcome.value


def _real_reset_harness(
    tmp_path: Path,
    *,
    episodes: list[tuple[int, str, str]],
    consumed: set[int] = frozenset(),
    modified_files: dict[int, str] | None = None,
) -> ToolHarness:
    """Create a real project with whole source, cut episodes, matching fingerprints, and episode files."""
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo", content_mode="narration")
    pm.create_project_metadata("demo", "Demo", "", "narration")
    project_path = pm.get_project_path("demo")
    novel_text = "".join(chunk for _, _, chunk in episodes)
    (project_path / "source" / "novel.txt").write_text(novel_text, encoding="utf-8")

    entries: list[dict[str, Any]] = []
    cursor = 0
    for ep_id, title, chunk in episodes:
        end = cursor + len(chunk)
        entries.append(
            {
                "episode": ep_id,
                "title": title,
                "script_file": f"scripts/episode_{ep_id}.json",
                "source_origin": "whole_source",
                "source_range": {"source_file": "source/novel.txt", "start": cursor, "end": end},
                "ledger_status": "consumed" if ep_id in consumed else "planned",
            }
        )
        file_content = (modified_files or {}).get(ep_id, chunk)
        (project_path / "source" / f"episode_{ep_id}.txt").write_text(file_content, encoding="utf-8")
        cursor = end

    pm.update_project(
        "demo",
        lambda project: project.update(
            whole_source_files=[{"source_file": "source/novel.txt"}],
            episodes=entries,
            episode_id_high_water=max((ep_id for ep_id, _, _ in episodes), default=0),
        ),
    )
    fingerprints = compute_source_fingerprints(discover_sources(project_path, pm.load_project("demo")))
    pm.update_project("demo", lambda project: project.update({SOURCE_FINGERPRINTS_KEY: fingerprints}))
    return ToolHarness("demo", pm.data_root, pm)


async def test_reset_episode_planning_full_reset_points_back_to_planning(tmp_path: Path) -> None:
    ctx = _real_reset_harness(
        tmp_path,
        episodes=[(1, "山门", "第一章。\n"), (2, "下山", "第二章。\n")],
        modified_files={2: "创作者手改过的第二集。\n"},
    )

    value = _reset_value(await run_declared_tool(RESET_EPISODE_PLANNING, ctx, {}))

    assert value.confirmation_required is False
    assert value.removed_episodes == [1, 2]
    assert value.deleted_files == ["source/episode_1.txt"]
    assert value.archived_files
    assert value.archived_files[0][0] == "source/episode_2.txt"
    assert "2 个切出集退回未规划" in value.message
    assert value.archived_files[0][1] in value.message
    assert "plan_episodes" in value.message
    assert ctx.pm.load_project("demo")["episodes"] == []


async def test_reset_episode_planning_asks_for_confirmation_before_touching_consumed_episodes(tmp_path: Path) -> None:
    ctx = _real_reset_harness(
        tmp_path,
        episodes=[(1, "山门", "第一章。\n"), (2, "下山", "第二章。\n"), (3, "城门", "第三章。\n")],
        consumed={1, 3},
    )

    value = _reset_value(await run_declared_tool(RESET_EPISODE_PLANNING, ctx, {}))

    assert value.confirmation_required is True
    assert value.consumed_episodes == [1, 3]
    assert "confirm_consumed" in value.message
    assert [e["episode"] for e in ctx.pm.load_project("demo")["episodes"]] == [1, 2, 3]


async def test_reset_episode_planning_forwards_the_confirmation(tmp_path: Path) -> None:
    ctx = _real_reset_harness(
        tmp_path,
        episodes=[(1, "山门", "第一章。\n")],
        consumed={1},
    )

    value = _reset_value(await run_declared_tool(RESET_EPISODE_PLANNING, ctx, {"confirm_consumed": True}))

    assert value.confirmation_required is False
    assert value.retired_episodes == [1]
    assert "产物与产物登记都保留" in value.message
    remaining = ctx.pm.load_project("demo")["episodes"]
    assert len(remaining) == 1
    assert remaining[0]["episode"] == 1
    assert remaining[0]["source_origin"] == "none"


async def test_reset_episode_planning_partial_reset_reports_the_new_starting_point(tmp_path: Path) -> None:
    ctx = _real_reset_harness(
        tmp_path,
        episodes=[(5, "山门", "第一章。\n"), (2, "下山", "第二章。\n"), (3, "城门", "第三章。\n")],
    )

    value = _reset_value(await run_declared_tool(RESET_EPISODE_PLANNING, ctx, {"episode_id": 2}))

    for fragment in ("部分重置", "从 《下山》（第 2 个，id=2） 起的 2 个切出集退回未规划", "不复用被清除的集 ID"):
        assert fragment in value.message
    assert "切出集已全部移出账本" not in value.message
    assert [e["episode"] for e in ctx.pm.load_project("demo")["episodes"]] == [5]


async def test_reset_episode_planning_reports_a_failed_partial_precheck(tmp_path: Path) -> None:
    ctx = _real_reset_harness(
        tmp_path,
        episodes=[(1, "山门", "第一章。\n"), (2, "下山", "第二章。\n"), (3, "城门", "第三章。\n")],
    )
    (ctx.project_path / "source" / "novel.txt").write_text("整本源文被改写过。", encoding="utf-8")

    outcome = await run_declared_tool(RESET_EPISODE_PLANNING, ctx, {"episode_id": 3})

    assert outcome.problem is not None
    assert outcome.problem.code == "episode_reset_failed"
    assert "source/novel.txt" in outcome.problem.detail
    assert [e["episode"] for e in ctx.pm.load_project("demo")["episodes"]] == [1, 2, 3]


@pytest.mark.parametrize(
    ("arguments", "field"),
    [
        pytest.param({"confirm_consumed": "true"}, "confirm_consumed", id="string-confirm"),
        pytest.param({"episode_id": 0}, "episode_id", id="zero"),
        pytest.param({"episode_id": -1}, "episode_id", id="negative"),
        pytest.param({"episode_id": "1"}, "episode_id", id="string"),
        pytest.param({"episode_id": True}, "episode_id", id="bool"),
        pytest.param({"from_episode": 2}, "from_episode", id="legacy-name"),
    ],
)
async def test_reset_episode_planning_rejects_bad_arguments_before_resetting(
    tmp_path: Path, arguments: dict[str, Any], field: str
) -> None:
    ctx = _real_reset_harness(tmp_path, episodes=[(1, "山门", "第一章。\n")])

    outcome = await run_declared_tool(RESET_EPISODE_PLANNING, ctx, arguments)

    assert outcome.problem is not None
    assert outcome.problem.code == "invalid_request"
    assert outcome.problem.params is not None
    assert outcome.problem.params["errors"][0]["loc"][0] == field
    assert [e["episode"] for e in ctx.pm.load_project("demo")["episodes"]] == [1]
