"""Parity and ETag/304 tests for GET /api/v1/projects/{name}/asset-sheets/status."""

import json
import unicodedata

from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.project.asset_types import resolve_asset_key
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.dependencies import project_reads
from server.http.error_handlers import register_error_handlers
from server.routers.assets import asset_sheets as asset_sheets_router
from server.services.admission.asset_sheet_batch import collect_asset_sheet_statuses
from server.services.project.coalesce import RequestCoalescer
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import use_project_manager
from tests.integration.lib.episode_media_support import (
    register_produced_artifacts,
    write_artifact,
    write_registered_script,
)
from tests.integration.server.routers.projects_router_support import create_real_project


def test_resolve_asset_key_preserves_nfc_nfd_last_write_wins():
    nfc = unicodedata.normalize("NFC", "Café")
    nfd = unicodedata.normalize("NFD", "Café")
    assert nfc != nfd

    bucket = {nfc: {"id": 1}, "Hero": {"id": 2}, nfd: {"id": 3}, " Plain ": {"id": 4}}
    assert resolve_asset_key(bucket, nfc) == nfd
    assert resolve_asset_key(bucket, nfd) == nfd
    assert resolve_asset_key(bucket, "Hero") == "Hero"
    assert resolve_asset_key(bucket, " Plain ") == " Plain "
    assert resolve_asset_key(bucket, "Plain") is None
    assert resolve_asset_key(bucket, "Missing") is None


def test_collect_asset_sheet_statuses_parity_unicode_derivatives_and_missing_script(tmp_path):
    pm = ProjectManager(tmp_path)
    nfc = unicodedata.normalize("NFC", "Café")
    nfd = unicodedata.normalize("NFD", "Café")

    project_dir = create_real_project(
        pm,
        "parity",
        episodes=[
            {"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"},
            {"episode": 2, "title": "第二集", "script_file": "scripts/episode_2.json"},
        ],
        characters={
            nfd: {
                "description": "主角色",
                "character_sheet": f"characters/{nfd}.png",
                "derivatives": {
                    "礼服": {"description": "正装"},
                    "闲置装": {"description": "未出场"},
                },
            },
        },
    )
    pm.update_project("parity", lambda p: p.update(scenes={"咖啡馆": {"description": "场景"}}))
    write_artifact(project_dir, f"characters/{nfd}.png")
    write_artifact(project_dir, "storyboards/E1S01.png")
    write_registered_script(
        project_dir,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "drama",
            "scenes": [
                {
                    "scene_id": "E1S01",
                    "duration_seconds": 6,
                    "characters_in_scene": [f"{nfc}/礼服"],
                    "scenes": ["咖啡馆"],
                    "image_prompt": "p",
                    "video_prompt": "v",
                    "generated_assets": {"storyboard_image": "storyboards/E1S01.png"},
                }
            ],
        },
        episode=1,
        filename="episode_1.json",
    )
    write_registered_script(
        project_dir,
        {
            "episode": 2,
            "title": "第二集",
            "content_mode": "drama",
            "scenes": [
                {
                    "scene_id": "E2S01",
                    "duration_seconds": 6,
                    "speaker": f"  {nfc}  ",
                    "characters_in_scene": [],
                    "scenes": [],
                    "image_prompt": "p2",
                    "video_prompt": "v2",
                    "generated_assets": {},
                }
            ],
        },
        episode=2,
        filename="episode_2.json",
    )
    register_produced_artifacts(project_dir)

    _units, rows = collect_asset_sheet_statuses(
        pm,
        "parity",
        include_derivative_references=True,
        include_appearances=True,
    )
    by_uid = {row["unit_id"]: row for row in rows}

    owner_row = by_uid[f"character/{nfd}"]
    assert owner_row["appearances"] == [
        {"episode_id": 1, "shot_id": "E1S01", "storyboard": "storyboards/E1S01.png"},
        {"episode_id": 2, "shot_id": "E2S01", "storyboard": None},
    ]

    used_deriv = by_uid[f"character/{nfd}/礼服"]
    assert used_deriv["referenced"] is True
    assert used_deriv["appearances"] == [
        {"episode_id": 1, "shot_id": "E1S01", "storyboard": "storyboards/E1S01.png"},
    ]

    unused_deriv = by_uid[f"character/{nfd}/闲置装"]
    assert unused_deriv["referenced"] is False
    assert unused_deriv["appearances"] == []

    # Missing episode 2 script -> appearances becomes None, referenced stays True if seen in ep1 else None
    (project_dir / "scripts" / "episode_2.json").unlink()
    _units2, rows2 = collect_asset_sheet_statuses(
        pm,
        "parity",
        include_derivative_references=True,
        include_appearances=True,
    )
    by_uid2 = {row["unit_id"]: row for row in rows2}
    assert by_uid2[f"character/{nfd}"]["appearances"] is None
    assert by_uid2[f"character/{nfd}/礼服"]["referenced"] is True
    assert by_uid2[f"character/{nfd}/闲置装"]["referenced"] is None


async def test_asset_sheet_status_router_etag_304_and_invalidation(tmp_path, monkeypatch):
    pm = ProjectManager(tmp_path)
    project_dir = create_real_project(
        pm,
        "etag-demo",
        episodes=[{"episode": 1, "title": "E1", "script_file": "scripts/episode_1.json"}],
        characters={"阿岚": {"description": "主角"}},
    )
    write_registered_script(
        project_dir,
        {
            "episode": 1,
            "title": "E1",
            "content_mode": "drama",
            "scenes": [
                {
                    "scene_id": "E1S01",
                    "duration_seconds": 6,
                    "characters_in_scene": ["阿岚"],
                    "image_prompt": "p",
                    "video_prompt": "v",
                    "generated_assets": {},
                }
            ],
        },
    )
    register_produced_artifacts(project_dir)

    use_project_manager(monkeypatch, pm)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="u1", role="admin")
    app.dependency_overrides[project_reads] = lambda: RequestCoalescer()
    app.include_router(asset_sheets_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r1 = await client.get("/api/v1/projects/etag-demo/asset-sheets/status?include=appearances")
        assert r1.status_code == 200
        etag1 = r1.headers.get("etag")
        assert etag1 is not None
        assert r1.headers.get("cache-control") == "no-cache"

        r304 = await client.get(
            "/api/v1/projects/etag-demo/asset-sheets/status?include=appearances",
            headers={"If-None-Match": etag1},
        )
        assert r304.status_code == 304
        assert r304.content == b""

        # Mutate script -> appearances change -> ETag must change and return 200
        script_path = project_dir / "scripts" / "episode_1.json"
        doc = json.loads(script_path.read_text(encoding="utf-8"))
        doc["scenes"].append(
            {
                "scene_id": "E1S02",
                "duration_seconds": 6,
                "characters_in_scene": ["阿岚"],
                "image_prompt": "p2",
                "video_prompt": "v2",
                "generated_assets": {},
            }
        )
        script_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

        r2 = await client.get(
            "/api/v1/projects/etag-demo/asset-sheets/status?include=appearances",
            headers={"If-None-Match": etag1},
        )
        assert r2.status_code == 200
        assert r2.headers["etag"] != etag1
        assert len(r2.json()["assets"][0]["appearances"]) == 2
