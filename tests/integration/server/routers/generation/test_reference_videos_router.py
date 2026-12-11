import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.generation.generation_queue import GenerationQueue
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import activate_project_manifest, make_display_names
from tests.fakes import (
    fake_reference_request_projector,
    use_active_tasks_lookup,
    use_generation_queue,
    use_project_manager,
    use_reference_projection,
)
from tests.speech_contract_cases import SPEECH_CONTRACT_CASES, SpeechContractCase


def _list_tasks(client: TestClient) -> list[dict[str, Any]]:
    return asyncio.run(client.queue.list_tasks(project_name="demo"))["items"]


def _get_task(client: TestClient, task_id: str) -> dict[str, Any] | None:
    return asyncio.run(client.queue.get_task(task_id))


def _enqueue_active_unit_task(client: TestClient, unit_id: str) -> dict[str, Any]:
    return asyncio.run(
        client.queue.enqueue_task(
            project_name="demo",
            task_type="reference_video",
            media_type="video",
            resource_id=unit_id,
            script_file="scripts/episode_1.json",
            payload={"script_file": "scripts/episode_1.json", "reference_request_options": {}},
            user_id="u1",
        )
    )


@pytest.fixture
def reference_videos_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bound_db_factory) -> TestClient:
    projects_root = tmp_path / "projects"
    projects_root.mkdir()
    proj_dir = projects_root / "demo"
    proj_dir.mkdir()
    (proj_dir / "scripts").mkdir()
    (proj_dir / "project.json").write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "title": "T",
                "content_mode": "narration",
                "generation_mode": "reference_video",
                "style": "s",
                "characters": {"张三": {"description": "x", "character_sheet": "characters/张三.png"}},
                "scenes": {"酒馆": {"description": "x", "scene_sheet": "scenes/酒馆.png"}},
                "props": {},
                "episodes": [{"episode": 1, "title": "E1", "script_file": "scripts/episode_1.json"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (proj_dir / "characters").mkdir()
    (proj_dir / "characters" / "张三.png").write_bytes(b"image")
    (proj_dir / "scenes").mkdir()
    (proj_dir / "scenes" / "酒馆.png").write_bytes(b"image")
    (proj_dir / "scripts" / "episode_1.json").write_text(
        json.dumps(
            {
                "episode": 1,
                "title": "E1",
                "content_mode": "narration",
                "generation_mode": "reference_video",
                "summary": "x",
                "novel": {"title": "t", "chapter": "c"},
                "duration_seconds": 0,
                "video_units": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    activate_project_manifest(proj_dir)

    from lib.project.project_manager import ProjectManager
    from server.routers.generation import reference_videos as router_mod

    custom_pm = ProjectManager(tmp_path)
    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=custom_pm)
    asyncio.run(queue.acquire_or_renew_worker_lease(name="default", owner_id="test-worker", ttl_seconds=60.0))
    use_project_manager(monkeypatch, custom_pm)
    use_generation_queue(monkeypatch, queue)
    monkeypatch.setattr("lib.generation.generation_queue_client.get_generation_queue", lambda: queue)
    use_reference_projection(monkeypatch, _projection_with_durations([3, 6, 9]))

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router_mod.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="test", role="admin")
    client = TestClient(app)
    client.queue = queue
    return client


def test_add_unit_creates_minimal_entry_not_pending_authoring(reference_videos_client: TestClient):
    resp = reference_videos_client.post(
        "/api/v1/projects/demo/reference-videos/episodes/1/units",
        json={"prompt": "镜头1：@张三 推门", "duration_seconds": 3},
    )
    assert resp.status_code == 201, resp.text
    payload = resp.json()
    assert payload["unit"]["unit_id"].startswith("E1U")
    assert payload["unit"]["duration_seconds"] == 3
    assert payload["unit"]["text"] == "镜头1：@张三 推门"
    units = reference_videos_client.get("/api/v1/projects/demo/reference-videos/episodes/1/units").json()["units"]
    assert [unit.get("pending_authoring", False) for unit in units] == [False]


def test_unit_writes_reject_forbidden_fields_and_leave_script_unchanged(reference_videos_client: TestClient):
    """references 与 transition_to_next 不接受外部写入：422 拒绝且剧本不变。"""
    uid = _seed_unit(reference_videos_client)
    before = reference_videos_client.get("/api/v1/projects/demo/reference-videos/episodes/1/units").json()

    responses = [
        reference_videos_client.post(
            "/api/v1/projects/demo/reference-videos/episodes/1/units",
            json={
                "prompt": "镜头1：@张三 推门",
                "duration_seconds": 3,
                "references": [{"type": "character", "name": "张三"}],
            },
        ),
        reference_videos_client.patch(
            f"/api/v1/projects/demo/reference-videos/episodes/1/units/{uid}",
            json={"references": [{"type": "scene", "name": "酒馆"}]},
        ),
        reference_videos_client.post(
            "/api/v1/projects/demo/reference-videos/episodes/1/units",
            json={"prompt": "@张三 推门", "transition_to_next": "fade"},
        ),
        reference_videos_client.patch(
            f"/api/v1/projects/demo/reference-videos/episodes/1/units/{uid}",
            json={"note": "hi", "transition_to_next": "fade"},
        ),
    ]

    assert [r.status_code for r in responses] == [422, 422, 422, 422]
    assert reference_videos_client.get("/api/v1/projects/demo/reference-videos/episodes/1/units").json() == before


@pytest.mark.parametrize("duration_seconds", [0, -1])
def test_add_unit_rejects_non_positive_duration(reference_videos_client: TestClient, duration_seconds: int):
    """显式非正时长须在请求边界被拒，不静默改写成 1 秒。"""
    resp = reference_videos_client.post(
        "/api/v1/projects/demo/reference-videos/episodes/1/units",
        json={"prompt": "镜头1：@张三 推门", "duration_seconds": duration_seconds},
    )
    assert resp.status_code == 422, resp.text


def test_add_unit_atomically_rejects_mixed_speech(reference_videos_client: TestClient):
    response = reference_videos_client.post(
        "/api/v1/projects/demo/reference-videos/episodes/1/units",
        json={"prompt": "镜头1：张三推门\n@[张三]：{快走。}\n{风吹过旷野。}", "duration_seconds": 3},
    )

    assert response.status_code == 409
    assert response.json()["detail"]["problems"][0]["code"] == "mixed_speech"
    assert reference_videos_client.get("/api/v1/projects/demo/reference-videos/episodes/1/units").json() == {
        "units": [],
        "unit_capabilities": {},
    }


def _seed_unit(reference_videos_client: TestClient) -> str:
    resp = reference_videos_client.post(
        "/api/v1/projects/demo/reference-videos/episodes/1/units",
        json={"prompt": "镜头1：@张三 推门", "duration_seconds": 3},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["unit"]["unit_id"]


@pytest.mark.parametrize(
    "case",
    [case for case in SPEECH_CONTRACT_CASES if case.generation_mode == "reference_video"],
    ids=lambda case: case.route_id,
)
def test_three_reference_route_web_manual_edits_atomically_reject_mixed_speech_on_save(
    reference_videos_client: TestClient, tmp_path: Path, case: SpeechContractCase
):
    uid = _seed_unit(reference_videos_client)
    before = reference_videos_client.get("/api/v1/projects/demo/reference-videos/episodes/1/units").json()["units"][0]
    before["generated_assets"] = {"video_clip": f"reference_videos/{uid}.mp4", "status": "completed"}
    from server.routers.generation import reference_videos as router_mod

    pm = router_mod.get_project_manager()
    project_file = tmp_path / "projects" / "demo" / "project.json"
    project = json.loads(project_file.read_text(encoding="utf-8"))
    project["content_mode"] = case.content_mode
    project_file.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    script = pm.load_script("demo", "episode_1.json")
    script["content_mode"] = case.content_mode
    script["video_units"][0]["generated_assets"] = before["generated_assets"]
    pm.save_script("demo", script, "episode_1.json")

    response = reference_videos_client.patch(
        f"/api/v1/projects/demo/reference-videos/episodes/1/units/{uid}",
        json={"prompt": "镜头1：张三推门\n@[张三]：{快走。}\n{风吹过旷野。}"},
    )

    assert response.status_code == 409
    assert response.json()["detail"]["problems"][0]["code"] == "mixed_speech"
    after = reference_videos_client.get("/api/v1/projects/demo/reference-videos/episodes/1/units").json()["units"][0]
    assert after["text"] == before["text"]
    assert after["generated_assets"] == before["generated_assets"]


def test_generate_unit_enqueues_task(reference_videos_client: TestClient):
    uid = _seed_unit(reference_videos_client)

    resp = reference_videos_client.post(f"/api/v1/projects/demo/reference-videos/episodes/1/units/{uid}/generate")
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["deduped"] is False
    tasks = _list_tasks(reference_videos_client)
    assert len(tasks) == 1
    task = _get_task(reference_videos_client, body["task_id"])
    assert task is not None
    assert task["task_type"] == "reference_video"
    assert task["media_type"] == "video"
    assert task["resource_id"] == uid
    assert "prompt" not in task["payload"]
    assert task["payload"]["reference_request_options"] == {}


def test_generate_unit_requires_and_persists_explicit_duration_confirmation(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = _seed_unit(reference_videos_client)
    _patch_supported_durations(monkeypatch, [4, 8])

    unconfirmed = reference_videos_client.post(
        f"/api/v1/projects/demo/reference-videos/episodes/1/units/{uid}/generate"
    )
    assert unconfirmed.status_code == 400
    assert _list_tasks(reference_videos_client) == []

    confirmed = reference_videos_client.post(
        f"/api/v1/projects/demo/reference-videos/episodes/1/units/{uid}/generate",
        json={"confirmed_request_duration_seconds": 4},
    )
    assert confirmed.status_code == 202, confirmed.text
    body = confirmed.json()
    assert body["deduped"] is False
    assert body["projection"]["request_duration"] == 4
    tasks = _list_tasks(reference_videos_client)
    assert len(tasks) == 1
    task = _get_task(reference_videos_client, body["task_id"])
    assert task is not None
    assert task["payload"] == {
        "script_file": "episode_1.json",
        "reference_request_options": {"confirmed_request_duration_seconds": 4},
    }


@pytest.mark.parametrize(
    "case",
    [case for case in SPEECH_CONTRACT_CASES if case.generation_mode == "reference_video"],
    ids=lambda case: case.route_id,
)
def test_three_reference_route_web_video_entries_share_structured_speech_admission(
    reference_videos_client: TestClient,
    tmp_path: Path,
    case: SpeechContractCase,
):
    project_path = tmp_path / "projects" / "demo"
    project_file = project_path / "project.json"
    project = json.loads(project_file.read_text(encoding="utf-8"))
    project["content_mode"] = case.content_mode
    project_file.write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    script_file = project_path / "scripts" / "episode_1.json"
    script = json.loads(script_file.read_text(encoding="utf-8"))
    script.update(case.script())
    script_file.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    response = reference_videos_client.post("/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1/generate")

    assert response.status_code == 409
    detail = response.json()["detail"]
    problem = detail["problems"][0]
    assert detail["allowed"] is False
    assert detail["unit_id"] == "E1U1"
    assert problem["code"] == "mixed_speech"
    assert [tuple(location["path"]) for location in problem["locations"]] == list(case.expected_locations)
    assert [location["line"] for location in problem["locations"]] == [0, 1]
    assert problem["reason"] == "character_and_narrator_mixed"
    assert problem["action"] == "replan_unit"
    assert _list_tasks(reference_videos_client) == []


@pytest.mark.parametrize("delivery", ["post_production", "use_tts"])
def test_generate_unit_rejects_the_retired_narration_delivery_field(
    reference_videos_client: TestClient, delivery: str
) -> None:
    uid = _seed_unit(reference_videos_client)

    response = reference_videos_client.post(
        f"/api/v1/projects/demo/reference-videos/episodes/1/units/{uid}/generate",
        json={"narration_delivery": delivery},
    )

    assert response.status_code == 422, response.text
    assert [(item["type"], item["loc"][-1]) for item in response.json()["detail"]] == [
        ("extra_forbidden", "narration_delivery")
    ]
    assert _list_tasks(reference_videos_client) == []


def test_generate_unit_bucket_capability_error_returns_400(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """公共投影返回 r2v 能力 blocker 时提交入口不入队。"""
    from lib.i18n import _ as i18n_message
    from lib.script.reference_video.request_projection import ProjectionProblem

    uid = _seed_unit(reference_videos_client)
    base_project = _projection_with_durations([3, 6, 9])

    async def _reject(**kwargs):
        projection = await base_project(**kwargs)
        assert projection.hydrated_generation_type == "r2v"
        return replace(
            projection,
            problems=(
                ProjectionProblem(
                    code="video_capability_missing_r2v",
                    blocking=True,
                    params=(("provider", "minimax"), ("model", "MiniMax-Hailuo-2.3")),
                ),
            ),
        )

    use_reference_projection(monkeypatch, _reject)

    resp = reference_videos_client.post(f"/api/v1/projects/demo/reference-videos/episodes/1/units/{uid}/generate")
    assert resp.status_code == 400, resp.text
    detail = resp.json()["detail"]
    assert detail == {
        "allowed": False,
        "kind": "reference_request_projection",
        "advisory": True,
        "unit_id": uid,
        "item_id": uid,
        "episode": 1,
        "position": None,
        "location_status": "unloaded",
        "declared_capability": "r2v",
        "hydrated_capability": "r2v",
        "provider_id": "fake",
        "model_id": "fake-model",
        "planned_duration": 3,
        "duration_input": 3,
        "request_duration": 3,
        "problems": [
            {
                "code": "video_capability_missing_r2v",
                "blocking": True,
                "unit_id": uid,
                "item_id": uid,
                "episode": 1,
                "position": None,
                "location_status": "unloaded",
                "locations": [{"path": ["text"], "line": None}],
                "params": {"provider": "minimax", "model": "MiniMax-Hailuo-2.3"},
                "action": "configure_video_model",
                "message": i18n_message(
                    "video_capability_missing_r2v",
                    **make_display_names().apply({"provider": "minimax", "model": "MiniMax-Hailuo-2.3"}),
                ),
            }
        ],
    }
    assert _list_tasks(reference_videos_client) == []


def test_generate_unit_degenerate_precheck_uses_i2v_bucket(
    reference_videos_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """无参考图退化 unit 的入队预检按降级后的 i2v 桶过解析闸，与执行侧分流同口径。"""
    script_path = tmp_path / "projects" / "demo" / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["video_units"] = [{"unit_id": "E1U1", "text": "空镜头", "duration_seconds": 3}]
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    checked: list[str] = []
    base_project = _projection_with_durations([3, 6, 9])

    async def _record(**kwargs):
        projection = await base_project(**kwargs)
        checked.append(projection.hydrated_generation_type)
        return projection

    use_reference_projection(monkeypatch, _record)

    resp = reference_videos_client.post("/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1/generate")
    assert resp.status_code == 202, resp.text
    assert resp.json()["deduped"] is False
    assert checked == ["i2v"]
    tasks = _list_tasks(reference_videos_client)
    assert len(tasks) == 1
    assert tasks[0]["resource_id"] == "E1U1"


def test_generate_unit_rejects_text_only_request_for_image_only_model(
    reference_videos_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    script_path = tmp_path / "projects" / "demo" / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["video_units"] = [{"unit_id": "E1U1", "text": "空镜头", "duration_seconds": 3}]
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    use_reference_projection(monkeypatch, fake_reference_request_projector(durations=(3, 6, 9), text_to_video=False))

    response = reference_videos_client.post("/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1/generate")

    assert response.status_code == 400
    assert response.json()["detail"]["problems"][0]["code"] == "video_capability_missing_t2v"
    assert _list_tasks(reference_videos_client) == []


def test_generate_unit_rejects_blank_prompt(reference_videos_client: TestClient, tmp_path: Path):
    """正文全空白的 unit 在入队时被守卫点拒绝（400），不漏到执行层失败。"""
    script_path = tmp_path / "projects" / "demo" / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["video_units"] = [{"unit_id": "E1U1", "text": "  ", "duration_seconds": 3}]
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    resp = reference_videos_client.post("/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1/generate")
    assert resp.status_code == 400, resp.text
    assert _list_tasks(reference_videos_client) == []


def _projection_with_durations(durations: list[int]):
    return fake_reference_request_projector(durations=tuple(durations))


def _patch_supported_durations(monkeypatch: pytest.MonkeyPatch, durations: list[int]) -> None:

    use_reference_projection(monkeypatch, _projection_with_durations(durations))


def _precheck(reference_videos_client: TestClient, unit_id: str):
    return reference_videos_client.get(
        f"/api/v1/projects/demo/reference-videos/episodes/1/units/{unit_id}/duration-precheck"
    )


def test_precheck_rounds_up_and_needs_confirmation(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """总时长非档位成员且有档位能装下 → 需确认，申请能装下它的最小档位。"""
    uid = _seed_unit(reference_videos_client)
    _patch_supported_durations(monkeypatch, [4, 8, 12])

    body = _precheck(reference_videos_client, uid).json()
    assert body["needs_confirmation"] is True
    assert body["script_duration"] == 3
    assert body["request_duration"] == 4
    assert body["adjustment"] == "up"


def test_precheck_over_largest_slot_requires_replan(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """总时长超过最大档位时不得截断，返回结构化重新规划 blocker。"""
    uid = _seed_unit(reference_videos_client)
    _patch_supported_durations(monkeypatch, [1, 2])

    response = _precheck(reference_videos_client, uid)
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["request_duration"] == 2
    assert detail["problems"][0]["code"] == "needs_replan"
    assert detail["problems"][0]["action"] == "replan_unit"


def test_precheck_empty_duration_metadata_returns_structured_blocker(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """档位集为空时 fail loud，不返回伪可执行的 unconstrained 结果。"""
    from lib.i18n import _ as i18n_message

    uid = _seed_unit(reference_videos_client)
    _patch_supported_durations(monkeypatch, [])

    response = _precheck(reference_videos_client, uid)
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["kind"] == "reference_request_projection"
    assert detail["unit_id"] == uid
    assert detail["problems"][0] == {
        "code": "reference_supported_durations_missing",
        "blocking": True,
        "unit_id": uid,
        "item_id": uid,
        "episode": 1,
        "position": None,
        "location_status": "unloaded",
        "locations": [{"path": ["duration_seconds"], "line": None}],
        "params": {"provider": "fake", "model": "fake-model"},
        "action": "configure_video_model",
        "message": i18n_message(
            "reference_supported_durations_missing",
            **make_display_names().apply({"provider": "fake", "model": "fake-model"}),
        ),
    }


def test_add_unit_concurrent_rebind_returns_409(
    reference_videos_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """加锁前后 episode→script_file 被并发改绑 → 写端点返回 409（前端可重试）。"""
    import builtins

    project_file = tmp_path / "projects" / "demo" / "project.json"
    real_open = builtins.open
    reads = 0

    def _rebind_on_locked_read(file: Any, mode: str = "r", *args: Any, **kwargs: Any):
        nonlocal reads
        if Path(str(file)) == project_file and "r" in mode:
            reads += 1
            if reads == 2:
                data = json.loads(project_file.read_text(encoding="utf-8"))
                data["episodes"] = [{"episode": 1, "title": "E1", "script_file": "scripts/episode_2.json"}]
                project_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _rebind_on_locked_read)

    resp = reference_videos_client.post(
        "/api/v1/projects/demo/reference-videos/episodes/1/units",
        json={"prompt": "镜头1：空镜"},
    )
    assert reads >= 2
    assert resp.status_code == 409, resp.text


BATCH_ENDPOINT = "/api/v1/projects/demo/reference-videos/episodes/1/units/generate-batch"


def _record_finished_clip(unit_id: str) -> None:
    """把一个 unit 的成片落成生产里的完整形态：落盘 + 剧本登记 + 清单登记冻结依据。"""

    from lib.artifacts.artifact_manifest import (
        ArtifactKey,
        ArtifactManifest,
        ProjectArtifactManifestAdapter,
        compose_video_artifact_basis,
    )
    from lib.artifacts.visual_artifact_provenance import build_reference_video_artifact_visual_basis
    from lib.project.project_manager import ProjectManager
    from lib.script.reference_video.request_projection import resolve_reference_assets
    from lib.speech.speech_artifact_provenance import build_video_duration_basis, build_video_speech_basis
    from lib.speech.speech_composition import admit_script_unit
    from server.routers.generation import reference_videos as router_mod

    pm: ProjectManager = router_mod.get_project_manager()
    project_path = pm.get_project_path("demo")
    clip_dir = project_path / "reference_videos"
    clip_dir.mkdir(parents=True, exist_ok=True)
    (clip_dir / f"{unit_id}.mp4").write_bytes(b"\x00")
    script = pm.load_script("demo", "scripts/episode_1.json")
    target = next(unit for unit in script["video_units"] if unit["unit_id"] == unit_id)
    target["generated_assets"] = {"video_clip": f"reference_videos/{unit_id}.mp4"}
    pm.save_script("demo", script, "scripts/episode_1.json")

    project = pm.load_project("demo")
    visual = build_reference_video_artifact_visual_basis(
        unit=target,
        request_assets=resolve_reference_assets(project, project_path, target),
        style=project.get("style"),
        aspect_ratio="9:16",
    )
    speech = build_video_speech_basis(admit_script_unit("video_units", target).preparation)
    duration = build_video_duration_basis(int(target["duration_seconds"]))
    ArtifactManifest(ProjectArtifactManifestAdapter(project_path)).register(
        ArtifactKey.episode_video(1, unit_id),
        artifact_path=f"reference_videos/{unit_id}.mp4",
        basis=compose_video_artifact_basis(visual=visual, speech=speech, duration=duration),
    )


def _seed_second_unit(reference_videos_client: TestClient) -> str:
    resp = reference_videos_client.post(
        "/api/v1/projects/demo/reference-videos/episodes/1/units",
        json={"prompt": "镜头1：@酒馆 全景", "duration_seconds": 3},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["unit"]["unit_id"]


def _patch_batch_admission(
    monkeypatch: pytest.MonkeyPatch,
    *,
    durations: list[int],
    quote_amount: float | None = None,
    fail_enqueue_after: int | None = None,
    ignore_active_tasks: bool = False,
) -> None:
    """配置参考生视频批量的投影与报价边界；入队与在途任务默认走真实 SQLite 队列。"""

    from lib.generation import generation_queue_client as queue_client_mod
    from server.services.admission import video_batch_admission as admission_mod
    from server.services.admission.cost_estimation import VideoRequestQuote

    async def _quote(facts, _session_factory):
        if quote_amount is None:
            return None
        return VideoRequestQuote(
            amount=quote_amount,
            currency="USD",
            provider_id=facts.provider_id,
            model_id=facts.model_id,
            request_duration_seconds=facts.duration_seconds,
        )

    use_reference_projection(monkeypatch, _projection_with_durations(durations))
    monkeypatch.setattr(admission_mod, "quote_video_request", _quote)
    if ignore_active_tasks:

        async def _empty_active(**_kwargs):
            return []

        use_active_tasks_lookup(monkeypatch, _empty_active)

    if fail_enqueue_after is not None:
        real_enqueue = queue_client_mod.enqueue_task_only
        calls = 0

        async def _interrupting_enqueue(**kwargs):
            nonlocal calls
            if calls >= fail_enqueue_after:
                raise RuntimeError("queue unavailable")
            calls += 1
            return await real_enqueue(**kwargs)

        monkeypatch.setattr(queue_client_mod, "enqueue_task_only", _interrupting_enqueue)


def test_generate_batch_creates_the_whole_task_set_in_one_admission(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _seed_unit(reference_videos_client)
    second = _seed_second_unit(reference_videos_client)
    _patch_batch_admission(monkeypatch, durations=[3, 6, 9])

    resp = reference_videos_client.post(BATCH_ENDPOINT, json={})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["decision"] == "admitted"
    assert body["deduped"] is False
    assert len(body["task_ids"]) == 2
    assert [item["unit_id"] for item in body["units"]] == [first, second]
    assert all(item["admitted"] for item in body["units"])

    tasks = [_get_task(reference_videos_client, tid) for tid in body["task_ids"]]
    assert all(task is not None for task in tasks)
    persisted = [task for task in tasks if task is not None]
    assert len(_list_tasks(reference_videos_client)) == 2
    assert body["task_ids_by_unit"] == {task["resource_id"]: task["task_id"] for task in persisted}
    assert [task["resource_id"] for task in persisted] == [first, second]
    assert [task["provider_id"] for task in persisted] == [unit["projection"]["provider_id"] for unit in body["units"]]
    assert persisted[0]["payload"] == {
        "script_file": "episode_1.json",
        "reference_request_options": {},
    }
    assert persisted[0]["source"] == "webui"


def test_generate_batch_keeps_created_tasks_when_the_enqueue_is_interrupted(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """入队中断不撤销已创建的任务：它们是准入通过的完整付费单元，照常执行。"""

    first = _seed_unit(reference_videos_client)
    second = _seed_second_unit(reference_videos_client)
    _patch_batch_admission(monkeypatch, durations=[3, 6, 9], fail_enqueue_after=1)

    resp = reference_videos_client.post(BATCH_ENDPOINT, json={})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["decision"] == "admitted"
    tasks = _list_tasks(reference_videos_client)
    assert len(tasks) == 1
    assert tasks[0]["resource_id"] == first
    assert body["task_ids"] == [tasks[0]["task_id"]]
    assert body["task_ids_by_unit"] == {first: tasks[0]["task_id"]}
    assert [entry["unit_id"] for entry in body["enqueue_failures"]] == [second]
    problem = body["enqueue_failures"][0]["problem"]
    assert problem["code"] == "generation_enqueue_interrupted"
    assert problem["action"] == "retry"
    assert problem["message"]


def test_generate_batch_after_an_interruption_only_queues_what_never_reached_the_queue(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """下次「缺失即生成」只补没入队的那个：已建任务产出的成片是现行产物，不重复付费。"""

    first = _seed_unit(reference_videos_client)
    second = _seed_second_unit(reference_videos_client)
    with monkeypatch.context() as mp:
        _patch_batch_admission(mp, durations=[3, 6, 9], fail_enqueue_after=1)
        interrupted = reference_videos_client.post(BATCH_ENDPOINT, json={}).json()
    assert [entry["unit_id"] for entry in interrupted["enqueue_failures"]] == [second]
    first_task_id = interrupted["task_ids"][0]
    asyncio.run(reference_videos_client.queue.mark_task_succeeded(first_task_id, result={"ok": True}))
    _record_finished_clip(first)

    _patch_batch_admission(monkeypatch, durations=[3, 6, 9])

    resp = reference_videos_client.post(BATCH_ENDPOINT, json={})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["decision"] == "admitted"
    assert [item["unit_id"] for item in body["units"]] == [second]
    assert len(body["task_ids"]) == 1
    second_task = _get_task(reference_videos_client, body["task_ids"][0])
    assert second_task is not None
    assert second_task["resource_id"] == second
    assert body["enqueue_failures"] == []


def test_generate_batch_creates_zero_tasks_when_one_unit_is_blocked(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """一个单元有问题即整批不成立，另一个单元如实报告是被谁扣下的。"""

    first = _seed_unit(reference_videos_client)
    second = _seed_second_unit(reference_videos_client)
    _patch_batch_admission(monkeypatch, durations=[3, 6, 9])
    _enqueue_active_unit_task(reference_videos_client, second)
    before = _list_tasks(reference_videos_client)

    resp = reference_videos_client.post(BATCH_ENDPOINT, json={})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["decision"] == "blocked"
    assert body["task_ids"] == []
    assert _list_tasks(reference_videos_client) == before
    codes = {item["unit_id"]: [problem["code"] for problem in item["problems"]] for item in body["units"]}
    assert codes[second] == ["generation_active_task_conflict"]
    assert codes[first] == ["generation_batch_admission_withheld"]


def test_generate_batch_aggregates_the_confirmation_by_tier_then_enqueues_on_consent(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _seed_unit(reference_videos_client)
    second = _seed_second_unit(reference_videos_client)
    _patch_batch_admission(monkeypatch, durations=[4, 8], quote_amount=0.8)

    pending = reference_videos_client.post(BATCH_ENDPOINT, json={})

    assert pending.status_code == 200, pending.text
    body = pending.json()
    assert body["decision"] == "confirmation_required"
    assert body["task_ids"] == []
    assert _list_tasks(reference_videos_client) == []
    tiers = body["confirmation"]["tiers"]
    assert len(tiers) == 1
    assert tiers[0]["request_duration_seconds"] == 4
    assert tiers[0]["unit_count"] == 2
    assert sorted(tiers[0]["unit_ids"]) == sorted([first, second])
    assert tiers[0]["cost_amount"] == pytest.approx(1.6)
    assert tiers[0]["cost_currency"] == "USD"

    accepted = reference_videos_client.post(
        BATCH_ENDPOINT,
        json={"confirmed_request_durations": {first: 4, second: 4}},
    )

    assert accepted.status_code == 200, accepted.text
    accepted_body = accepted.json()
    assert accepted_body["decision"] == "admitted"
    assert accepted_body["deduped"] is False
    tasks = [_get_task(reference_videos_client, tid) for tid in accepted_body["task_ids"]]
    persisted = [task for task in tasks if task is not None]
    assert [task["resource_id"] for task in persisted] == [first, second]
    options = cast(dict[str, Any], persisted[0]["payload"])["reference_request_options"]
    assert options == {"confirmed_request_duration_seconds": 4}


PREVIEW_ENDPOINT = f"{BATCH_ENDPOINT}/preview"


def test_over_limit_reference_unit_is_excluded_from_quote_and_submission(reference_videos_client, monkeypatch):
    first = _seed_unit(reference_videos_client)
    second = _seed_second_unit(reference_videos_client)
    refused_url = f"/api/v1/projects/demo/reference-videos/episodes/1/units/{first}"
    assert reference_videos_client.patch(refused_url, json={"prompt": "@[酒馆] @[张三]"}).is_success
    _patch_batch_admission(monkeypatch, durations=[3, 6, 9], quote_amount=0.8)
    use_reference_projection(monkeypatch, fake_reference_request_projector(durations=(3, 6, 9), max_reference_images=1))
    preview = reference_videos_client.post(PREVIEW_ENDPOINT, json={}).json()
    assert preview["decision"] == "admitted"
    refused = next(unit for unit in preview["units"] if unit["unit_id"] == first)
    assert refused["problems"][0]["code"] == "video_reference_images_exceeded"
    assert "张三" in refused["problems"][0]["message"]
    assert preview["estimated_cost"]["USD"] == pytest.approx(0.8)
    assert _list_tasks(reference_videos_client) == []

    submitted = reference_videos_client.post(BATCH_ENDPOINT, json={})
    assert submitted.status_code == 200
    tasks = _list_tasks(reference_videos_client)
    assert [task["resource_id"] for task in tasks] == [second]


def test_preview_batch_counts_units_without_a_quote_instead_of_guessing(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_unit(reference_videos_client)
    _seed_second_unit(reference_videos_client)
    _patch_batch_admission(monkeypatch, durations=[3, 6, 9])

    body = reference_videos_client.post(PREVIEW_ENDPOINT, json={}).json()

    assert body["decision"] == "admitted"
    assert body["estimated_cost"] is None
    assert body["unpriced_count"] == 2
    assert _list_tasks(reference_videos_client) == []


def test_generate_batch_partial_consent_still_creates_nothing(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只确认了一半的档位不算通过：剩下那个仍在等用户拍板。"""

    first = _seed_unit(reference_videos_client)
    second = _seed_second_unit(reference_videos_client)
    _patch_batch_admission(monkeypatch, durations=[4, 8], quote_amount=0.8)

    resp = reference_videos_client.post(BATCH_ENDPOINT, json={"confirmed_request_durations": {first: 4}})

    body = resp.json()
    assert body["decision"] == "confirmation_required"
    assert _list_tasks(reference_videos_client) == []
    assert body["confirmation"]["tiers"][0]["unit_ids"] == [second]


def test_generate_batch_repeating_an_admitted_request_reports_dedup(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """重复提交不产生第二批任务：真实 SQLite 队列去重命中即如实报告。"""

    _seed_unit(reference_videos_client)
    _patch_batch_admission(monkeypatch, durations=[3, 6, 9], ignore_active_tasks=True)

    first = reference_videos_client.post(BATCH_ENDPOINT, json={})
    second = reference_videos_client.post(BATCH_ENDPOINT, json={})

    assert first.json()["deduped"] is False
    assert second.json()["deduped"] is True
    assert first.json()["task_ids"] == second.json()["task_ids"]
    assert len(_list_tasks(reference_videos_client)) == 1


def test_generate_batch_regenerates_a_unit_whose_recorded_clip_is_gone(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """旧 schema 项目里剧本仍登记着成片路径、文件却已被删：该 unit 判为缺失重新入队。"""

    first = _seed_unit(reference_videos_client)
    second = _seed_second_unit(reference_videos_client)
    _patch_batch_admission(monkeypatch, durations=[3, 6, 9])

    from lib.project.project_manager import ProjectManager
    from server.routers.generation import reference_videos as router_mod

    pm: ProjectManager = router_mod.get_project_manager()
    script = pm.load_script("demo", "scripts/episode_1.json")
    for unit in script["video_units"]:
        if unit["unit_id"] == first:
            unit["generated_assets"] = {"video_clip": f"reference_videos/{first}.mp4"}
    pm.save_script("demo", script, "scripts/episode_1.json")
    assert not (pm.get_project_path("demo") / "reference_videos" / f"{first}.mp4").exists()

    resp = reference_videos_client.post(BATCH_ENDPOINT, json={})

    body = resp.json()
    assert body["decision"] == "admitted"
    assert sorted(item["unit_id"] for item in body["units"]) == sorted([first, second])
    assert sorted(task["resource_id"] for task in _list_tasks(reference_videos_client)) == sorted([first, second])


def test_generate_batch_creates_zero_tasks_when_one_artifact_state_is_unreadable(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """产物状态读不出的 unit 属于这次请求：它带着自己的问题进准入，整批停下，健康的 unit 不计费。"""

    from lib.artifacts.artifact_manifest import ArtifactBlocker, ArtifactStatus
    from lib.generation.generation_result import GenerationCandidate, GenerationTargetState
    from server.routers.generation import reference_videos as router_mod

    first = _seed_unit(reference_videos_client)
    second = _seed_second_unit(reference_videos_client)
    _patch_batch_admission(monkeypatch, durations=[3, 6, 9])

    resolve_targets = router_mod.resolve_reference_batch_targets

    def _one_unavailable(**kwargs: Any):
        targets, selection, states = resolve_targets(**kwargs)
        blocked = GenerationTargetState(
            candidate=GenerationCandidate(unit_id=second),
            status=ArtifactStatus.BLOCKED,
            blocker=ArtifactBlocker(code="artifact_manifest_unreadable", path="", detail="侧车读不出"),
        )
        return (
            [unit for unit in targets if unit["unit_id"] != second],
            replace(selection, targets=(states[first],), unavailable=(blocked,)),
            states,
        )

    monkeypatch.setattr(router_mod, "resolve_reference_batch_targets", _one_unavailable)

    resp = reference_videos_client.post(BATCH_ENDPOINT, json={})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["decision"] == "blocked"
    assert body["task_ids"] == []
    assert _list_tasks(reference_videos_client) == []
    codes = {item["unit_id"]: [problem["code"] for problem in item["problems"]] for item in body["units"]}
    assert codes[second] == ["generation_artifact_state_unavailable"]
    assert codes[first] == ["generation_batch_admission_withheld"]


def test_generate_batch_reports_malformed_units_instead_of_shrinking_the_batch(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """缺 id、重复 id、脏 duration 的 unit 都进结论：把它们丢出目标集合，健康的 unit 会独自计费。"""

    from lib.project.project_manager import ProjectManager
    from server.routers.generation import reference_videos as router_mod

    first = _seed_unit(reference_videos_client)
    _patch_batch_admission(monkeypatch, durations=[3, 6, 9])

    pm: ProjectManager = router_mod.get_project_manager()
    script = pm.load_script("demo", "scripts/episode_1.json")
    healthy = next(unit for unit in script["video_units"] if unit["unit_id"] == first)
    script["video_units"] = [
        healthy,
        {**healthy, "unit_id": ""},
        {**healthy},
        {**healthy, "unit_id": "E1U9", "duration_seconds": "abc"},
    ]
    script_path = pm.get_project_path("demo") / "scripts" / "episode_1.json"
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    resp = reference_videos_client.post(BATCH_ENDPOINT, json={})

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["decision"] == "blocked"
    assert body["task_ids"] == []
    assert _list_tasks(reference_videos_client) == []
    codes = {item["unit_id"]: [problem["code"] for problem in item["problems"]] for item in body["units"]}
    invalid = [
        unit_id for unit_id, problem_codes in codes.items() if problem_codes == ["generation_unit_request_invalid"]
    ]
    assert len(invalid) == 3, codes
    assert codes[first] == ["generation_batch_admission_withheld"]


def test_generate_unit_rejects_a_path_like_unit_id(reference_videos_client: TestClient, tmp_path: Path):
    """unit_id 带路径分隔符时当场拒绝（400），不漏到执行层拼产物路径时才失败。"""
    script_path = tmp_path / "projects" / "demo" / "scripts" / "episode_1.json"
    script = json.loads(script_path.read_text(encoding="utf-8"))
    script["video_units"] = [{"unit_id": "a\\b", "text": "镜头平移", "duration_seconds": 3}]
    script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    resp = reference_videos_client.post("/api/v1/projects/demo/reference-videos/episodes/1/units/a%5Cb/generate")
    assert resp.status_code == 400, resp.text
    assert _list_tasks(reference_videos_client) == []


def test_prompt_preview_renders_draft_with_projected_references_without_saving(
    reference_videos_client: TestClient, monkeypatch: pytest.MonkeyPatch
):

    use_reference_projection(monkeypatch, fake_reference_request_projector(durations=(3, 6, 9), max_reference_images=1))
    uid = _seed_unit(reference_videos_client)
    url = f"/api/v1/projects/demo/reference-videos/episodes/1/units/{uid}"
    draft = "@[酒馆] 门口，@[张三] 推开门。"
    response = reference_videos_client.post(f"{url}/prompt-preview", json={"prompt": draft})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unavailable_code"] == "video_reference_images_exceeded"
    assert body["text"] is None
    assert "张三" in body["unavailable"]
    saved = reference_videos_client.get("/api/v1/projects/demo/reference-videos/episodes/1/units").json()
    assert saved["units"][0]["text"] == "镜头1：@张三 推门"

    reference_videos_client.patch(url, json={"prompt": draft})
    refused = reference_videos_client.get(f"{url}/duration-precheck")
    assert refused.status_code == 400
    problem = refused.json()["detail"]["problems"][0]
    assert problem["code"] == body["unavailable_code"]
    assert problem["blocking"]
    assert problem["message"] == body["unavailable"]


def test_prompt_preview_requires_authentication(reference_videos_client: TestClient):
    cast(FastAPI, reference_videos_client.app).dependency_overrides.pop(get_current_user)
    response = reference_videos_client.post(
        "/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1/prompt-preview", json={"prompt": "正文"}
    )
    assert response.status_code == 401


def test_pending_authoring_reference_unit_blocks_preview_batch_and_single_until_prompt_saved(
    reference_videos_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    """pending_authoring=True 的参考生视频单元（含非空规划正文）在预览、批量提交与单条生成均被阻断；
    仅改无关字段不解除，手动保存正文后清除标记并恢复合法生成。
    """
    from server.routers.generation import reference_videos as router_mod

    pm = router_mod.get_project_manager()
    script = pm.load_script("demo", "scripts/episode_1.json")
    script["video_units"] = [
        {
            "unit_id": "E1U1",
            "text": "规划阶段的短文本",
            "duration_seconds": 4,
            "pending_authoring": True,
            "generated_assets": {},
        },
        {
            "unit_id": "E1U2",
            "text": "历史已编写合法单元",
            "duration_seconds": 4,
            "generated_assets": {},
        },
    ]
    pm.save_script("demo", script, "scripts/episode_1.json")

    _patch_batch_admission(monkeypatch, durations=[4])

    preview = reference_videos_client.post(f"{BATCH_ENDPOINT}/preview", json={})
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["decision"] == "blocked"
    by_id = {u["unit_id"]: u for u in preview_body["units"]}
    assert by_id["E1U1"]["admitted"] is False
    assert [p["code"] for p in by_id["E1U1"]["problems"]] == ["script_prompt_pending"]
    assert by_id["E1U2"]["withheld"] is True

    submit = reference_videos_client.post(BATCH_ENDPOINT, json={})
    assert submit.status_code == 200, submit.text
    submit_body = submit.json()
    assert submit_body["decision"] == "blocked"
    assert submit_body["task_ids"] == []
    assert _list_tasks(reference_videos_client) == []

    precheck = reference_videos_client.get(
        "/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1/duration-precheck"
    )
    assert precheck.status_code == 409, precheck.text
    single = reference_videos_client.post(
        "/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1/generate",
        json={},
    )
    assert single.status_code == 409, single.text
    assert _list_tasks(reference_videos_client) == []

    unrelated = reference_videos_client.patch(
        "/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1",
        json={"note": "仅改备注"},
    )
    assert unrelated.status_code == 200, unrelated.text
    assert unrelated.json()["unit"].get("pending_authoring") is True
    assert (
        reference_videos_client.post(
            "/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1/generate",
            json={},
        ).status_code
        == 409
    )

    authored = reference_videos_client.patch(
        "/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1",
        json={"prompt": "完整视觉层提示词：中景镜头推进。"},
    )
    assert authored.status_code == 200, authored.text
    assert authored.json()["unit"].get("pending_authoring", False) is False

    preview_after = reference_videos_client.post(f"{BATCH_ENDPOINT}/preview", json={})
    assert preview_after.status_code == 200, preview_after.text
    assert preview_after.json()["decision"] == "admitted"

    single_after = reference_videos_client.post(
        "/api/v1/projects/demo/reference-videos/episodes/1/units/E1U1/generate",
        json={},
    )
    assert single_after.status_code == 202, single_after.text
    queued_items = _list_tasks(reference_videos_client)
    assert len(queued_items) == 1
    assert queued_items[0]["resource_id"] == "E1U1"
