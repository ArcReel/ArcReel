"""导演台 HTTP 契约，在真实项目和实际应用的鉴权、迁移门禁下验证。"""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from httpx2 import ASGITransport, AsyncClient

from lib.project.project_manager import ProjectManager, bind_project_manager
from server.app import app

pytestmark = pytest.mark.usefixtures("bound_db_factory")
URL = "/api/v1/projects/demo/episodes/1/shots/E1S01/director"
SCENE = json.loads((Path(__file__).parents[4] / "fixtures/director/two-person.json").read_bytes())


def make_project(pm: ProjectManager, name: str = "demo") -> None:
    pm.create_project(name, content_mode="narration")
    pm.create_project_metadata(
        name,
        "Demo",
        "Anime",
        "narration",
        aspect_ratio="16:9",
        extras={
            "generation_mode": "storyboard",
        },
    )
    pm.update_project(
        name,
        lambda p: p.update(
            characters={
                "林晚": {"description": "戴眼镜", "look_spec": {"height": 168}},
                "顾辰": {"description": "穿长衫", "derivatives": {"É": {"description": "短袖"}}},
            }
        ),
    )
    pm.save_script(
        name,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "segments": [
                {
                    "segment_id": "E1S01",
                    "novel_text": "他们相遇了。",
                    "duration_seconds": 6,
                    "characters_in_segment": ["林晚", "顾辰", "顾辰/E\u0301"],
                    "image_prompt": "两人在街头相遇",
                    "video_prompt": "两人交谈",
                    "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
                }
            ],
        },
        "episode_1.json",
    )


@asynccontextmanager
async def director_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[tuple[ProjectManager, AsyncClient]]:
    monkeypatch.setenv("AUTH_ENABLED", "0")
    monkeypatch.setenv("ARCREEL_DIRECTOR_ENABLED", "1")
    manager = ProjectManager(tmp_path / "projects")
    await asyncio.to_thread(make_project, manager)
    with bind_project_manager(manager):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield manager, client


def draft(state: dict, scene: dict = SCENE) -> dict:
    return {"expected_revision": state["revision"], "binding_token": state["binding_token"], "scene": scene}


async def save_first(client: AsyncClient) -> dict:
    response = await client.get(URL)
    assert response.status_code == 200, response.text
    saved = await client.put(URL + "/draft", json=draft(response.json()))
    assert saved.status_code == 200, saved.text
    return saved.json()


async def test_empty_read_then_atomic_concurrent_save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        root = pm.get_project_path("demo")
        script = root / "scripts/episode_1.json"
        before = script.read_bytes()
        initial = await client.get(URL)
        assert initial.status_code == 200, initial.text
        state = initial.json()
        assert state["scene"] is state["scene_digest"] is state["applied"] is None
        assert state["assets"] == ["林晚", "顾辰", "顾辰/É"]
        assert state["invalid_assets"] == []
        assert state["revision"] == 0
        assert state["aspect_ratio"] == "16:9"
        assert state["script_fingerprint"]
        assert (await client.get(URL + "/applied")).json() is None
        assert not (root / "director").exists()
        saved = await save_first(client)
        assert saved["revision"] == 1
        assert len(saved["scene_digest"]) == 64
        assert (root / "director/drafts/1/E1S01.json").is_file()
        updates = await asyncio.gather(
            *(
                client.put(URL + "/draft", json=draft(saved, {**SCENE, "objects": [actor]}))
                for actor in SCENE["objects"]
            )
        )
        assert sorted(r.status_code for r in updates) == [200, 409]
        winner = next(r.json() for r in updates if r.status_code == 200)
        assert winner["revision"] == 2
        assert (await client.get(URL)).json() == winner
        assert script.read_bytes() == before


async def test_binding_scope_and_recreated_shot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        saved = await save_first(client)
        await asyncio.to_thread(make_project, pm, "other")
        other = URL.replace("demo", "other")
        assert (await client.put(other + "/draft", json=draft(saved) | {"expected_revision": 0})).status_code == 409
        assert (await client.get(other)).json()["scene"] is None
        assert (await client.get(URL.replace("demo", "missing"))).status_code == 404
        assert (await client.get(URL.replace("E1S01", "E1S02"))).status_code == 404
        await asyncio.to_thread(pm.update_project, "demo", lambda p: p["episodes"][0].update(script_file="other.json"))
        assert (await client.put(URL + "/draft", json=draft(saved))).status_code == 409
        await asyncio.to_thread(
            pm.update_project, "demo", lambda p: p["episodes"][0].update(script_file="episode_1.json")
        )

        def recreate():
            script = pm.load_script("demo", "episode_1.json")
            pm.save_script("demo", {**script, "segments": []}, "episode_1.json", validate=False)
            pm.save_script("demo", script, "episode_1.json")

        await asyncio.to_thread(recreate)
        current = (await client.get(URL)).json()
        assert current["revision"] == 0
        assert current["scene"] is None
        assert current["binding_token"] != saved["binding_token"]
        assert (await client.put(URL + "/draft", json=draft(saved))).status_code == 409


async def test_round_trip_ledger_rebinding_invalidates_old_draft(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        saved = await save_first(client)
        entry = pm.load_project("demo")["episodes"][0]
        await asyncio.to_thread(pm.update_project_reconciling_episode_bindings, "demo", lambda p: p.update(episodes=[]))
        await asyncio.to_thread(
            pm.update_project_reconciling_episode_bindings, "demo", lambda p: p.update(episodes=[entry])
        )
        current = (await client.get(URL)).json()
        assert current["binding_token"] != saved["binding_token"]
        assert current["revision"] == 0
        assert current["scene"] is None


async def test_director_does_not_follow_redirected_storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        state = (await client.get(URL)).json()
        root = pm.get_project_path("demo")
        outside = tmp_path / "outside"
        outside.mkdir()
        (root / "director").symlink_to(outside, target_is_directory=True)
        assert (await client.put(URL + "/draft", json=draft(state))).status_code == 409
        assert not list(outside.iterdir())


@pytest.mark.parametrize(
    "changes", [{"generation_mode": "reference_video"}, {"grid_storyboard": True}, {"content_mode": "ad"}]
)
async def test_unsupported_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        await asyncio.to_thread(pm.update_project, "demo", lambda p: p.update(changes))
        assert (await client.get(URL)).status_code == 422


async def test_auth_validation_and_migration_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        monkeypatch.setenv("AUTH_ENABLED", "1")
        assert (await client.get(URL)).status_code == 401
        monkeypatch.setenv("AUTH_ENABLED", "0")
        state = (await client.get(URL)).json()
        for body in (draft(state) | {"path": "../x"}, draft(state, {**SCENE, "aspect_ratio": "9:16"})):
            assert (await client.put(URL + "/draft", json=body)).status_code == 422
        await asyncio.to_thread(pm.update_project, "demo", lambda p: p.update(schema_version=1))
        assert (await client.get(URL)).status_code == 200
        assert (await client.put(URL + "/draft", json=draft(state))).status_code == 409
        assert not (pm.get_project_path("demo") / "director").exists()
