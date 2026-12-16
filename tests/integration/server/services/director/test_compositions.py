"""导演台草稿、受管媒体、脚本与生成队列的集成边界。"""

import asyncio
import hashlib
import json
from io import BytesIO
from pathlib import Path

import pytest
from httpx2 import AsyncClient, Response
from PIL import Image

from lib.generation.generation_queue import get_generation_queue
from lib.material.project_media import get_unversioned_media_locator
from lib.project.data_validator import DataValidator
from lib.project.project_manager import ProjectManager, bind_project_manager
from lib.script.script_structure_validator import validate_script_structure
from server.agent_toolset.script_editing import PATCH_EPISODE_SCRIPT
from server.app import app
from server.http.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, get_current_user
from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool
from tests.integration.server.routers.episodes.test_director import SCENE, URL, director_client, draft, save_first

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def png(size=(320, 180), color="blue") -> bytes:
    stream = BytesIO()
    Image.new("RGB", size, color).save(stream, "PNG")
    return stream.getvalue()


async def apply(client: AsyncClient, state: dict, image: bytes | None = None, **changes: str) -> Response:
    fields = {
        "binding_token": state["binding_token"],
        "expected_revision": str(state["revision"]),
        "expected_script_fingerprint": state["script_fingerprint"],
        "scene_digest": state["scene_digest"],
        "camera_id": "wide",
        **changes,
    }
    return await client.post(
        URL + "/apply", data=fields, files={"image": ("scene.png", png() if image is None else image, "image/png")}
    )


async def test_preview_apply_snapshot_idempotency_and_read_only_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        root = pm.get_project_path("demo")
        before = pm.load_project("demo")["characters"]
        original = pm.load_script("demo", "episode_1.json")["segments"][0]
        state = await save_first(client)
        preview = await client.post(
            URL + "/preview",
            json={
                "binding_token": state["binding_token"],
                "expected_revision": 1,
                "camera_id": "wide",
            },
        )
        assert preview.status_code == 200, preview.text
        assert preview.json()["reference_count"] == 1
        assert preview.json()["warnings"]
        assert not (root / "director/snapshots").exists()
        response = await apply(client, state)
        assert response.status_code == 200, response.text
        applied = response.json()
        ref = applied["applied"]
        digest = hashlib.sha256(png()).hexdigest()
        assert ref == {
            "schema_version": 1,
            "scene_digest": state["scene_digest"],
            "image_digest": digest,
            "camera_id": "wide",
            "aspect_ratio": "16:9",
            "mapping": [
                {"object_id": "a", "name": "林晚", "proxy": "blue"},
                {"object_id": "b", "name": "顾辰", "proxy": "orange"},
            ],
        }
        script = pm.load_script("demo", "episode_1.json")
        assert validate_script_structure(script).valid
        assert script["segments"][0] == {**original, "composition_ref": ref}
        assert pm.load_project("demo")["characters"] == before
        assert (await get_generation_queue().list_tasks(project_name="demo"))["total"] == 0
        locator = get_unversioned_media_locator(root, f"director/snapshots/{digest}.png")
        assert locator
        assert locator.digest == digest
        assert (root / "director/snapshots" / f"{ref['scene_digest']}.json").exists()
        assert (await apply(client, applied)).json() == applied
        changed = await client.put(URL + "/draft", json=draft(applied, {**state["scene"], "objects": []}))
        assert changed.json()["applied"] == ref
        assert changed.json()["scene_digest"] != ref["scene_digest"]
        snapshot = (await client.get(URL + "/applied")).json()
        assert snapshot["scene"] == state["scene"]
        assert (await client.get(snapshot["image_url"])).content == png()
        monkeypatch.setenv("AUTH_ENABLED", "1")
        assert (await client.get(snapshot["image_url"])).status_code == 401
        monkeypatch.setenv("AUTH_ENABLED", "0")
        monkeypatch.setenv("ARCREEL_DIRECTOR_ENABLED", "0")
        disabled = (await client.get(URL)).json()
        assert disabled["applied"] == ref
        assert disabled["enabled"] is False
        assert (await client.put(URL + "/draft", json=draft(changed.json()))).status_code == 403
        assert (await apply(client, changed.json())).status_code == 403
        assert (
            await client.delete(URL + "/applied", headers={"If-Match": state["script_fingerprint"]})
        ).status_code == 409
        removed = (await client.delete(URL + "/applied", headers={"If-Match": applied["script_fingerprint"]})).json()
        assert removed["applied"] is None
        assert removed["scene"] == changed.json()["scene"]
        assert (
            await client.delete(URL + "/applied", headers={"If-Match": removed["script_fingerprint"]})
        ).json() == removed
        assert (await client.get(URL + "/applied")).json() is None
        assert (await client.get(snapshot["image_url"])).status_code == 404
        assert pm.load_script("demo", "episode_1.json")["segments"][0] == original
        assert (root / f"director/snapshots/{digest}.png").read_bytes() == png()


async def test_invalid_upload_and_stale_input_do_not_publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        state = await save_first(client)
        for image in (b"not png", png()[:-10], png((180, 320)), png() + b"junk"):
            assert (await apply(client, state, image)).status_code == 422
        assert (await apply(client, state, png((8208, 9)))).status_code == 413
        assert (await apply(client, state, bytes(10 * 1024 * 1024 + 1))).status_code == 413
        assert (await apply(client, state, path="x")).status_code == 422
        assert (await apply(client, state, camera_id="missing")).status_code == 422
        assert (await apply(client, state, scene_digest="a" * 64)).status_code == 409
        assert (await apply(client, state, expected_revision="0")).status_code == 409
        await asyncio.to_thread(pm.update_project, "demo", lambda p: p["characters"].pop("林晚"))
        assert (await client.get(URL)).json()["invalid_assets"] == ["林晚"]
        assert (await apply(client, state)).status_code == 422
        assert not (pm.get_project_path("demo") / "director/snapshots").exists()


async def test_legacy_drama_empty_shot_keeps_draft_after_first_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        await asyncio.to_thread(pm.update_project, "demo", lambda p: p.update(content_mode="drama"))
        script = pm.get_project_path("demo") / "scripts/episode_1.json"
        script.write_text(
            json.dumps(
                {
                    "episode": 1,
                    "title": "第一集",
                    "content_mode": "drama",
                    "scenes": [{"scene_id": "E1S01", "characters_in_scene": []}],
                }
            )
        )
        initial = (await client.get(URL)).json()
        state = (await client.put(URL + "/draft", json=draft(initial, {**SCENE, "objects": []}))).json()
        assert state["assets"] == []
        applied = await apply(client, state)
        assert applied.status_code == 200, applied.text
        assert applied.json()["applied"]["mapping"] == []
        assert (await client.get(URL)).json() == applied.json()


async def test_embedded_agent_cannot_publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (_, client):
        state = await save_first(client)
        monkeypatch.setitem(
            app.dependency_overrides, get_current_user, lambda: CurrentUserInfo(id="1", sub=EMBEDDED_AGENT_SUB)
        )
        assert (await apply(client, state)).status_code == 403
        assert (await client.get(URL)).json() == state


async def test_concurrent_script_and_inflight_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        state = await save_first(client)

        def edit():
            with pm.locked_script("demo", "episode_1.json") as script:
                script["segments"][0]["note"] = "其他窗口"

        await asyncio.to_thread(edit)
        assert (await apply(client, state)).status_code == 409
        current = (await client.get(URL)).json()
        assert current["revision"] == state["revision"]
        await get_generation_queue().enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            script_file="episode_1.json",
        )
        assert (await apply(client, current)).status_code == 409
        assert (await client.get(URL)).json()["applied"] is None


async def test_commit_failure_preserves_old_input(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        state = (await apply(client, await save_first(client))).json()
        root = pm.get_project_path("demo")
        before = (root / "scripts/episode_1.json").read_bytes()

        def fail(_path, _script):
            raise OSError("injected")

        image = png(color="red")
        with bind_project_manager(ProjectManager(pm.data_root, script_writer=fail)):
            assert (await apply(client, state, image)).status_code == 500
        assert (root / "scripts/episode_1.json").read_bytes() == before
        assert (await client.get(URL)).json() == state
        new_path = f"director/snapshots/{hashlib.sha256(image).hexdigest()}.png"
        assert get_unversioned_media_locator(root, new_path) is None
        assert not (root / new_path).exists()


async def test_generic_script_patch_cannot_forge_composition(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        state = (await apply(client, await save_first(client))).json()
        response = await client.post(
            "/api/v1/projects/demo/script-edits",
            json={
                "script": "episode_1.json",
                "expected_revision": state["script_fingerprint"],
                "operations": [{"op": "update", "id": "E1S01", "fields": {"composition_ref.image_digest": "1" * 64}}],
            },
        )
        assert response.status_code in {400, 409, 422}, response.text
        harness = ToolHarness(project_name="demo", data_root=tmp_path, pm=pm)
        for operation in (
            {"op": "update", "id": "E1S01", "fields": {"composition_ref.mapping": []}},
            {"op": "insert", "item": {"composition_ref": state["applied"]}},
            {"op": "split", "id": "E1S01", "parts": [{}, {"composition_ref": state["applied"]}]},
        ):
            result = await run_declared_tool(
                PATCH_EPISODE_SCRIPT,
                harness,
                {
                    "script": "episode_1.json",
                    "base_revision": state["script_fingerprint"],
                    "operations": [operation],
                },
            )
            assert result.value is not None
            assert result.value.problems[0].code == "operation_invalid"
        assert pm.load_script("demo", "episode_1.json")["segments"][0]["composition_ref"] == state["applied"]


async def test_snapshot_corruption_does_not_prevent_removal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        state = (await apply(client, await save_first(client))).json()
        snapshot = (await client.get(URL + "/applied")).json()
        root = pm.get_project_path("demo")
        ref = state["applied"]
        (root / f"director/snapshots/{ref['image_digest']}.png").write_bytes(png(color="red"))
        assert (await client.get(snapshot["image_url"])).status_code == 409
        path = root / f"director/snapshots/{ref['scene_digest']}.json"
        path.rename(root / "missing.json")
        assert (await client.get(URL + "/applied")).status_code == 404
        result = DataValidator(pm.projects_dir).validate_episode("demo", "episode_1.json")
        assert any(path.name in str(message.params) for message in result.error_messages)
        removed = await client.delete(URL + "/applied", headers={"If-Match": state["script_fingerprint"]})
        assert removed.status_code == 200
        assert removed.json()["applied"] is None
