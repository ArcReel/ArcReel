"""导演台工具只读、免费提案与草稿写入的双宿主边界。"""

from pathlib import Path

import pytest
from sqlalchemy import func, select

from lib.db.models.api_call import ApiCall
from lib.db.models.task import Task
from lib.project.project_manager import ProjectManager
from server.agent_toolset.remote import remote_tool
from server.agent_toolset.toolset import AGENT_TOOLSET
from server.services.runtime import CallerContext, Services
from tests.integration.server.agent_tool_support import session_mcp_client
from tests.integration.server.routers.episodes.test_director import SCENE, URL, director_client, draft, make_project

pytestmark = pytest.mark.usefixtures("bound_db_factory")
SHOT = {"episode": 1, "resource_id": "E1S01"}


def _remote(pm: ProjectManager, name: str):
    declarations = {tool.name: tool for tool in AGENT_TOOLSET}
    assert name in declarations
    return remote_tool(
        declarations[name],
        projects=pm,
        services=Services.defaults(pm),
        caller=lambda: CallerContext(user_id="agent", source="mcp"),
    )


async def test_review_can_only_read_the_session_project(tmp_path: Path):
    pm = ProjectManager(tmp_path)
    make_project(pm)
    async with session_mcp_client(project_name="demo", data_root=pm.data_root, role="review") as session:
        result = await session.call_tool("get_director_scene", SHOT)
        assert not result.is_error, result.content
        state = result.structured_content["director_scene"]
        assert state["assets"] == ["林晚", "顾辰", "顾辰/É"]
        for name, args in (
            ("propose_director_scene", {"template": "dialogue"}),
            ("save_director_draft", draft(state)),
        ):
            denied = await session.call_tool(name, SHOT | args)
            assert denied.structured_content["problem"]["code"] == "tool_not_allowed_in_review_role"
    assert not (pm.get_project_path("demo") / "director").exists()


async def test_free_proposal_and_explicit_draft_save_leave_formal_outputs_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db_factory
):
    async with (
        director_client(tmp_path, monkeypatch) as (pm, web),
        session_mcp_client(project_name="demo", data_root=pm.data_root) as session,
    ):
        root = pm.get_project_path("demo")
        script = root / "scripts/episode_1.json"
        before = script.read_bytes()
        initial = (await web.get(URL)).json()
        proposed = await session.call_tool("propose_director_scene", SHOT | {"template": "dialogue"})
        assert not proposed.is_error, proposed.content
        proposal = proposed.structured_content["director_proposal"]
        scene = proposal["scene"]
        assert [obj["asset"]["name"] for obj in scene["objects"]] == ["林晚", "顾辰"]
        assert scene["aspect_ratio"] == initial["aspect_ratio"]
        assert not (root / "director").exists()

        save = _remote(pm, "save_director_draft")
        saved = await save.run({"project": "demo", **SHOT, **draft(proposal, scene)})
        assert not saved.is_error, saved.content
        state = (await web.get(URL)).json()
        assert saved.structured_content["director_scene"] == state
        assert state["revision"] == 1
        assert state["scene"] == scene
        assert state["applied"] is None
        assert script.read_bytes() == before
        async with db_factory() as db:
            assert await db.scalar(select(func.count()).select_from(Task)) == 0
            assert await db.scalar(select(func.count()).select_from(ApiCall)) == 0


async def test_web_and_remote_mcp_reject_the_same_invalid_saves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, web):
        state = (await web.get(URL)).json()
        target = {"project": "demo", **SHOT}
        save = _remote(pm, "save_director_draft")
        for body, status, code in (
            (draft(state, {**SCENE, "aspect_ratio": "9:16"}), 422, "director_image_invalid"),
            (draft(state) | {"expected_revision": 1}, 409, "director_conflict"),
            (draft(state) | {"binding_token": "stale"}, 409, "director_conflict"),
        ):
            response = await web.put(URL + "/draft", json=body)
            assert response.status_code == status
            result = await save.run(target | body)
            assert result.is_error
            problem = result.structured_content["problem"]
            assert problem["code"] == code
            assert problem["detail"] == response.json()["detail"]

        invalid = draft(state, {**SCENE, "active_camera_id": "unknown"})
        response = await web.put(URL + "/draft", json=invalid)
        assert response.status_code == 422
        result = await save.run(target | invalid)
        assert result.structured_content["problem"]["params"]["errors"][0]["msg"] == response.json()["detail"][0]["msg"]
        assert (await web.get(URL)).json() == state


async def test_session_save_cannot_overwrite_a_newer_web_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with (
        director_client(tmp_path, monkeypatch) as (pm, web),
        session_mcp_client(project_name="demo", data_root=pm.data_root) as session,
    ):
        initial = (await web.get(URL)).json()
        saved = await session.call_tool("save_director_draft", SHOT | draft(initial))
        assert not saved.is_error, saved.content
        state = saved.structured_content["director_scene"]
        assert state["revision"] == 1
        changed = await web.put(URL + "/draft", json=draft(state, {**SCENE, "objects": []}))
        assert changed.status_code == 200
        stale = await session.call_tool("save_director_draft", SHOT | draft(state))
        assert stale.structured_content["problem"]["code"] == "director_conflict"
        assert (await web.get(URL)).json() == changed.json()


async def test_tools_reject_unversioned_saves_paid_options_and_disabled_mutations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    async with director_client(tmp_path, monkeypatch) as (pm, web):
        state = (await web.get(URL)).json()
        target = {"project": "demo", **SHOT}
        save = _remote(pm, "save_director_draft")
        propose = _remote(pm, "propose_director_scene")
        for tool, args in (
            (save, {"scene": SCENE, "binding_token": state["binding_token"]}),
            (save, draft(state) | {"apply": True}),
            (propose, {"template": "model"}),
            (propose, {"template": "dialogue", "model": "paid"}),
        ):
            result = await tool.run(target | args)
            assert result.structured_content["problem"]["code"] == "invalid_request"
        monkeypatch.setenv("ARCREEL_DIRECTOR_ENABLED", "0")
        for tool, args in ((save, draft(state)), (propose, {"template": "dialogue"})):
            result = await tool.run(target | args)
            assert result.structured_content["problem"]["code"] == "director_disabled"
        read = await _remote(pm, "get_director_scene").run(target)
        assert read.structured_content["director_scene"]["enabled"] is False
        assert not (pm.get_project_path("demo") / "director").exists()
