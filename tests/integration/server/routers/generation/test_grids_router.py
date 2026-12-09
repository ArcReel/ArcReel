"""Integration tests for grids router against real ProjectManager, GridManager, and GenerationQueue."""

import asyncio
import json
import threading
import traceback
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from PIL import Image

from lib.artifacts.artifact_activation import ArtifactCurrencyResolver, register_current_resource_artifact
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactStatus
from lib.artifacts.version_manager import VersionManager
from lib.config.resolver import ImageBucketCapabilityError
from lib.generation.generation_queue import GenerationQueue
from lib.i18n import _ as i18n_message
from lib.project.project_change_hints import get_project_change_source
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import grids
from server.routers.projects import versions as versions_router
from server.services.currency.upload_finalize import UPLOAD_VERSION_SOURCE
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import image_bytes
from tests.fakes import use_generation_queue, use_image_admission_context, use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _narration_script(count: int = 4) -> dict[str, Any]:
    return {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": f"E1S{i:02d}",
                "episode": 1,
                "segment_break": False,
                "duration_seconds": 4,
                "novel_text": "text",
                "characters_in_segment": [],
                "scenes": [],
                "props": [],
                "image_prompt": {
                    "scene": f"scene{i}",
                    "composition": {"shot_type": "medium", "lighting": "natural", "ambiance": "calm"},
                },
                "video_prompt": {
                    "action": f"action{i}",
                    "camera_motion": "static",
                    "ambiance_audio": "quiet",
                    "dialogue": [],
                },
                "generated_assets": {"storyboard_image": None, "video_clip": None, "status": "pending"},
            }
            for i in range(1, count + 1)
        ],
    }


def _png_bytes(size: tuple[int, int] = (64, 64), color: tuple[int, int, int] = (1, 2, 3)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _jpeg_bytes(size: tuple[int, int] = (64, 64), color: tuple[int, int, int] = (9, 9, 9)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def _setup_grid_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_factory,
    *,
    project_overrides: dict[str, Any] | None = None,
    script: dict[str, Any] | None = None,
    scene_count: int = 4,
    include_versions_router: bool = False,
    **patches: Any,
) -> tuple[TestClient, ProjectManager, Path, GenerationQueue]:
    pm = ProjectManager(tmp_path)
    project_path = tmp_path / "projects" / "demo"
    (project_path / "scripts").mkdir(parents=True, exist_ok=True)
    project: dict[str, Any] = {
        "content_mode": "narration",
        "aspect_ratio": "9:16",
        "style": "anime",
        "style_description": "赛璐璐平涂，高对比描边",
        "generation_mode": "storyboard",
        "grid_storyboard": True,
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "episodes": [{"episode": 1, "script_file": "episode_1.json"}],
    }
    if project_overrides:
        project.update(project_overrides)
    (project_path / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    script_data = script if script is not None else _narration_script(scene_count)
    (project_path / "scripts" / "episode_1.json").write_text(
        json.dumps(script_data, ensure_ascii=False), encoding="utf-8"
    )

    queue = GenerationQueue(session_factory=db_factory)
    use_project_manager(monkeypatch, pm)
    use_generation_queue(monkeypatch, queue)
    for name, fn in patches.items():
        monkeypatch.setattr(grids, name, fn)

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(grids.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    if include_versions_router:
        app.include_router(versions_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    return TestClient(app, raise_server_exceptions=False), pm, project_path, queue


def _queued_tasks(queue: GenerationQueue) -> list[dict[str, Any]]:
    return asyncio.run(queue.list_tasks(project_name="demo"))["items"]


def _save_grid(
    project_path: Path,
    *,
    status: str = "completed",
    with_image: bool = True,
    scene_ids: list[str] | None = None,
    aspect_ratio: str | None = "9:16",
    provider: str = "p",
    model: str = "m",
    error_message: str | None = None,
    split_at: str | None = None,
) -> GridGeneration:
    grid = GridGeneration.create(
        episode=1,
        script_file="episode_1.json",
        scene_ids=scene_ids or ["E1S01", "E1S02", "E1S03", "E1S04"],
        rows=2,
        cols=2,
        grid_size="grid_4",
        provider=provider,
        model=model,
        video_aspect_ratio=aspect_ratio or "9:16",
    )
    grid.video_aspect_ratio = aspect_ratio
    grid.status = status
    grid.error_message = error_message
    grid.split_at = split_at
    if status == "completed" or with_image:
        grid.grid_image_path = f"grids/{grid.id}.png"
    if with_image:
        (project_path / "grids").mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (100, 100)).save(project_path / "grids" / f"{grid.id}.png")
    GridManager(project_path).save(grid)
    return grid


@pytest.mark.parametrize(
    "overrides",
    [
        {"grid_storyboard": False},
        {"generation_mode": "reference_video", "grid_storyboard": True},
        {"content_mode": "ad", "grid_storyboard": True},
    ],
    ids=["switch-off", "reference-video", "ad-mode"],
)
def test_grid_routes_rejected_when_switch_off_or_unsupported_mode(monkeypatch, tmp_path, db_factory, overrides):
    """Grid generate/regenerate/split/upload reject when grid_storyboard is off, reference_video, or ad mode."""
    client, _pm, project_path, queue = _setup_grid_env(tmp_path, monkeypatch, db_factory, project_overrides=overrides)
    grid = _save_grid(project_path)
    with client:
        gen = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        regen = client.post(f"/api/v1/projects/demo/grids/{grid.id}/regenerate")
        split = client.post(f"/api/v1/projects/demo/grids/{grid.id}/split")
        upload = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload",
            files={"file": ("a.png", _png_bytes(), "image/png")},
        )
    for resp in (gen, regen):
        assert resp.status_code == 400
    if overrides.get("content_mode") != "ad":
        for resp in (gen, regen, split, upload):
            assert resp.status_code == 400
            assert resp.json()["detail"] == i18n_message("grid_storyboard_not_enabled")
    assert _queued_tasks(queue) == []


def test_grid_error_mapping_not_found_invalid_name_corrupted_and_malformed_id(monkeypatch, tmp_path, db_factory):
    """Not-found 404, invalid project/script 400, malformed grid_id traversal 404, and corrupt JSON 500."""
    client, _pm, project_path, _queue = _setup_grid_env(tmp_path, monkeypatch, db_factory)
    (tmp_path / "secret.json").write_text('{"leak": true}', encoding="utf-8")

    with client:
        assert client.get("/api/v1/projects/demo/grids/grid-missing").status_code == 404
        assert client.post("/api/v1/projects/demo/grids/grid-missing/regenerate").status_code == 404
        assert client.post("/api/v1/projects/demo/grids/grid-missing/split").status_code == 404

        for bad_id in ("..%2F..%2Fetc%2Fpasswd", "grid_..%2F..%2Fsecret", "grid_ABCDEF123456", "not-a-grid-id"):
            resp = client.get(f"/api/v1/projects/demo/grids/{bad_id}")
            assert resp.status_code == 404
            assert "leak" not in resp.text

        # Invalid project name (contains illegal chars) & traversal script_file -> 400
        assert (
            client.post(
                "/api/v1/projects/bad name!/generate/grid/1", json={"script_file": "episode_1.json"}
            ).status_code
            == 400
        )
        assert client.get("/api/v1/projects/bad name!/grids").status_code == 400
        assert client.get("/api/v1/projects/bad name!/grids/grid-123").status_code == 400
        assert client.post("/api/v1/projects/bad name!/grids/grid-123/regenerate").status_code == 400
        assert (
            client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "../../etc/passwd"}).status_code
            == 400
        )

        # Corrupted project.json maps to 500, NOT invalid-project-name 400
        (project_path / "project.json").write_text("{corrupt", encoding="utf-8")
        gen_c = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        regen_c = client.post("/api/v1/projects/demo/grids/grid-123/regenerate")
        assert gen_c.status_code == 500
        assert "非法项目名称" not in gen_c.text
        assert regen_c.status_code == 500
        assert "非法项目名称" not in regen_c.text


def test_generate_grid_admission_blocks_before_enqueue(monkeypatch, tmp_path, db_factory):
    """Unbound/mismatched/wrong-route script, unknown scene, pending prompt, unregistered ref, missing sheet block with 0 tasks."""
    # Unbound script
    c1, _, _, q1 = _setup_grid_env(tmp_path / "unbound", monkeypatch, db_factory, project_overrides={"episodes": []})
    with c1:
        r = c1.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        assert r.status_code == 400
        assert r.json()["detail"] == i18n_message("invalid_script_file", name="「未命名集」的剧本")
    assert _queued_tasks(q1) == []

    # Episode number mismatch vs bound script
    c2, _, _, q2 = _setup_grid_env(
        tmp_path / "mismatch",
        monkeypatch,
        db_factory,
        project_overrides={"episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}]},
    )
    with c2:
        assert (
            c2.post("/api/v1/projects/demo/generate/grid/2", json={"script_file": "episode_1.json"}).status_code == 400
        )
    assert _queued_tasks(q2) == []

    # Reference-video script shape on grid route
    c3, _, _, q3 = _setup_grid_env(
        tmp_path / "route",
        monkeypatch,
        db_factory,
        script={"episode": 1, "content_mode": "narration", "video_units": []},
    )
    with c3:
        r = c3.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        assert r.status_code == 400
        assert r.json()["detail"] == i18n_message("grid_script_route_mismatch")
    assert _queued_tasks(q3) == []

    # Unknown scene ID
    c4, _, _, q4 = _setup_grid_env(tmp_path / "unknown", monkeypatch, db_factory)
    with c4:
        r = c4.post(
            "/api/v1/projects/demo/generate/grid/1",
            json={"script_file": "episode_1.json", "scene_ids": ["E1S01", "E1S99"]},
        )
        assert r.status_code == 400
    assert _queued_tasks(q4) == []

    # Pending prompt blocks whole batch
    s_pending = _narration_script()
    s_pending["segments"][0]["image_prompt"] = None
    c5, _, _, q5 = _setup_grid_env(tmp_path / "pending", monkeypatch, db_factory, script=s_pending)
    with c5:
        r = c5.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        assert r.status_code == 409
        assert r.json()["detail"] == i18n_message("script_prompt_pending", segment_id="第 1 集 · S01")
    assert _queued_tasks(q5) == []

    # Unregistered reference blocks whole batch
    s_unreg = _narration_script()
    s_unreg["segments"][0]["props"] = ["未登记的道具"]
    c6, _, _, q6 = _setup_grid_env(tmp_path / "unreg", monkeypatch, db_factory, script=s_unreg)
    with c6:
        r = c6.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        assert r.status_code == 400
        assert r.json()["detail"] == i18n_message("reference_asset_unregistered", missing_text="未登记的道具")
    assert _queued_tasks(q6) == []

    # Registered character without sheet blocks whole batch
    s_nosheet = _narration_script()
    s_nosheet["segments"][0]["characters_in_segment"] = ["小明"]
    c7, _, _, q7 = _setup_grid_env(
        tmp_path / "nosheet",
        monkeypatch,
        db_factory,
        project_overrides={"characters": {"小明": {"description": "主角"}}},
        script=s_nosheet,
    )
    with c7:
        r = c7.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        assert r.status_code == 400
        assert r.json()["detail"] == i18n_message("reference_asset_missing", missing_text="character: 小明")
    assert _queued_tasks(q7) == []


def test_generate_grid_success_localization_chunking_and_inflight_dedup(monkeypatch, tmp_path, db_factory):
    """Successful grid generation, EN localization, 4K/standard chunk sizing, in-flight reuse/overlap, and unsplit skip."""
    # 1. Success + EN message + in-flight dedup + overlapping conflict
    client, _pm, _project_path, queue = _setup_grid_env(tmp_path / "main", monkeypatch, db_factory)
    with client:
        first = client.post(
            "/api/v1/projects/demo/generate/grid/1",
            json={"script_file": "episode_1.json"},
            headers={"Accept-Language": "en"},
        )
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["success"] is True
        assert len(body["grid_ids"]) == 1
        assert len(body["task_ids"]) == 1
        assert body["task_ids_by_grid"] == {body["grid_ids"][0]: body["task_ids"][0]}
        assert "1" in body["message"]
        assert "grid" in body["message"].lower()

        # Resubmitting same scenes while in-flight reuses pending grid & dedups task
        second = client.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        assert second.status_code == 200
        assert second.json()["grid_ids"] == body["grid_ids"]
        assert len(_queued_tasks(queue)) == 1

    # Overlapping another in-flight grid conflicts 409
    c_ov, _, p_ov, q_ov = _setup_grid_env(tmp_path / "ov", monkeypatch, db_factory)
    other = _save_grid(p_ov, status="pending", with_image=False, scene_ids=["E1S03", "E1S04"])
    asyncio.run(
        q_ov.enqueue_task(
            user_id="default",
            project_name="demo",
            task_type="grid",
            media_type="image",
            resource_id=other.id,
            script_file="episode_1.json",
            payload={},
        )
    )
    with c_ov:
        overlap = c_ov.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        assert overlap.status_code == 409
        assert overlap.json()["detail"] == i18n_message("grid_generation_in_progress", grid_id=other.id)

    # 2. Generate-all skips completed unsplit composite
    c_unsplit, _, p_unsplit, q_unsplit = _setup_grid_env(tmp_path / "unsplit", monkeypatch, db_factory)
    unsplit = _save_grid(p_unsplit, status="completed", with_image=True)
    assert register_current_resource_artifact(p_unsplit, resource_type="grids", resource_id=unsplit.id)
    before_unsplit = len(_queued_tasks(q_unsplit))
    with c_unsplit:
        r = c_unsplit.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
        assert r.status_code == 200
        assert r.json()["grid_ids"] == []
        assert r.json()["unsplit_grid_ids"] == [unsplit.id]
        assert r.json()["message"] == i18n_message("grid_unsplit_awaiting_split", unsplit=1)
    assert len(_queued_tasks(q_unsplit)) == before_unsplit

    # 3. Chunk sizing matrix (4K vs non-4K) + grid-to-task mapping for multi-grid batch
    sizing_cases = [
        (16, True, ["grid_16"]),
        (30, True, ["grid_25", "grid_9"]),
        (16, False, ["grid_9", "grid_9"]),
        (5, False, ["grid_9"]),
        (6, False, ["grid_9"]),
    ]
    for idx, (count, allow_large, expected_sizes) in enumerate(sizing_cases):

        async def _gate(_project, val=allow_large):
            return val

        c_sz, _, p_sz, q_sz = _setup_grid_env(
            tmp_path / f"sz-{idx}", monkeypatch, db_factory, scene_count=count, resolve_large_grid_allowed=_gate
        )
        before_task_ids = {t["task_id"] for t in _queued_tasks(q_sz)}
        with c_sz:
            r = c_sz.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
            assert r.status_code == 200, r.text
            b = r.json()
            assert [GridManager(p_sz).get(gid).grid_size for gid in b["grid_ids"]] == expected_sizes
            new_tasks = [t for t in _queued_tasks(q_sz) if t["task_id"] not in before_task_ids]
            assert len(new_tasks) == len(expected_sizes)
            persisted_by_grid = {t["resource_id"]: t["task_id"] for t in new_tasks}
            assert b["task_ids_by_grid"] == persisted_by_grid
            assert b["task_ids"] == [persisted_by_grid[gid] for gid in b["grid_ids"]]


def test_grid_capability_and_reference_input_overflow_blocker(monkeypatch, tmp_path, db_factory):
    """Grid capability reports large_grid_allowed gate, real reference chunk counts, and i2i admission blockers."""
    for allowed, expected_max in ((True, 25), (False, 9)):

        async def _gate(_project, val=allowed):
            return val

        c, _, _, _ = _setup_grid_env(
            tmp_path / f"gate-{allowed}", monkeypatch, db_factory, resolve_large_grid_allowed=_gate
        )
        with c:
            r = c.get("/api/v1/projects/demo/grid-capability")
            assert r.status_code == 200
            assert r.json() == {"large_grid_allowed": allowed, "max_cell_count": expected_max}

    # With character reference sheet registered
    s = _narration_script()
    for seg in s["segments"]:
        seg["characters_in_segment"] = ["小林"]
    c_ref, _, p_ref, q_ref = _setup_grid_env(
        tmp_path / "ref",
        monkeypatch,
        db_factory,
        project_overrides={"characters": {"小林": {"description": "林", "character_sheet": "characters/lin.png"}}},
        script=s,
    )
    (p_ref / "characters").mkdir()
    (p_ref / "characters/lin.png").write_bytes(image_bytes())
    assert register_current_resource_artifact(p_ref, resource_type="characters", resource_id="小林")

    for limit in (0, 1):

        async def _limit(*_args, lim=limit):
            return lim, "local"

        monkeypatch.setattr(grids, "reference_image_limit", _limit)
        with c_ref:
            resp = c_ref.get("/api/v1/projects/demo/grid-capability?episode=1&script_file=episode_1.json")
        assert resp.status_code == 200
        (chunk,) = resp.json()["reference_inputs"]
        assert chunk["scene_ids"] == ["E1S01", "E1S02", "E1S03", "E1S04"]
        assert (chunk["count"], chunk["limit"]) == (1, limit)
        assert ("小林" in (chunk.get("message") or "")) is (limit == 0)

    # Submission reports blocker when no group can generate
    async def no_reference_input(*_args, **_kwargs):
        raise ImageBucketCapabilityError(generation_type="i2i", provider_id="openai", model_id="local")

    use_image_admission_context(monkeypatch, no_reference_input)
    with c_ref:
        resp = c_ref.post("/api/v1/projects/demo/generate/grid/1", json={"script_file": "episode_1.json"})
    assert resp.status_code == 200
    body = resp.json()
    assert not body["success"]
    assert body["task_ids"] == []
    assert {item["code"] for item in body["blocked"]} == {"image_reference_images_exceeded"}
    assert body["message"].splitlines() == [f"{item['scene_id']} · {item['message']}" for item in body["blocked"]]
    assert _queued_tasks(q_ref) == []


def test_list_and_get_grids_sanitize_tracebacks_and_localize_failures(monkeypatch, tmp_path, db_factory):
    """List/get endpoints return grids, scrub tracebacks/secrets, and localize structured failures."""
    from lib.generation.generation_result import GenerationAction, GenerationProblem, encode_generation_problem
    from lib.generation.task_failure import encode_failure
    from lib.i18n.display_names import DisplayNames
    from server.http.i18n import get_display_names

    client, _pm, project_path, _queue = _setup_grid_env(tmp_path, monkeypatch, db_factory)
    secret = "sk-router-secret-123456789"
    host_path = "/Users/alice/secret-host/grids_worker.py"
    try:
        raise RuntimeError(f"upstream failed at {host_path} with api_key={secret}")
    except RuntimeError:
        raw_traceback = traceback.format_exc()
    grid = _save_grid(project_path, status="failed", with_image=False, error_message=raw_traceback)

    with client:
        listed = client.get("/api/v1/projects/demo/grids")
        detail = client.get(f"/api/v1/projects/demo/grids/{grid.id}")
        assert listed.status_code == detail.status_code == 200
        for payload in (listed.json()[0], detail.json()):
            msg = payload["error_message"]
            assert msg
            assert "Traceback" not in msg
            assert host_path not in msg
            assert secret not in msg
            assert "upstream failed" in msg
            assert "••••" in msg

        assert isinstance(client.app, FastAPI)
        client.app.dependency_overrides[get_display_names] = lambda: DisplayNames(
            {"custom-42": "Studio"}, {("custom-42", "model-1"): "Canvas"}, "deleted provider"
        )
        code, params = "image_capability_missing_i2i", {"provider": "custom-42", "model": "model-1"}
        for error_msg, zh_expected, en_expected in (
            (
                '  File "/private/worker.py", line 10, in run',
                i18n_message("internal_server_error", locale="zh"),
                i18n_message("internal_server_error", locale="en"),
            ),
            (
                encode_generation_problem(
                    GenerationProblem(code=code, detail="d", action=GenerationAction.RETRY, params=params)
                ),
                i18n_message(code, locale="zh", provider="Studio", model="Canvas"),
                i18n_message(code, locale="en", provider="Studio", model="Canvas"),
            ),
            (
                encode_failure(code, **params),
                i18n_message(code, locale="zh", provider="Studio", model="Canvas"),
                i18n_message(code, locale="en", provider="Studio", model="Canvas"),
            ),
        ):
            grid.error_message = error_msg
            GridManager(project_path).save(grid)
            for locale, expected in (("zh", zh_expected), ("en", en_expected)):
                assert (
                    client.get(f"/api/v1/projects/demo/grids/{grid.id}", headers={"Accept-Language": locale}).json()[
                        "error_message"
                    ]
                    == expected
                )


def test_regenerate_grid_success_guards_orphan_recovery_and_aspect_ratio(monkeypatch, tmp_path, db_factory):
    """Regenerate resets record & enqueues, enforces admission without mutating on failure, handles orphans & frozen ratio."""
    # 1. Success + orphan replacement -> subsequent split hits 409 active task
    client, _pm, project_path, queue = _setup_grid_env(tmp_path / "ok", monkeypatch, db_factory)
    grid = _save_grid(
        project_path, status="generating", with_image=False, provider="stale", model="stale", error_message="boom"
    )
    with client:
        regen = client.post(f"/api/v1/projects/demo/grids/{grid.id}/regenerate")
        split = client.post(f"/api/v1/projects/demo/grids/{grid.id}/split")
    assert regen.status_code == 200
    assert regen.json()["success"] is True
    assert split.status_code == 409
    saved = GridManager(project_path).get(grid.id)
    assert saved is not None
    assert saved.status == "pending"
    assert saved.error_message is None
    assert saved.provider == ""
    assert len(_queued_tasks(queue)) == 1

    # 2. Frozen aspect ratio preserved vs missing backfilled
    for idx, (frozen, expected_ratio) in enumerate((("16:9", "16:9"), (None, "9:16"))):
        c_r, _, p_r, q_r = _setup_grid_env(tmp_path / f"ratio-{idx}", monkeypatch, db_factory)
        g_r = _save_grid(p_r, status="completed", aspect_ratio=frozen)
        with c_r:
            assert c_r.post(f"/api/v1/projects/demo/grids/{g_r.id}/regenerate").status_code == 200
        assert GridManager(p_r).get(g_r.id).video_aspect_ratio == expected_ratio
        assert _queued_tasks(q_r)[0]["payload"]["video_aspect_ratio"] == expected_ratio

    # 3. Admission failures (unbound script, pending prompt, reference gap) do not mutate record or enqueue
    for name, overrides, script_mut, expected_status in (
        ("unbound", {"episodes": []}, None, 400),
        ("pending", None, lambda s: s["segments"][0].update(image_prompt=None), 409),
        ("ref-gap", None, lambda s: s["segments"][0].update(props=["未登记的道具"]), 400),
    ):
        s = _narration_script()
        if script_mut:
            script_mut(s)
        c_b, _, p_b, q_b = _setup_grid_env(
            tmp_path / f"blk-{name}", monkeypatch, db_factory, project_overrides=overrides, script=s
        )
        g_b = _save_grid(p_b, status="failed", with_image=False, provider="stale", model="stale", error_message="boom")
        before = len(_queued_tasks(q_b))
        with c_b:
            assert c_b.post(f"/api/v1/projects/demo/grids/{g_b.id}/regenerate").status_code == expected_status
        assert len(_queued_tasks(q_b)) == before
        assert GridManager(p_b).get(g_b.id) == g_b


def test_split_grid_success_conflict_and_orphan_fallback(monkeypatch, tmp_path, db_factory):
    """Split delegates to apply_grid_split, returns 409 on active task, and allows orphan generating record to report image not ready."""
    from server.services.grid.grid_split import GridSplitResult

    calls: list[tuple[str, str]] = []

    async def fake_split(project_name, g):
        calls.append((project_name, g.id))
        g.split_at = "2026-01-01T00:00:00+00:00"
        return GridSplitResult(
            updated_scene_ids=["a", "b"], missing_scene_ids=["c"], asset_fingerprints={"storyboards/scene_a.png": 1}
        )

    client, _pm, project_path, queue = _setup_grid_env(tmp_path, monkeypatch, db_factory, apply_grid_split=fake_split)
    grid = _save_grid(project_path, status="completed", with_image=True)
    with client:
        resp = client.post(f"/api/v1/projects/demo/grids/{grid.id}/split")
        assert resp.status_code == 200
        assert resp.json()["updated_scene_ids"] == ["a", "b"]
        assert calls == [("demo", grid.id)]

        # Orphan generating record without active task -> falls through to image_not_ready (400)
        g_orphan = _save_grid(project_path, status="generating", with_image=False)
        orphan_resp = client.post(f"/api/v1/projects/demo/grids/{g_orphan.id}/split")
        assert orphan_resp.status_code == 400
        assert orphan_resp.json()["detail"] == i18n_message("grid_image_not_ready", grid_id=g_orphan.id)

        # Active task in real queue -> 409
        asyncio.run(
            queue.enqueue_task(
                user_id="default",
                project_name="demo",
                task_type="grid",
                media_type="image",
                resource_id=g_orphan.id,
                script_file="episode_1.json",
                payload={},
            )
        )
        assert client.post(f"/api/v1/projects/demo/grids/{g_orphan.id}/split").status_code == 409


def test_upload_grid_image_lifecycle_restore_rollback_and_guards(monkeypatch, tmp_path, db_factory):
    """Upload normalizes JPEG->PNG without downscaling, marks webui source, refreshes ratio, restores claim, rolls back on failure, and guards conflicts."""
    # 1. Normalize JPEG->PNG, preserve 4096px, refresh frozen ratio, webui context, recover orphan pending
    client, _pm, project_path, queue = _setup_grid_env(
        tmp_path / "up", monkeypatch, db_factory, include_versions_router=True
    )
    grid = _save_grid(
        project_path,
        status="pending",
        with_image=True,
        aspect_ratio="16:9",
        error_message="boom",
        split_at="2026-01-01T00:00:00+00:00",
    )
    sources: list[tuple[str, str]] = []
    orig_stage = grids.stage_uploaded_bytes
    monkeypatch.setattr(
        grids,
        "stage_uploaded_bytes",
        lambda *a, **kw: (sources.append(("stage", get_project_change_source())), orig_stage(*a, **kw))[1],
    )
    monkeypatch.setattr(
        "server.services.tasks.generation_tasks.emit_generation_success_batch",
        lambda **_kw: (sources.append(("emit", get_project_change_source())), {f"grids/{grid.id}.png": 123})[1],
    )

    with client:
        # Invalid image -> 400
        bad = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload", files={"file": ("bad.png", b"not-an-image", "image/png")}
        )
        assert bad.status_code == 400
        assert bad.json()["detail"] == i18n_message("invalid_image_file")

        # JPEG upload -> PNG + versioned + ratio refreshed + webui source + orphan recovered to completed
        ok = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload",
            files={"file": ("photo.jpg", _jpeg_bytes(size=(4096, 64)), "image/jpeg")},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["path"] == f"grids/{grid.id}.png"
        assert ok.json()["asset_fingerprints"] == {f"grids/{grid.id}.png": 123}
        assert sources == [("stage", "webui"), ("emit", "webui")]
        with Image.open(BytesIO((project_path / "grids" / f"{grid.id}.png").read_bytes())) as img:
            assert img.format == "PNG"
            assert img.size == (4096, 64)
        saved = GridManager(project_path).get(grid.id)
        assert saved is not None
        assert saved.status == "completed"
        assert saved.error_message is None
        assert saved.split_at is None
        assert saved.video_aspect_ratio == "9:16"

        # Upload second version and restore first -> manifest claim stays CURRENT
        second = client.post(
            f"/api/v1/projects/demo/grids/{grid.id}/upload",
            files={"file": ("second.png", _png_bytes(color=(40, 50, 60)), "image/png")},
        )
        assert second.status_code == 200
        uploaded = [
            r
            for r in VersionManager(project_path).get_versions("grids", grid.id)["versions"]
            if r.get("source") == UPLOAD_VERSION_SOURCE
        ]
        assert len(uploaded) == 2
        assert "artifact_image_basis" in uploaded[0]
        restored = client.post(f"/api/v1/projects/demo/versions/grids/{grid.id}/restore/{uploaded[0]['version']}")
        assert restored.status_code == 200, restored.text
        assert (
            ArtifactCurrencyResolver(project_path)
            .compare(ArtifactKey.episode_grid(1, grid.id), artifact_path=f"grids/{grid.id}.png")
            .status
            is ArtifactStatus.CURRENT
        )

        # Active task in queue blocks upload with 409
        saved.status = "pending"
        GridManager(project_path).save(saved)
        asyncio.run(
            queue.enqueue_task(
                user_id="default",
                project_name="demo",
                task_type="grid",
                media_type="image",
                resource_id=grid.id,
                script_file="episode_1.json",
                payload={},
            )
        )
        assert (
            client.post(
                f"/api/v1/projects/demo/grids/{grid.id}/upload", files={"file": ("a.png", _png_bytes(), "image/png")}
            ).status_code
            == 409
        )

    # 2. Manifest registration failure rolls back file, versions, and grid record
    c_rb, _, p_rb, _ = _setup_grid_env(tmp_path / "rb", monkeypatch, db_factory)
    g_rb = _save_grid(p_rb, status="completed", with_image=True, split_at="2026-01-01T00:00:00+00:00")
    target = p_rb / "grids" / f"{g_rb.id}.png"
    old_bytes = target.read_bytes()
    versions = VersionManager(p_rb)
    versions.add_version("grids", g_rb.id, "old", source_file=target)
    versions_bytes = versions.versions_file.read_bytes()
    record_bytes = (p_rb / "grids" / f"{g_rb.id}.json").read_bytes()
    monkeypatch.setattr(
        grids,
        "register_current_resource_artifact",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("manifest commit failed")),
    )
    with c_rb:
        assert (
            c_rb.post(
                f"/api/v1/projects/demo/grids/{g_rb.id}/upload",
                files={"file": ("r.png", _png_bytes(color=(200, 1, 2)), "image/png")},
            ).status_code
            == 500
        )
    assert target.read_bytes() == old_bytes
    assert versions.versions_file.read_bytes() == versions_bytes
    assert (p_rb / "grids" / f"{g_rb.id}.json").read_bytes() == record_bytes


async def test_upload_grid_image_cancelled_while_staging_leaves_no_staged_file(monkeypatch, tmp_path, db_factory):
    """Cancelling during upload staging waits for the worker thread and cleans up the staged file."""
    _c, _pm, project_path, _q = _setup_grid_env(tmp_path, monkeypatch, db_factory)
    grid = _save_grid(project_path, status="completed", with_image=True)
    grids_dir = project_path / "grids"
    before = set(grids_dir.iterdir())
    started, release, staged = threading.Event(), threading.Event(), threading.Event()
    original_stage = grids.stage_uploaded_bytes

    def _stage(*args, **kwargs):
        started.set()
        release.wait(5)
        try:
            return original_stage(*args, **kwargs)
        finally:
            staged.set()

    monkeypatch.setattr(grids, "stage_uploaded_bytes", _stage)
    content = _png_bytes()
    task = asyncio.create_task(
        grids.upload_grid_image(
            project_name="demo",
            grid_id=grid.id,
            user=CurrentUserInfo(id="default", sub="testuser", role="admin"),
            _t=lambda key, **_kwargs: key,
            file=UploadFile(file=BytesIO(content), filename="photo.png", size=len(content)),
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(staged.wait, 5)
    assert set(grids_dir.iterdir()) == before
