"""端到端测试：剧本/项目 JSON 编辑工具（patch_episode_script / patch_project 等）。

用真实 ProjectManager 经声明的共享入口跑 handler → 编辑核心 → 写盘统一入口的完整路径，断言 handler 的
``ToolOutcome`` 与落盘结果（结构「不更坏」校验、upsert 校验真实生效），不 mock 私有方法。
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp import types

from lib.project.data_validator import DataValidator
from lib.project.project_manager import ProjectManager
from lib.script.script_batch_edit import script_revision
from server.agent_runtime.authorization import SessionPermissions
from server.agent_toolset.repair_channel import PATCH_EPISODE_META, PATCH_PROJECT
from server.agent_toolset.script_editing import PATCH_EPISODE_SCRIPT
from server.services.episodes.script_editing import ScriptPatchResult
from server.services.project.project_events import ProjectEventService
from server.services.runtime import CallerContext, ToolOutcome
from tests.integration.server.agent_tool_support import ToolHarness, allow_once, run_declared_tool, session_mcp_client
from tests.integration.server.routers.projects_router_support import build_projects_client

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _segment(segment_id: str, duration: int = 4) -> dict[str, Any]:
    return {
        "segment_id": segment_id,
        "duration_seconds": duration,
        "novel_text": "原文",
        "characters_in_segment": ["角色A"],
        "image_prompt": "场景描述",
        "video_prompt": "转身",
    }


def _script() -> dict[str, Any]:
    return {
        "episode": 1,
        "title": "标题",
        "content_mode": "narration",
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "第一章"},
        "segments": [_segment("E1S01"), _segment("E1S02")],
    }


def _unit(unit_id: str) -> dict[str, Any]:
    return {
        "unit_id": unit_id,
        "text": "推门进屋\n环视四周",
        "duration_seconds": 8,
    }


def _reference_script() -> dict[str, Any]:
    return {
        "episode": 1,
        "title": "标题",
        "content_mode": "narration",
        "generation_mode": "reference_video",
        "summary": "摘要",
        "novel": {"title": "小说", "chapter": "第一章"},
        "video_units": [_unit("E1U1"), _unit("E1U2")],
    }


def _register_default_character(pm: ProjectManager) -> None:
    pm.upsert_assets("demo", "characters", {"角色A": {"description": "主角"}})


@pytest.fixture
def ctx(tmp_path: Path) -> ToolHarness:
    pm = ProjectManager(str(tmp_path))
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    _register_default_character(pm)
    pm.save_script("demo", _script(), "episode_1.json")
    return ToolHarness(project_name="demo", data_root=tmp_path, pm=pm)


@pytest.fixture
def ref_ctx(tmp_path: Path) -> ToolHarness:
    pm = ProjectManager(str(tmp_path))
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    _register_default_character(pm)
    pm.update_project("demo", lambda project: project.update({"generation_mode": "reference_video"}))
    pm.save_script("demo", _reference_script(), "episode_1.json")
    return ToolHarness(project_name="demo", data_root=tmp_path, pm=pm)


def _load(ctx: ToolHarness) -> dict[str, Any]:
    return ctx.pm.load_script("demo", "episode_1.json")


def _make_project_invalid_outside_assets(ctx: ToolHarness) -> None:
    """让项目改前已有与资产无关的校验错误（style 类型非法）。"""
    ctx.pm.update_project("demo", lambda p: p.update({"style": 123}))
    assert not DataValidator(projects_dir=ctx.pm.projects_dir).validate_project("demo").valid


async def _patch(
    ctx: ToolHarness, operations: list[dict[str, Any]], *, script: str = "episode_1.json"
) -> ToolOutcome[ScriptPatchResult]:
    return await run_declared_tool(
        PATCH_EPISODE_SCRIPT,
        ctx,
        {"script": script, "base_revision": script_revision(_load(ctx)), "operations": operations},
    )


@pytest.mark.parametrize("media", [["broken"], {"storyboard_image": 42}])
async def test_remove_returns_preview_without_malformed_thumbnail(ctx, media):
    script = _load(ctx)
    script["segments"][1]["generated_assets"] = media
    path = ctx.pm.projects_dir / "demo" / "scripts" / "episode_1.json"
    path.write_text(json.dumps(script), encoding="utf-8")

    outcome = await _patch(ctx, [{"op": "remove", "id": "E1S02"}])
    assert outcome.value
    assert outcome.value.success
    assert outcome.value.preview
    assert outcome.value.preview.thumbnail is None


def _updates(edits: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """按条目 id 给出的字段修改，逐条展开成 update 操作。"""
    return [{"op": "update", "id": item_id, "fields": fields} for item_id, fields in edits.items()]


def _rejected(outcome: ToolOutcome[ScriptPatchResult]) -> ScriptPatchResult:
    assert outcome.problem is None, outcome.problem
    assert outcome.value is not None
    assert outcome.value.success is False
    return outcome.value


def _problem_code(outcome: ToolOutcome[ScriptPatchResult]) -> str:
    assert outcome.value is None
    assert outcome.problem is not None
    return outcome.problem.code


@pytest.mark.parametrize(
    ("caller", "origin"),
    [
        (CallerContext(user_id="a", source="session_mcp", session_id="s1"), {"kind": "agent", "session_id": "s1"}),
        (CallerContext(user_id="a", source="mcp"), {"kind": "mcp"}),
    ],
)
async def test_reference_edit_broadcasts_committed_shot_and_caller(ref_ctx, caller, origin):
    ref_ctx.caller = caller
    events = ProjectEventService(data_root=ref_ctx.data_root, poll_interval=30)
    await events.start()
    try:
        async with events.stream_events("demo") as stream:
            assert (await anext(stream))[0] == "snapshot"
            outcome = await _patch(ref_ctx, _updates({"E1U2": {"text": "转身走出房门"}}))
            assert outcome.value
            assert outcome.value.success
            async with asyncio.timeout(2):
                event = await anext(stream)
                while event == {"type": "_idle"}:
                    event = await anext(stream)
            assert isinstance(event, tuple)
            name, batch = event
            assert name == "changes"
            assert batch["origin"] == origin
            shot = next(c for c in batch["changes"] if c["entity_type"] == "reference_unit")
            assert shot["target"] == {
                "kind": "shot",
                "episode_id": 1,
                "shot_id": "E1U2",
                "version": outcome.value.revision,
            }
            assert shot["fields"] == ["text"]
    finally:
        await events.shutdown()


@pytest.mark.parametrize("web_first", [True, False])
async def test_concurrent_writers_share_shot_and_anchor_conflicts(ctx, monkeypatch, web_first):
    root = "/api/v1/projects/demo"
    filename = "episode_1.json"
    with build_projects_client(monkeypatch, ctx.pm) as web:
        async with session_mcp_client(
            project_name="demo", data_root=ctx.data_root, permissions=SessionPermissions(prompt=allow_once)
        ) as agent:

            async def call(name, arguments):
                response = await agent.call_tool(name, {"script": filename, **arguments})
                return json.loads([c.text for c in response.content if isinstance(c, types.TextContent)][-1])

            async def write(first, base, operations):
                if first == web_first:
                    response = web.post(
                        f"{root}/script-edits",
                        json={
                            "script": filename,
                            "expected_revision": base,
                            "operations": operations,
                        },
                    )
                    assert response.status_code in (200, 409), response.text
                    return response.json()
                return (await call("patch_episode_script", {"base_revision": base, "operations": operations}))[
                    "script_patch"
                ]

            def read():
                return web.get(f"{root}/scripts/{filename}").json()

            base = read()["revision"]
            assert (await call("get_episode_script", {}))["episode_script"]["revision"] == base
            a = _updates({"E1S01": {"novel_text": "甲"}})
            b = _updates({"E1S02": {"novel_text": "乙"}})
            first = await write(True, base, a)
            second = await write(False, base, b)
            assert first["success"]
            assert second["success"]
            assert [row["novel_text"] for row in read()["script"]["segments"]] == ["甲", "乙"]
            latest = await write(True, second["revision"], _updates({"E1S01": {"novel_text": "原文"}}))
            before = read()
            for stale, operations in [
                (base, a),
                (second["revision"], _updates({"E1S02": {"novel_text": "不可落盘"}}) + a),
            ]:
                result = await write(False, stale, operations)
                assert not result["success"]
                assert result["problems"][0]["code"] == "revision_conflict"
                assert result["revision"] == latest["revision"]
                assert result["changes"][-1]["changed_ids"] == ["E1S01"]
                assert read() == before
            undo = [{"op": "undo", "revision": second["revision"]}]
            undone = await write(False, second["revision"], undo)
            assert undone["success"]
            assert read()["script"]["segments"][0]["novel_text"] == "原文"
            assert read()["script"]["segments"][1]["novel_text"] != "乙"
            restore = [{"op": "restore", "revision": second["revision"]}]
            assert not (await write(True, latest["revision"], restore))["success"]
            restored = await write(True, undone["revision"], restore)
            assert restored["revision"] > undone["revision"]
            assert [row["novel_text"] for row in read()["script"]["segments"]] == ["甲", "乙"]
            history = (await call("get_episode_script", {"history": True}))["episode_script"]["history"]
            assert next(row for row in history if row["number"] == second["revision"])["was_restored"]
            assert {row["author"]["kind"] for row in history[-2:]} == {"creator", "arcreel_agent"}
            for anchor in ["E1S02", None]:
                insert = [{"op": "insert", "item": _segment("ignored"), **({"after_id": anchor} if anchor else {})}]
                base = read()["revision"]
                assert (await write(True, base, insert))["success"]
                assert not (await write(False, base, insert))["success"]
            assert [row["segment_id"] for row in read()["script"]["segments"]] == ["E1S04", "E1S01", "E1S02", "E1S03"]
            base = read()["revision"]
            move = [{"op": "move", "id": "E1S04", "after_id": "E1S02"}]
            assert (await write(False, base, move))["success"]
            for stale in [
                [{"op": "remove", "id": "E1S04"}],
                [{"op": "move", "id": "E1S01", "after_id": "E1S04"}],
                [{"op": "insert", "after_id": "E1S02", "item": _segment("ignored")}],
            ]:
                assert not (await write(True, base, stale))["success"]
            assert [s["segment_id"] for s in read()["script"]["segments"]] == ["E1S01", "E1S02", "E1S04", "E1S03"]


class TestPatchEpisodeScript:
    async def test_four_operation_union_commits_as_one_batch(self, ctx: ToolHarness) -> None:
        """内嵌信封：摘要在前，其后的 JSON 就是结构化结果，重新生成提示与 mention 警告同时出现在两处。"""
        revision = script_revision(_load(ctx))
        arguments = {
            "script": "episode_1.json",
            "base_revision": revision,
            "operations": [
                {"op": "update", "id": "E1S01", "fields": {"image_prompt": "@[无名路人]回头"}},
                {"op": "insert", "after_id": "E1S01", "item": _segment("ignored")},
                {"op": "split", "id": "E1S02", "parts": [_segment("a"), _segment("b")]},
                {"op": "remove", "id": "E1S03"},
            ],
        }

        async with session_mcp_client(
            project_name="demo", data_root=ctx.data_root, permissions=SessionPermissions(prompt=allow_once)
        ) as client:
            result = await client.call_tool("patch_episode_script", arguments)

        assert isinstance(result, types.CallToolResult)
        assert result.is_error is False
        summary, encoded = (block.text for block in result.content if isinstance(block, types.TextContent))
        patched = json.loads(encoded)["script_patch"]
        assert patched["before_revision"] == revision
        assert patched["revision"] != revision
        assert patched["regeneration_required_ids"] == ["E1S01"]
        assert patched["warnings"][0]["params"] == {"unit_id": "E1S01", "name": "无名路人"}
        assert "无名路人" in summary
        assert "重新生成" in summary
        saved = _load(ctx)["segments"]
        assert [segment["segment_id"] for segment in saved] == ["E1S01", "E1S02", "E1S04"]
        assert saved[0]["image_prompt"] == "@[无名路人]回头"

    async def test_regeneration_uses_committed_prompt_changes(self, ctx: ToolHarness) -> None:
        base = script_revision(_load(ctx))
        edits = _updates({"E1S01": {"video_prompt": "出门"}, "E1S02": {"image_prompt": "场景描述"}})
        edited = (await _patch(ctx, edits)).value
        assert edited
        assert edited.regeneration_required_ids == ("E1S01",)
        restored = (await _patch(ctx, [{"op": "restore", "revision": base}])).value
        assert restored
        assert restored.regeneration_required_ids == ("E1S01",)

    async def test_unknown_id_rolls_back_whole_batch(self, ctx: ToolHarness) -> None:
        """一批里含未命中 id → 整批零落盘（同批的合法编辑也回滚），错误定位到该 id。"""
        result = _rejected(
            await _patch(ctx, _updates({"E1S01": {"image_prompt": "本应回滚"}, "E9": {"duration_seconds": 5}}))
        )

        assert (result.problems[0].operation_index, result.problems[0].unit_id) == (1, "E9")
        assert _load(ctx)["segments"][0]["image_prompt"] == "场景描述"

    async def test_invalid_value_rolls_back_whole_batch(self, ctx: ToolHarness) -> None:
        """某条把合法剧本改非法（duration 非数字）→ 写盘统一入口挡下，整批不落盘。"""
        _rejected(
            await _patch(
                ctx, _updates({"E1S01": {"duration_seconds": "unknown"}, "E1S02": {"image_prompt": "本应回滚"}})
            )
        )
        saved = _load(ctx)["segments"]
        assert saved[0]["duration_seconds"] == 4
        assert saved[1]["image_prompt"] == "场景描述"

    async def test_rejects_path_in_script_arg(self, ctx: ToolHarness) -> None:
        assert (
            _problem_code(await _patch(ctx, _updates({"E1S01": {"duration_seconds": 5}}), script="../x.json"))
            == "invalid_request"
        )

    async def test_reference_replan_marker_cannot_be_patched_directly(self, ref_ctx: ToolHarness) -> None:
        script = _reference_script()
        script["video_units"][0]["needs_replan"] = True
        ref_ctx.pm.save_script("demo", script, "episode_1.json")

        _rejected(await _patch(ref_ctx, _updates({"E1U1": {"needs_replan": False}})))

        assert _load(ref_ctx)["video_units"][0]["needs_replan"] is True


class TestPatchEpisodeMeta:
    """patch_episode_meta：编辑剧本顶层 title，白名单兜底，写盘自动镜像到 project.json。"""

    async def test_shot_undo_rejects_title_only_revision_without_writing(self, ctx: ToolHarness) -> None:
        result = await run_declared_tool(
            PATCH_EPISODE_META, ctx, {"script": "episode_1.json", "field": "title", "value": "新标题"}
        )
        assert result.value
        before = _load(ctx)
        rejected = _rejected(await _patch(ctx, [{"op": "undo", "revision": script_revision(before)}]))
        assert rejected.problems[0].reason == "no_shot_changes"
        assert _load(ctx) == before

    async def test_rejects_path_in_script_arg(self, ctx: ToolHarness) -> None:
        out = await run_declared_tool(
            PATCH_EPISODE_META,
            ctx,
            {"script": "../x.json", "field": "title", "value": "x"},
        )
        assert out.problem is not None


class TestPatchProject:
    async def test_invalid_entry_rejected_even_when_project_already_invalid(self, ctx: ToolHarness) -> None:
        """「不更坏」error set diff 语义：项目本就脏（无关字段非法）时，upsert 引入的
        新错误（如新 entry 的 description 不是字符串）仍应被拒——单纯 `before_valid AND after.valid`
        判定会让新错误 piggyback 通过，error set diff 才能堵这条旁路。"""
        _make_project_invalid_outside_assets(ctx)
        out = await run_declared_tool(
            PATCH_PROJECT,
            ctx,
            {"table": "scenes", "entries": {"空场景": {"description": 1}}},
        )
        assert out.problem is not None
        assert "空场景" not in ctx.pm.load_project("demo").get("scenes", {})

    async def test_normalized_name_collision_fails_loud(self, ctx: ToolHarness) -> None:
        """两个 raw key strip 后等价（如 "李白" 与 "  李白  "）→ fail-loud，避免后者
        silent overwrite 前者的 attrs；Agent 应明确感知 collision 并去重。"""
        out = await run_declared_tool(
            PATCH_PROJECT,
            ctx,
            {
                "table": "characters",
                "entries": {
                    "李白": {"description": "白衣剑客"},
                    "  李白  ": {"description": "白衣剑客v2"},
                },
            },
        )
        assert out.problem is not None
        assert "李白" not in ctx.pm.load_project("demo").get("characters", {})

    @pytest.mark.parametrize(
        "derivatives",
        [
            {"战/袍": {"description": "变化"}},
            {"战袍": {"description": 1}},
            {"战袍": {"description": "变化", "character_sheet": "characters/x.png"}},
            {"战袍": "变化"},
            "不是表",
        ],
        ids=["illegal-name", "non-string-description", "system-field", "non-object-entry", "non-object-table"],
    )
    async def test_malformed_derivatives_rejected_and_not_written(self, ctx: ToolHarness, derivatives: object) -> None:
        out = await run_declared_tool(
            PATCH_PROJECT,
            ctx,
            {"table": "characters", "entries": {"李白": {"description": "白衣剑客", "derivatives": derivatives}}},
        )
        assert out.problem is not None
        assert "李白" not in ctx.pm.load_project("demo").get("characters", {})


async def test_episode_source_conflicts_across_web_and_mcp(ctx, monkeypatch):
    url = "/api/v1/projects/demo/episodes/1/source"
    with build_projects_client(monkeypatch, ctx.pm) as web:
        async with session_mcp_client(
            project_name="demo", data_root=ctx.data_root, permissions=SessionPermissions(prompt=allow_once)
        ) as agent:

            async def call(name, **fields):
                response = await agent.call_tool(name, {"episode_id": 1, **fields})
                return json.loads([c.text for c in response.content if isinstance(c, types.TextContent)][-1])

            base = web.get(url).json()["revision"]
            saved = web.put(url, json={"revision": base, "text": "春。夏。", "source_kind": "screenplay"}).json()
            read = (await call("get_episode_source"))["source"]
            assert read["source_kind"] == "screenplay"
            assert read["revision"] == saved["revision"]
            patch = [{"old_text": "春", "new_text": "秋"}]
            assert web.put(url, json={"revision": read["revision"], "text": "春。冬。"}).is_success
            rejected = await call("edit_source_text", revision=read["revision"], replacements=patch)
            assert "episode_source_conflict" in json.dumps(rejected)
            current = web.get(url).json()
            assert current["text"] == "春。冬。"
            await call("edit_source_text", revision=current["revision"], replacements=patch)
            assert web.put(url, json={"revision": current["revision"], "text": "旧稿"}).status_code == 409
            assert web.get(url).json()["text"] == "秋。冬。"
