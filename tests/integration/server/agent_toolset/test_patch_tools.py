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
from server.agent_toolset.repair_channel import PATCH_EPISODE_META, PATCH_PROJECT, UPSERT_PROJECT_ASSETS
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


def _narration_project(tmp_path: Path) -> ProjectManager:
    pm = ProjectManager(str(tmp_path))
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.upsert_assets("demo", "characters", {"角色A": {"description": "主角"}})
    return pm


@pytest.fixture
def ctx(tmp_path: Path) -> ToolHarness:
    pm = _narration_project(tmp_path)
    pm.save_script("demo", _script(), "episode_1.json")
    return ToolHarness(project_name="demo", data_root=tmp_path, pm=pm)


@pytest.fixture
def ref_ctx(tmp_path: Path) -> ToolHarness:
    pm = _narration_project(tmp_path)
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
        ctx.pm.add_character("demo", "无名路人", "路过的行人")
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
        assert "重新生成" not in summary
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
        assert (
            _problem_code(
                await _patch(
                    ctx, _updates({"E1S01": {"duration_seconds": "unknown"}, "E1S02": {"image_prompt": "本应回滚"}})
                )
            )
            == "invalid_request"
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

        assert _problem_code(await _patch(ref_ctx, _updates({"E1U1": {"needs_replan": False}}))) == "invalid_request"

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
        outside = ctx.pm.get_project_path("demo") / "x.json"
        original = json.dumps(_script(), ensure_ascii=False)
        outside.write_text(original, encoding="utf-8")

        out = await run_declared_tool(
            PATCH_EPISODE_META,
            ctx,
            {"script": "../x.json", "field": "title", "value": "x"},
        )

        assert out.problem is not None
        assert out.problem.code == "invalid_request"
        assert outside.read_text(encoding="utf-8") == original


class TestPatchProject:
    async def test_save_style_description_preserves_reference(self, ctx: ToolHarness):
        ctx.pm.update_project("demo", lambda project: project.update(style_image="style_reference.png"))
        result = await run_declared_tool(PATCH_PROJECT, ctx, {"settings": {"style_description": "冷色，柔和侧光"}})
        assert result.problem is None
        saved = ctx.pm.load_project("demo")
        assert saved["style_description"] == "冷色，柔和侧光"
        assert saved["style_image"] == "style_reference.png"

    async def test_invalid_entry_rejected_even_when_project_already_invalid(self, ctx: ToolHarness) -> None:
        """「不更坏」error set diff 语义：项目本就脏（无关字段非法）时，upsert 引入的
        新错误（如新 entry 的 description 不是字符串）仍应被拒——单纯 `before_valid AND after.valid`
        判定会让新错误 piggyback 通过，error set diff 才能堵这条旁路。"""
        _make_project_invalid_outside_assets(ctx)
        out = await run_declared_tool(
            UPSERT_PROJECT_ASSETS,
            ctx,
            {"table": "scenes", "entries": {"空场景": {"description": 1}}},
        )
        assert out.problem is not None
        assert "空场景" not in ctx.pm.load_project("demo").get("scenes", {})

    async def test_normalized_name_collision_fails_loud(self, ctx: ToolHarness) -> None:
        """两个 raw key strip 后等价（如 "李白" 与 "  李白  "）→ fail-loud，避免后者
        silent overwrite 前者的 attrs；Agent 应明确感知 collision 并去重。"""
        out = await run_declared_tool(
            UPSERT_PROJECT_ASSETS,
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
            UPSERT_PROJECT_ASSETS,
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


async def test_offline_novel_to_grouped_script_batches(tmp_path, monkeypatch):
    from tests.fakes import use_text_generator

    async def offline(*args, **kwargs):
        pytest.fail("原文和脚本编辑不能调用模型")

    use_text_generator(monkeypatch, offline)
    pm = ProjectManager(tmp_path)
    pm.create_project("demo", content_mode="drama")
    pm.create_project_metadata("demo", "Demo", "", "drama")
    root = pm.get_project_path("demo")
    novel = "清晨，天亮了。" + "雨" * 24993 + "🌧夜" * 12500
    async with session_mcp_client(
        project_name="demo", data_root=tmp_path, permissions=SessionPermissions(prompt=allow_once)
    ) as agent:

        async def call(name, **fields):
            response = await agent.call_tool(name, fields)
            return json.loads([block.text for block in response.content if isinstance(block, types.TextContent)][-1])

        uploaded = await call("upload_source", filename="novel.txt", content=novel)
        assert (root / uploaded["source"]["path"]).read_text() == novel
        first = (await call("read_source_window", limit=20000))["source_window"]
        assert first["total_length"] == 50000
        assert first["text"] == novel[:20000]
        assert first["remaining_ranges"] == [{"source_file": "source/novel.txt", "start": 0, "end": 50000}]
        revision = first["revision"]
        second = (await call("read_source_window", revision=revision, offset=first["next_cursor"], limit=30000))[
            "source_window"
        ]
        assert second["text"] == novel[20000:]
        assert second.get("next_cursor") is None
        invalid = await call("cut_episodes", revision=revision, cuts=[{"end": 25000}, {"end": 25000}])
        assert "source_end_invalid" in str(invalid)
        assert not pm.load_project("demo")["episodes"]
        assert not (root / "source/episode_1.txt").exists()
        cut = await call(
            "cut_episodes", revision=revision, cuts=[{"end": 25000, "title": "晨"}, {"end": 45000, "title": "夜"}]
        )
        assert cut["source_cut"]["episode_ids"] == [1, 2]
        assert (root / "source/episode_1.txt").read_text() == novel[:25000]
        assert (root / "source/episode_2.txt").read_text() == novel[25000:45000]
        assert "source_cut_conflict" in str(await call("cut_episodes", revision=revision, cuts=[{"end": 50000}]))
        tail = (await call("read_source_window"))["source_window"]
        assert tail["offset"] == 45000
        assert tail["text"] == novel[45000:]
        assert (await call("cut_episodes", revision=tail["revision"], cuts=[{"end": 50000}]))["source_cut"][
            "source_exhausted"
        ]
        assert (root / "source/episode_3.txt").read_text() == novel[45000:]

        script = "episode_1.json"

        async def patch(op, **args):
            return (await call("patch_episode_script", script=script, operations=[op], **args))["script_patch"]

        shot = {"characters_in_scene": [], "image_prompt": "清晨", "video_prompt": "拉远"}
        append = {
            "op": "append",
            "items": [
                {**shot, "source_text": "破晓", "source_anchor": {"start": 0, "end": 7}},
                {**shot, "source_text": "雨"},
            ],
        }
        wrong = await patch({"op": "append", "items": [{"text": "错误模式"}]}, base_revision=0)
        assert not wrong["success"]
        assert not (root / "scripts" / script).exists()
        first_batch = await patch(append)
        assert first_batch["before_revision"] == 0
        assert first_batch["affected_ids"] == ["E1S01", "E1S02"]
        for args in ({}, {"base_revision": 0}):
            failed = await patch(append, **args)
            assert "get_episode_script" in failed["problems"][0]["action"]
        bad = await call("patch_episode_script", script=script, operations=[append], base_revision="a" * 64)
        assert "get_episode_script" in str(bad)
        assert "整数" in str(bad)
        second_batch = await patch(append, base_revision=first_batch["revision"])
        assert second_batch["affected_ids"] == ["E1S03", "E1S04"]
        stale = await patch(append, base_revision=first_batch["revision"])
        assert stale["problems"][0]["code"] == "revision_conflict"
        assert "get_episode_script" in stale["problems"][0]["action"]
        saved = (await call("get_episode_script", script=script, history=True))["episode_script"]
        assert pm.load_script("demo", script)["scenes"][0]["source_anchor"] == {"start": 0, "end": 7}
        second = await patch({"op": "undo", "revision": 2}, base_revision=saved["revision"])
        assert second["success"]
        assert len(pm.load_script("demo", script)["scenes"]) == 2
        undone = await patch({"op": "undo", "revision": 1}, base_revision=second["revision"])
        assert undone["success"]
        assert pm.load_script("demo", script)["scenes"] == []
        assert pm.load_project("demo")["episodes"][0]["item_id_high_water"] == 4
        next_batch = await patch(append, base_revision=undone["revision"])
        assert next_batch["affected_ids"] == ["E1S05", "E1S06"]
        replacement = await patch({"op": "replace", "items": [shot]}, base_revision=next_batch["revision"])
        assert replacement["success"]
        assert [row["scene_id"] for row in pm.load_script("demo", script)["scenes"]] == ["E1S07"]


async def test_rejects_unregistered_assets_without_changing_project_or_script(ctx):
    before = (ctx.project_path / "project.json").read_bytes()
    script = _load(ctx)
    result = _rejected(
        await _patch(
            ctx,
            [
                {
                    "op": "append",
                    "items": [
                        {
                            **_segment("ignored"),
                            "characters_in_segment": ["角色A/夜装", "角色B"],
                            "scenes": ["小屋"],
                            "props": ["钟"],
                            "video_prompt": '@[街道] <say who="访客">你好</say>',
                        }
                    ],
                },
                {"op": "append", "items": [_segment("later")]},
            ],
        )
    )
    problem = result.problems[0]
    assert problem.code == "references_invalid"
    assert problem.operation_index == 0
    assert all(
        name in problem.action
        for name in ["角色A/夜装", "角色B", "小屋", "钟", "访客", "街道", "upsert_project_assets", "完整描述"]
    )
    assert (ctx.project_path / "project.json").read_bytes() == before
    assert _load(ctx) == script


async def test_competing_first_appends_create_one_reference_script(tmp_path):
    from lib.episode.episode_management import create_episode

    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "", "narration", extras={"generation_mode": "reference_video"})
    create_episode(pm, "demo")
    ctx = ToolHarness(project_name="demo", data_root=tmp_path, pm=pm)

    async def append(text):
        outcome = await run_declared_tool(
            PATCH_EPISODE_SCRIPT,
            ctx,
            {
                "script": "episode_1.json",
                "base_revision": 0,
                "operations": [{"op": "append", "items": [{"text": text}]}],
            },
        )
        assert outcome.value, outcome.problem
        return outcome.value

    results = await asyncio.gather(append("白天"), append("夜晚"))
    assert sum(result.success for result in results) == 1
    assert [p.code for result in results for p in result.problems] == ["revision_conflict"]
    saved = _load(ctx)
    assert script_revision(saved) == 1
    assert [unit["unit_id"] for unit in saved["video_units"]] == ["E1U1"]
    assert saved["video_units"][0]["text"] == ("白天" if results[0].success else "夜晚")


async def test_asset_upsert_and_rename_respect_migration_repair_boundary(ctx):
    from lib.project.project_migration_failure import MIGRATION_FAILURE_CODE, record_migration_failure
    from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION

    entries = {"角色A": {"derivatives": {"雨夜": {"description": "披雨衣"}}}}
    saved = await run_declared_tool("upsert_project_assets", ctx, {"table": "characters", "entries": entries})
    assert saved.problem is None
    assert ctx.pm.load_project("demo")["characters"]["角色A"]["description"] == "主角"
    rename = {"character_name": "角色A", "old_name": "雨夜", "new_name": "雨天"}
    renamed = await run_declared_tool("rename_asset", ctx, rename)
    assert renamed.problem is None
    status = await run_declared_tool(
        "get_asset_sheet_status", ctx, {"character_name": "角色A", "derivatives_only": True}
    )
    assert status.value.summary.total == 1
    (row,) = status.value.assets
    assert (row["unit_id"], row["description"], row["status"]) == ("character/角色A/雨天", "披雨衣", "missing")

    record_migration_failure(
        ctx.project_path, ValueError("bad metadata"), schema_version=CURRENT_PROJECT_SCHEMA_VERSION
    )
    refused = await run_declared_tool("rename_asset", ctx, {**rename, "old_name": "雨天", "new_name": "暴雨"})
    assert refused.problem.code == MIGRATION_FAILURE_CODE
    repaired = await run_declared_tool(
        "rename_asset", ctx, {"table": "characters", "old_name": "角色A", "new_name": "小林"}
    )
    assert repaired.problem is None
    assert "雨天" in ctx.pm.load_project("demo")["characters"]["小林"]["derivatives"]


async def test_episode_deletion_requires_a_fresh_impact_revision(ctx):
    created = await run_declared_tool("manage_episode", ctx, {"action": "create", "title": "尾声"})
    episode = {"episode_id": created.value.episode_id}
    preview = await run_declared_tool("delete_episode", ctx, episode)
    assert preview.value.status == "confirmation_required"
    stale = await run_declared_tool("delete_episode", ctx, {**episode, "revision": "outdated"})
    assert stale.value.status == "confirmation_required"
    deleted = await run_declared_tool("delete_episode", ctx, {**episode, "revision": preview.value.impact["revision"]})
    assert deleted.value.status == "deleted"
    assert all(item["episode"] != episode["episode_id"] for item in ctx.pm.load_project("demo")["episodes"])


async def test_scene_view_management_through_declared_tools(ctx):
    entries = {
        "客厅": {"description": "白墙", "derivatives": {"窗边": {"description": "面朝大门"}}},
        "门厅": {"description": "从大门望向窗边"},
    }
    saved = await run_declared_tool("upsert_project_assets", ctx, {"table": "scenes", "entries": entries})
    assert saved.problem is None
    renamed = await run_declared_tool(
        "rename_asset", ctx, {"table": "scenes", "owner_name": "客厅", "old_name": "窗边", "new_name": "反打"}
    )
    assert renamed.problem is None
    assert (renamed.value.owner_name, renamed.value.new_name) == ("客厅", "反打")
    merged = await run_declared_tool(
        "merge_asset", ctx, {"table": "scenes", "source": "门厅", "target": "客厅", "as_derivative": True}
    )
    assert merged.value.derivative_created == "门厅"
    status = await run_declared_tool(
        "get_asset_sheet_status", ctx, {"type": "scene", "asset_name": "客厅", "derivatives_only": True}
    )
    assert status.problem is None
    assert {row["unit_id"] for row in status.value.assets} == {"scene/客厅/反打", "scene/客厅/门厅"}
    assert all(row["scene_sheet"] == "" and "character_sheet" not in row for row in status.value.assets)
    for invalid in [{"type": "prop", "derivatives_only": True}, {"character_name": "角色A", "asset_name": "客厅"}]:
        assert (await run_declared_tool("get_asset_sheet_status", ctx, invalid)).problem
    target = {"asset_type": "scene", "name": "客厅", "derivative_name": "反打"}
    preview = await run_declared_tool("delete_asset", ctx, {**target, "dry_run": True})
    assert preview.value.asset_type == "scene"
    assert not preview.value.moved_to_trash
    deleted = await run_declared_tool("delete_asset", ctx, target)
    assert deleted.value.moved_to_trash
    assert deleted.value.asset_type == "scene"
    remaining = await run_declared_tool("get_asset_sheet_status", ctx, {"derivatives_only": True})
    assert [row["unit_id"] for row in remaining.value.assets] == ["scene/客厅/门厅"]


async def test_scene_view_tools_preview_list_and_edit_the_same_image(tmp_path, monkeypatch, bound_db_factory):
    from lib.generation.generation_queue import GenerationQueue
    from tests.integration.server.agent_tool_support import fake_caps_resolver
    from tests.integration.server.derivative_sheet_support import run_derivative_generation, seed_derivative_project

    pm, path = seed_derivative_project(
        tmp_path, asset_type="scene", owner="客厅", derivative="反打", description="从窗边看向门口"
    )
    await asyncio.to_thread(
        run_derivative_generation, pm, path, monkeypatch, asset_type="scene", owner="客厅", derivative="反打"
    )
    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    await queue.acquire_or_renew_worker_lease(name="default", owner_id="test", ttl_seconds=60)
    harness = ToolHarness(
        "demo",
        pm.data_root,
        pm,
        queue=queue,
        config_resolver=fake_caps_resolver(),
        caller=CallerContext(user_id="default", source="mcp"),
    )
    preview = await run_declared_tool(
        "get_prompt_preview", harness, {"target_type": "scene_derivative", "target_id": "客厅/反打"}
    )
    assert preview.problem is None
    assert "从窗边看向门口" in preview.value.prompts["asset_sheet"].text
    history = await run_declared_tool(
        "list_resource_versions", harness, {"resource_type": "scene_derivative", "resource_id": "客厅/反打"}
    )
    assert history.problem is None
    assert [row.version for row in history.value.versions] == [1]
    edit = await run_declared_tool(
        "submit_generation",
        harness,
        {
            "target": "image_edits",
            "resource_type": "scene_derivative",
            "edits": [{"id": "客厅/反打", "instruction": "打开壁灯"}],
        },
    )
    assert edit.problem is None
    [task] = (await queue.list_tasks(project_name="demo"))["items"]
    assert (task["task_type"], task["resource_id"]) == ("image_edit", "客厅/反打")
    stored = await queue.get_task(task["task_id"])
    assert stored
    assert stored["payload"]["resource_type"] == "scene_derivative"


async def test_shot_references_are_explicit_and_checked_atomically(ctx):
    async def change(shot, reference):
        return await _patch(ctx, _updates({shot: {"shot_reference": reference}}))

    first = {"episode": 1, "shot_id": "E1S01"}
    assert _rejected(await change("E1S01", "previous")).problems[0].code == "shot_reference_no_previous"
    assert _rejected(await change("E1S01", first)).problems[0].code == "shot_reference_cycle"
    saved = await change("E1S02", "previous")
    assert saved.value
    assert saved.value.regeneration_required_ids == ("E1S02",)
    assert _load(ctx)["segments"][1]["shot_reference"] == first
    cycle = await change("E1S01", {"episode": 1, "shot_id": "E1S02"})
    assert _rejected(cycle).problems[0].code == "shot_reference_cycle"
    other = {"episode": 2, "shot_id": "E2S01"}
    assert _rejected(await change("E1S02", other)).problems[0].code == "shot_reference_missing"
    ctx.pm.save_script("demo", {**_script(), "episode": 2, "segments": [_segment("E2S01")]}, "episode_2.json")
    await change("E1S02", other)
    assert _load(ctx)["segments"][1]["shot_reference"] == other
    await change("E1S02", None)
    assert _load(ctx)["segments"][1].get("shot_reference") is None


@pytest.mark.parametrize(
    ("fixture", "kind", "item_id"), [("ctx", "segments", "E1S01"), ("ref_ctx", "video_units", "E1U1")]
)
async def test_patch_character_views_marks_only_the_edited_shot(request, fixture, kind, item_id):
    context = request.getfixturevalue(fixture)
    for selection in ({"角色A": ["side", "front"]}, {"角色A": ["back"]}, None):
        outcome = await _patch(context, _updates({item_id: {"reference_views": selection}}))
        assert outcome.value, outcome
        assert outcome.value.success, outcome
        assert outcome.value.regeneration_required_ids == (item_id,)
        assert _load(context)[kind][0].get("reference_views") == selection
    rejected = await _patch(context, _updates({item_id: {"reference_views": {"角色A": ["front", "side", "back"]}}}))
    assert not rejected.value or not rejected.value.success
    assert not _load(context)[kind][0].get("reference_views")
