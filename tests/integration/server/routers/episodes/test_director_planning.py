import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from lib.backends.text_backends.base import TextGenerationResult
from lib.backends.text_generator import TextGenerator
from lib.infra.api_errors import UnprocessableError
from server.app import app
from server.http.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, get_current_user
from server.services.director.planning import propose_director_scene
from server.services.director.scenes import SaveDraft, Shot, read_state, save_draft
from tests.integration.server.routers.episodes.test_director import SCENE, URL, director_client, draft
from tests.integration.server.services.director.test_compositions import apply

pytestmark = pytest.mark.usefixtures("bound_db_factory")
SHOT = Shot("demo", 1, "E1S01")


@pytest.fixture
async def planning(tmp_path, monkeypatch):
    create = AsyncMock()
    monkeypatch.setattr(TextGenerator, "create", create)
    async with director_client(tmp_path, monkeypatch) as (_, client):
        state = await asyncio.to_thread(read_state, SHOT)
        yield (
            client,
            create,
            {
                "binding_token": state.binding_token,
                "expected_revision": state.revision,
                "expected_script_fingerprint": state.script_fingerprint,
                "confirmed": True,
                "include_previous": False,
            },
        )


async def test_mcp_web_templates_are_identical_read_only_and_free(planning):
    client, create, _ = planning
    response = await client.post(URL + "/propose", json={"template": "trio"})
    assert response.status_code == 200, response.text
    result = await asyncio.to_thread(propose_director_scene, "demo", 1, "E1S01", template="trio")
    assert result.model_dump(mode="json") == response.json()
    assert result.scene.objects[-1].asset.name == "顾辰/É"
    with pytest.raises(UnprocessableError):
        await asyncio.to_thread(propose_director_scene, "demo", 1, "E1S01", template="text")
    for body in ({"template": "text"}, {"template": "single", "confirmed": True}):
        assert (await client.post(URL + "/propose", json=body)).status_code == 422
    assert (await asyncio.to_thread(read_state, SHOT)).scene is None
    create.assert_not_called()


async def test_manual_continuity_does_not_save_or_charge(planning):
    client, create, _ = planning
    scene = {**SCENE, "objects": [{**SCENE["objects"][0], "position": [0, 0, 8]}]}
    response = await client.post(URL + "/continuity", json={"scene": scene})
    assert response.status_code == 200, response.text
    assert response.json()["warnings"] == [{"code": "out_of_frame", "subjects": ["林晚"]}]
    assert (await asyncio.to_thread(read_state, SHOT)).scene is None
    create.assert_not_called()


async def test_confirmation_and_version_required_before_text(planning, monkeypatch):
    client, create, body = planning
    for invalid in (False, 1, "true", None):
        response = await client.post(URL + "/propose/text", json=body | {"confirmed": invalid})
        assert response.status_code == 422
    for override in ({"expected_revision": 4}, {"expected_script_fingerprint": "changed"}, {"binding_token": "other"}):
        assert (await client.post(URL + "/propose/text", json=body | override)).status_code == 409
    monkeypatch.setenv("ARCREEL_DIRECTOR_ENABLED", "0")
    assert (await client.post(URL + "/propose/text", json=body)).status_code == 403
    create.assert_not_called()


async def test_embedded_agent_cannot_approve_text(planning, monkeypatch):
    client, create, body = planning
    monkeypatch.setitem(
        app.dependency_overrides,
        get_current_user,
        lambda: CurrentUserInfo(id="default", sub=EMBEDDED_AGENT_SUB, role="admin"),
    )
    assert (await client.post(URL + "/propose/text", json=body)).status_code == 403
    create.assert_not_called()


async def test_previous_uses_applied_camera_not_draft_and_requires_opt_in_to_send(tmp_path, monkeypatch):
    create = AsyncMock()
    monkeypatch.setattr(TextGenerator, "create", create)
    create.return_value.generate.return_value = TextGenerationResult(
        text=json.dumps(SCENE), provider="stub", model="fake"
    )
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        script = await asyncio.to_thread(pm.load_script, "demo", "episode_1.json")
        script["segments"].append({**script["segments"][0], "segment_id": "E1S02", "generated_assets": {}})
        await asyncio.to_thread(pm.save_script, "demo", script, "episode_1.json")
        initial = (await client.get(URL)).json()
        other_camera = {**SCENE["cameras"][0], "id": "opposite", "position": [0, 1.5, -4]}
        scene = {**SCENE, "cameras": [*SCENE["cameras"], other_camera]}
        saved = (await client.put(URL + "/draft", json=draft(initial, scene))).json()
        applied = await apply(client, saved, camera_id="opposite")
        assert applied.status_code == 200, applied.text
        assert (await client.put(URL + "/draft", json=draft(applied.json()))).status_code == 200
        next_url = URL.replace("E1S01", "E1S02")
        state = (await client.get(next_url)).json()
        for include_previous in (False, True):
            response = await client.post(
                next_url + "/propose/text",
                json={
                    "binding_token": state["binding_token"],
                    "expected_revision": 0,
                    "expected_script_fingerprint": state["script_fingerprint"],
                    "confirmed": True,
                    "include_previous": include_previous,
                },
            )
            assert response.status_code == 200, response.text
            assert response.json()["compared_previous"]
            assert "axis_crossed" in {w["code"] for w in response.json()["warnings"]}
            prompt = create.return_value.generate.call_args.args[0].prompt
            assert ('"active_camera_id":"opposite"' in prompt) == include_previous


async def test_paid_result_after_concurrent_edit_is_compare_only(planning):
    client, create, body = planning

    async def generate(request, **kwargs):
        assert all(s in request.prompt for s in ("两人在街头相遇", "顾辰/É", "两人交谈", "6000"))
        assert "storyboards/scene" not in request.prompt
        await asyncio.to_thread(
            save_draft,
            SHOT,
            SaveDraft(binding_token=body["binding_token"], expected_revision=0, scene=SCENE),
        )
        proposed = {**SCENE, "objects": [SCENE["objects"][1]]}
        return TextGenerationResult(text=json.dumps(proposed), provider="stub", model="fake")

    create.return_value.generate.side_effect = generate
    response = await client.post(URL + "/propose/text", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["stale"]
    assert response.json()["revision"] == 0
    assert len(response.json()["scene"]["objects"]) == 1
    state = await asyncio.to_thread(read_state, SHOT)
    assert state.revision == 1
    assert len(state.scene.objects) == 2
    create.return_value.generate.assert_awaited_once()


async def test_invalid_model_response_is_discarded(planning):
    client, create, body = planning
    create.return_value.generate.return_value = TextGenerationResult(text="bad", provider="stub", model="fake")
    response = await client.post(URL + "/propose/text", json=body)
    assert response.status_code == 502
    assert (await asyncio.to_thread(read_state, SHOT)).revision == 0
