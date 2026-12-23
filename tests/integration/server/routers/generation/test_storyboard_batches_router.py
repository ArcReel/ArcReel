"""单项、批量和导出补片的估算、提交与跨宿主回执。

使用真实项目、产物清单、队列与供应商配置；分镜图费用按测试数据库中的各通道单价计算。
"""

import json
import unicodedata
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx2
import pytest
from fastapi import FastAPI
from hypothesis import example, given
from hypothesis import strategies as st

from lib.artifacts.artifact_activation import register_current_resource_artifact
from lib.artifacts.artifact_currency import resolve_current_artifact_target
from lib.artifacts.artifact_manifest import ArtifactKey, ProjectArtifactManifestAdapter
from lib.custom_provider import make_provider_id
from lib.db.base import DEFAULT_USER_ID
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.generation.generation_queue import GenerationQueue
from lib.project.project_manager import ProjectManager
from server.agent_runtime.authorization import SessionPermissions
from server.agent_runtime.driver import ApprovalResolution
from server.agent_toolset.toolset import tool_risk
from server.http.error_handlers import register_error_handlers
from server.routers.generation import storyboard_batches
from server.routers.projects import edit_timelines
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.factories import image_bytes
from tests.fakes import bind_session_factory, use_generation_queue, use_project_manager

PROJECT = "demo"
BASE = f"/api/v1/projects/{PROJECT}/generation"


@pytest.fixture
def board_projects(tmp_path: Path) -> ProjectManager:
    return _create_projects(tmp_path)


def _create_projects(tmp_path: Path) -> ProjectManager:
    manager = ProjectManager(tmp_path / "projects")
    manager.create_project(PROJECT)
    manager.create_project_metadata(PROJECT, "Demo", content_mode="narration")
    return manager


@pytest.fixture
async def board_queue(session_factory, board_projects: ProjectManager) -> GenerationQueue:
    return await _create_queue(session_factory, board_projects)


async def _create_queue(session_factory, board_projects: ProjectManager) -> GenerationQueue:
    generation_queue = GenerationQueue(session_factory=session_factory, project_manager=board_projects)
    await generation_queue.acquire_or_renew_worker_lease(name="default", owner_id="worker-a", ttl_seconds=60)
    return generation_queue


@pytest.fixture
async def board_client(
    session_factory, board_projects: ProjectManager, board_queue: GenerationQueue, monkeypatch
) -> AsyncGenerator[httpx2.AsyncClient]:
    async with _open_board_client(session_factory, board_projects, board_queue, monkeypatch) as client:
        yield client


@asynccontextmanager
async def _open_board_client(
    session_factory, board_projects, board_queue, monkeypatch
) -> AsyncGenerator[httpx2.AsyncClient]:
    async with session_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="Images",
            discovery_format="openai",
            base_url="https://api.example.com",
            api_key="test",
            models=[
                {
                    "model_id": "text-image",
                    "display_name": "Text image",
                    "endpoint": "openai-images-generations",
                    "entry_binding": "alibaba/wan2.7-image",
                },
                {
                    "model_id": "edit-image",
                    "display_name": "Edit image",
                    "endpoint": "openai-images-edits",
                    "entry_binding": "alibaba/wan2.7-image",
                    "multiplier": 2.0,
                },
            ],
        )
        provider_id = make_provider_id(provider.id)
        await session.commit()
    board_projects.update_project(
        PROJECT,
        lambda project: project.update(
            {
                "image_provider_t2i": f"{provider_id}/text-image",
                "image_provider_i2i": f"{provider_id}/edit-image",
            }
        ),
    )

    use_project_manager(monkeypatch, board_projects)
    use_generation_queue(monkeypatch, board_queue)
    bind_session_factory(monkeypatch, session_factory)
    app = FastAPI()
    register_error_handlers(app)
    override_auth(app)
    app.include_router(storyboard_batches.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    app.include_router(edit_timelines.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="http://test") as http:
        yield http


def _segment(segment_id: str, **overrides: object) -> dict:
    segment: dict = {
        "segment_id": segment_id,
        "novel_text": "黄昏时分，风吹过村口。",
        "image_prompt": "村口黄昏",
        "video_prompt": "镜头平移",
        "duration_seconds": 4,
        "generated_assets": {},
    }
    segment.update(overrides)
    return segment


def _write_episode(board_projects: ProjectManager, segments: list[dict]) -> None:
    scripts = board_projects.get_project_path(PROJECT) / "scripts"
    scripts.mkdir(exist_ok=True)
    script = {"episode": 1, "title": "第一集", "content_mode": "narration", "segments": segments}
    (scripts / "episode_1.json").write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")
    board_projects.add_episode(PROJECT, 1, "第一集", "scripts/episode_1.json")


def _with_storyboard(board_projects: ProjectManager, segment_id: str) -> dict:
    relative_path = f"storyboards/scene_{segment_id}.png"
    path = board_projects.get_project_path(PROJECT) / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(relative_path.encode("utf-8"))
    return _segment(segment_id, generated_assets={"storyboard_image": relative_path})


def _claim_storyboard(board_projects: ProjectManager, segment_id: str) -> None:
    project_dir = board_projects.get_project_path(PROJECT)
    key = ArtifactKey.episode_storyboard(1, segment_id)
    entry = resolve_current_artifact_target(project_dir, key)
    assert entry is not None
    ProjectArtifactManifestAdapter(project_dir).put_entry(key, entry)


async def test_storyboard_preview_lists_targets_skips_and_cost_without_queueing(
    board_client: httpx2.AsyncClient, board_projects: ProjectManager, board_queue: GenerationQueue
) -> None:
    _write_episode(
        board_projects,
        [_segment("E1S01"), _segment("E1S02"), _segment("E1S03", image_prompt=None)],
    )

    args = {"scope": "batch", "action": "storyboard", "episode_id": 1}
    response = await board_client.post(f"{BASE}/estimate", json=args)

    assert response.status_code == 200
    body = response.json()
    assert body["targets"] == [{"unit_id": "E1S01", "kind": "new"}, {"unit_id": "E1S02", "kind": "new"}]
    assert body["skipped"] == [
        {"unit_id": "E1S03", "reason": "script_prompt_pending", "params": {"segment_id": "E1S03"}}
    ]
    assert body["estimated_cost"] == {"CNY": pytest.approx(0.2 * 2)}
    assert body["unpriced_count"] == 0
    tasks = await board_queue.get_active_tasks_for_resources(
        project_name=PROJECT,
        task_type="storyboard",
        resource_ids=["E1S01", "E1S02"],
        script_file="episode_1.json",
        user_id=DEFAULT_USER_ID,
    )
    assert tasks == []

    submitted = await board_client.post(f"{BASE}/submit", json=args)
    batch = submitted.json()["generation_batch"]
    assert [(m["unit_id"], m["receipt"]) for m in batch["members"]] == [
        ("E1S01", "submitted"),
        ("E1S02", "submitted"),
        ("E1S03", "blocked"),
    ]
    assert all(m["task"]["batch_id"] == batch["batch_id"] for m in batch["members"][:2])


@asynccontextmanager
async def _storyboard_example(example_database):
    with TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as patch:
        root = Path(directory)
        projects = _create_projects(root)
        async with example_database(root / "queue.sqlite3") as sessions:
            queue = await _create_queue(sessions, projects)
            async with _open_board_client(sessions, projects, queue, patch) as client:
                yield client, projects, queue


@pytest.mark.invariant
@given(first_blocked=st.booleans(), explicit_t2i=st.booleans(), segment_break=st.booleans())
@example(first_blocked=True, explicit_t2i=False, segment_break=False)
@example(first_blocked=True, explicit_t2i=True, segment_break=False)
async def test_storyboard_tasks_are_independent_of_predecessor_admission(
    example_database, first_blocked, explicit_t2i, segment_break
):
    from lib.config.resolver import ConfigResolver
    from server.agent_toolset.declaration import invoke_declaration
    from server.agent_toolset.media_generation import SUBMIT_GENERATION
    from server.services.runtime import CallerContext, ProjectScope, Services

    async with _storyboard_example(example_database) as (client, projects, queue):
        project = projects.load_project(PROJECT)
        first = _segment("E1S05", image_model=project["image_provider_i2i"] if first_blocked else None)
        second = _segment(
            "E1S06", image_model=project["image_provider_t2i"] if explicit_t2i else None, segment_break=segment_break
        )
        _write_episode(projects, [first, second])
        args = {"scope": "batch", "action": "storyboard", "episode_id": 1}
        quote = (await client.post(f"{BASE}/estimate", json=args)).json()
        sessions = queue.session_factory
        outcome = await invoke_declaration(
            SUBMIT_GENERATION,
            {"target": "storyboards", "episode_id": 1},
            ProjectScope(PROJECT, projects.data_root),
            CallerContext(DEFAULT_USER_ID, "mcp"),
            Services(projects, ConfigResolver(sessions), queue, sessions),
        )
        assert outcome.problem is None
        tasks = await queue.get_active_tasks_for_resources(
            project_name=PROJECT, task_type="storyboard", resource_ids=["E1S05", "E1S06"], script_file="episode_1.json"
        )
    if first_blocked:
        expected = {"E1S06": 0.2}
        provider, model = project["image_provider_i2i"].split("/", 1)
        skipped = [
            {
                "unit_id": "E1S05",
                "reason": "image_capability_missing_t2i",
                "params": {"provider": provider, "model": model},
            }
        ]
    else:
        expected = {"E1S05": 0.2, "E1S06": 0.2}
        skipped = []
    assert quote["skipped"] == skipped
    assert quote["targets"] == [{"unit_id": key, "kind": "new"} for key in expected]
    assert quote["estimated_cost"] == {"CNY": pytest.approx(sum(expected.values()))}
    assert {m.unit_id: m.receipt for m in outcome.value.members} == {
        key: "submitted" if key in expected else "blocked" for key in ("E1S05", "E1S06")
    }
    assert sorted(task["resource_id"] for task in tasks) == sorted(expected)
    assert all(task["dependency_task_id"] is None for task in tasks)


@pytest.mark.parametrize("explicit", [True, False])
async def test_grid_approval_quotes_admitted_groups(board_client, board_projects, board_queue, explicit):
    model = board_projects.load_project(PROJECT)["image_provider_t2i"]
    _write_episode(board_projects, [_segment("E1S01"), _segment("E1S02", image_model=model, image_prompt=None)])
    ids = ["E1S01", "E1S02"]
    args = {
        "target": "storyboards",
        "episode_id": 1,
        "storyboard_method": "grid",
        **({"unit_ids": ids, "force": True} if explicit else {}),
    }
    prompts = []

    async def deny(request):
        prompts.append(request.estimate_request)
        return ApprovalResolution(decision="deny")

    permissions = SessionPermissions(mode="approval-required", prompt=deny)
    risk = tool_risk("submit_generation", args)
    assert risk is not None
    assert await permissions.authorize("session", "call", "submit_generation", args, risk)
    [request] = prompts
    quote = (await board_client.post(f"{BASE}/estimate", json=request)).json()
    assert quote["calls"] == [{"unit_ids": ["E1S01"]}]
    assert quote["estimated_cost"] == {"CNY": pytest.approx(0.2)}
    assert quote["blocked"] == [
        {
            "unit_id": "E1S02",
            "reason": "script_prompt_pending",
            "params": {"pending_ids": ["E1S02"], "segment_id": "E1S02"},
        }
    ]

    _write_episode(board_projects, [_segment("E1S01"), _segment("E1S02", image_model=model)])
    retry = (await board_client.post(f"{BASE}/estimate", json=request)).json()
    assert retry["calls"] == [{"unit_ids": ["E1S01"]}, {"unit_ids": ["E1S02"]}]
    assert retry["estimated_cost"] == {"CNY": pytest.approx(0.4)}
    assert (await board_queue.list_tasks(project_name=PROJECT))["total"] == 0


async def test_grid_model_rejection_reports_previous_and_missing_storyboards(board_client, board_projects):
    model = board_projects.load_project(PROJECT)["image_provider_i2i"]
    old = _with_storyboard(board_projects, "E1S01")
    _write_episode(board_projects, [dict(old, image_model=model), _segment("E1S02", image_model=model)])
    _claim_storyboard(board_projects, "E1S01")
    args = {
        "scope": "batch",
        "action": "storyboard",
        "episode_id": 1,
        "storyboard_method": "grid",
        "unit_ids": ["E1S01", "E1S02"],
        "force": True,
    }
    batch = (await board_client.post(f"{BASE}/submit", json=args)).json()["generation_batch"]
    previous, missing = batch["generation_result"]["items"]
    assert all(item["problem"]["code"] == "image_capability_missing_t2i" for item in (previous, missing))
    assert (previous["artifact_key"], previous["artifact_path"], previous["artifact_status"]) == (
        ArtifactKey.episode_storyboard(1, "E1S01").encode(),
        "storyboards/scene_E1S01.png",
        "current",
    )
    assert (missing["artifact_path"], missing["artifact_status"]) == (None, "missing")


@pytest.mark.parametrize("also_block_tail", [False, True])
async def test_grid_quote_matches_filtered_submission_even_when_only_group_boundaries_change(
    board_client, board_projects, board_queue, also_block_tail
):
    # 文生图每张最多 25 镜，带参考图时降到 9 镜。每个超限的 7 镜块都会从提交选区中扣除。
    async with board_queue.session_factory() as session:
        [(_, [text, edit])] = await CustomProviderRepository(session).list_providers_with_models()
        text.entry_binding = "alibaba/wan2.7-image-pro"
        edit.capability_overrides = {"max_reference_images": 4}
        await session.commit()
    ids = [f"E1S{i:02}" for i in range(1, 51)]
    blocked = ids[18:25] + (ids[43:] if also_block_tail else [])
    roles = {key: {"description": key, "character_sheet": f"characters/{key}.png"} for key in [ids[0], *blocked]}
    board_projects.update_project(
        PROJECT,
        lambda project: project.update(
            characters=roles,
            model_settings={
                project["image_provider_t2i"]: {"resolution": "4K"},
                project["image_provider_i2i"]: {"resolution": "2K"},
            },
        ),
    )
    root = board_projects.get_project_path(PROJECT)
    for name, role in roles.items():
        (root / role["character_sheet"]).write_bytes(image_bytes())
        assert register_current_resource_artifact(root, resource_type="characters", resource_id=name)
    _write_episode(board_projects, [_segment(key, characters_in_segment=[key] if key in roles else []) for key in ids])
    args = {"scope": "batch", "action": "storyboard", "storyboard_method": "grid", "episode_id": 1}
    quote = (await board_client.post(f"{BASE}/estimate", json={**args, "unit_ids": ids})).json()
    selected = [row["unit_id"] for row in quote["targets"]]
    assert selected == [key for key in ids if key not in blocked]
    assert [row["unit_id"] for row in quote["skipped"]] == blocked
    batch = (await board_client.post(f"{BASE}/submit", json={**args, "unit_ids": selected})).json()["generation_batch"]
    assert all(member["receipt"] == "submitted" for member in batch["members"])
    tasks = (await board_queue.list_tasks(project_name=PROJECT, task_type="grid"))["items"]
    groups = {task["task_id"]: task["payload"]["scene_ids"] for task in tasks}
    assert sorted(groups.values()) == sorted(call["unit_ids"] for call in quote["calls"])
    assert quote["estimated_cost"] == {"CNY": pytest.approx(0.4 + 3 * 0.5)}

    # API 客户端也可重提原始全选。在途匹配须按同一份可执行分组判断。
    again = (await board_client.post(f"{BASE}/submit", json={**args, "unit_ids": ids})).json()["generation_batch"]
    assert {m["unit_id"]: m["task_id"] for m in again["members"] if m["receipt"] == "existing"} == {
        key: task for task, keys in groups.items() for key in keys
    }
    assert {m["unit_id"] for m in again["members"] if m["receipt"] == "blocked"} == set(blocked)


async def test_grid_charges_once_for_selected_missing_shots_and_reuses_the_same_task(
    board_client, board_projects, board_queue
):
    _write_episode(
        board_projects,
        [_segment("E1S01"), _with_storyboard(board_projects, "E1S02"), _segment("E1S03"), _segment("E1S04")],
    )
    _claim_storyboard(board_projects, "E1S02")
    args = {
        "scope": "batch",
        "action": "storyboard",
        "episode_id": 1,
        "storyboard_method": "grid",
        "unit_ids": ["E1S01", "E1S02", "E1S03"],
    }
    quote = (await board_client.post(f"{BASE}/estimate", json=args)).json()
    assert quote["calls"] == [{"unit_ids": ["E1S01", "E1S03"]}]
    assert quote["estimated_cost"] == {"CNY": pytest.approx(0.2)}
    assert quote["skipped"] == [{"unit_id": "E1S02", "reason": "reuse"}]
    first = (await board_client.post(f"{BASE}/submit", json=args)).json()["generation_batch"]["members"]
    assert [m["unit_id"] for m in first] == ["E1S01", "E1S03"]
    assert first[0]["task_id"]
    assert first[0]["task_id"] == first[1]["task_id"]
    assert (await board_client.post(f"{BASE}/estimate", json=args)).json()["calls"] == []
    again = (await board_client.post(f"{BASE}/submit", json=args)).json()["generation_batch"]["members"]
    assert [(m["receipt"], m["task_id"]) for m in again] == [("existing", first[0]["task_id"])] * 2
    _write_episode(
        board_projects,
        [
            _segment("E1S01", image_prompt="暴雨夜"),
            _with_storyboard(board_projects, "E1S02"),
            _segment("E1S03"),
            _segment("E1S04"),
        ],
    )
    changed = (await board_client.post(f"{BASE}/submit", json=args)).json()["generation_batch"]["members"]
    assert [(m["unit_id"], m["receipt"], m["problem"]["code"], m["problem"]["params"]["task_id"]) for m in changed] == [
        ("E1S01", "conflict", "generation_active_task_conflict", first[0]["task_id"]),
        ("E1S03", "conflict", "generation_active_task_conflict", first[0]["task_id"]),
    ]

    task_id = first[0]["task_id"]
    await board_queue.cancel_task(task_id)
    request = {"task_ids": [task_id, task_id]}
    batches = (await board_client.post(f"{BASE}/batches", json=request)).json()
    assert len({row["batch_id"] for row in batches}) == len(batches) == 2
    for row in batches:
        assert row["done"]
        assert row["counts"]["cancelled"] == 2
        assert [m["unit_id"] for m in row["members"]] == ["E1S01", "E1S03"]
    assert (await board_client.post("/api/v1/projects/other/generation/batches", json=request)).json() == []


async def test_video_without_model_is_not_quoted_as_executable(board_client, board_projects):
    _write_episode(board_projects, [_with_storyboard(board_projects, "E1S01"), _segment("E1S02")])
    _claim_storyboard(board_projects, "E1S01")
    body = (
        await board_client.post(
            f"{BASE}/estimate",
            json={
                "scope": "batch",
                "action": "video",
                "episode_id": 1,
            },
        )
    ).json()
    assert body["targets"] == []
    assert {item["unit_id"] for item in body["skipped"] if item["reason"]} == {"E1S01", "E1S02"}
    assert body["unpriced_count"] == 0


async def test_submission_distinguishes_repeated_and_changed_input(board_client, board_projects, board_queue):
    _write_episode(board_projects, [_segment("E1S01")])
    request = {"scope": "single", "action": "storyboard", "episode_id": 1, "unit_ids": ["E1S01"]}

    async def submit():
        response = await board_client.post(f"{BASE}/submit", json=request)
        assert response.status_code == 200
        return response.json()["generation_batch"]["members"][0]

    first = await submit()
    assert first["receipt"] == "submitted"
    from lib.config.resolver import ConfigResolver
    from server.agent_toolset.declaration import invoke_declaration
    from server.agent_toolset.media_generation import SUBMIT_GENERATION
    from server.services.runtime import CallerContext, ProjectScope, Services

    outcome = await invoke_declaration(
        SUBMIT_GENERATION,
        request,
        ProjectScope(PROJECT, board_projects.data_root),
        CallerContext(DEFAULT_USER_ID, "mcp"),
        Services(board_projects, ConfigResolver(board_queue.session_factory), board_queue, board_queue.session_factory),
    )
    assert outcome.problem is None
    repeated = outcome.value.members[0].model_dump()
    assert repeated["receipt"] == "existing"
    assert repeated["task_id"] == first["task_id"]
    from lib.generation.generation_queue import ActiveTaskRequestConflict

    with pytest.raises(ActiveTaskRequestConflict) as editing:
        await board_queue.enqueue_task(
            project_name=PROJECT,
            task_type="image_edit",
            media_type="image",
            script_file="scripts/episode_1.json",
            resource_id="E1S01",
            payload={"resource_type": "storyboard", "prompt": "雨天"},
        )
    assert editing.value.existing_task_id == first["task_id"]
    board_projects.update_project(PROJECT, lambda p: p.update(style_description="watercolor"))
    conflict = await submit()
    assert conflict["receipt"] == "conflict"
    assert conflict["problem"]["params"]["task_id"] == first["task_id"]
    await board_queue.claim_next_task("image")
    await board_queue.mark_task_failed(first["task_id"], "failed")
    assert (await submit())["task_id"] != first["task_id"]


async def test_export_uses_selected_storyboard_versions_and_keeps_the_last_good_file(
    board_client, board_projects, board_queue
):
    from zipfile import ZipFile

    from lib.artifacts.artifact_currency import active_artifact_currency_resolver
    from lib.artifacts.version_manager import VersionManager
    from server.services.tasks.render_tasks import execute_render_task

    _write_episode(board_projects, [_segment("E1S01")])
    created = await board_client.post(
        f"/api/v1/projects/{PROJECT}/episodes/1/edit-timelines", json={"from": "script", "name": "初剪"}
    )
    timeline = created.json()["timeline"]["id"]
    route = f"/api/v1/projects/{PROJECT}/edit-timelines/{timeline}/storyboards/images"
    submit = route + "?revision=1"
    assert (await board_client.post(submit)).status_code == 409
    root = board_projects.get_project_path(PROJECT)
    versions = VersionManager(root)
    source = root / "storyboards/scene_E1S01.png"
    source.parent.mkdir(exist_ok=True)
    source.write_bytes(image_bytes(40))
    versions.add_version("storyboards", "E1S01", "", source_file=source, source="manual_upload")
    first = (await board_client.post(submit)).json()
    assert first["task_id"]
    target = first["generation_batch"]["members"][0]["task"]["target"]
    assert target == {"kind": "timeline", "timeline_id": timeline, "episode_id": 1, "version": 1}
    assert (await board_client.post(submit)).json()["task_id"] == first["task_id"]
    task = await board_queue.claim_next_task("render")
    result = await execute_render_task(task, projects=board_projects)
    await board_queue.mark_task_succeeded(task["task_id"], result)
    assert (await board_client.get(route)).json()["status"] == "current"
    batch = await board_queue.get_generation_batch(
        project_name=PROJECT,
        batch_id=first["generation_batch"]["batch_id"],
        resolver=active_artifact_currency_resolver(root, board_projects.load_project(PROJECT)),
    )
    assert batch.generation_result.items[0].artifact_status == "current"

    await board_client.post(submit)
    source.write_bytes(image_bytes(140))
    versions.add_version("storyboards", "E1S01", "", source_file=source, source="manual_upload")
    with pytest.raises(RuntimeError, match="storyboard_export_changed"):
        await execute_render_task(await board_queue.claim_next_task("render"), projects=board_projects)
    assert (await board_client.get(route)).json()["status"] == "stale"
    with ZipFile(root / first["artifact_path"]) as archive:
        assert archive.read(archive.namelist()[0]) == image_bytes(40)


async def test_export_counts_repeated_clips_once_and_accepts_unknown_price(
    board_client, board_projects, set_admission_video_request_facts
):
    from lib.edit_timeline import EditTimelineService, RevisionAuthor
    from lib.edit_timeline.operations import InsertClip
    from tests.factories import make_video_request_facts

    set_admission_video_request_facts(
        make_video_request_facts(provider_id="fake", model_id="fake-video", audio_switch_controllable=True)
    )
    _write_episode(board_projects, [_with_storyboard(board_projects, "E1S01"), _segment("E1S02")])
    _claim_storyboard(board_projects, "E1S01")
    timelines = EditTimelineService(board_projects)
    author = RevisionAuthor(kind="creator", user_id=DEFAULT_USER_ID)
    view = await timelines.create_from_script(PROJECT, episode=1, name="重复镜头", author=author)
    await timelines.edit(
        PROJECT,
        view.timeline.id,
        base_revision=1,
        summary="重复",
        author=author,
        operations=[InsertClip(op="insert", unit_id="E1S01", after="c1")],
    )
    args = {"scope": "export", "action": "video", "timeline_id": view.timeline.id}
    estimate = (await board_client.post(f"{BASE}/estimate", json=args)).json()
    assert len(estimate["gaps"]) == 3
    assert estimate["targets"] == [{"unit_id": "E1S01", "kind": "new"}], estimate
    assert estimate["unpriced_count"] == 1
    assert estimate["estimated_cost"] is None
    # 报价后第二镜也有了分镜图，但用户只确认了第一镜。剪辑修订没有变化。
    script = board_projects.get_project_path(PROJECT) / "scripts/episode_1.json"
    updated = json.loads(script.read_bytes())
    updated["segments"][1] = _with_storyboard(board_projects, "E1S02")
    script.write_text(json.dumps(updated), encoding="utf-8")
    _claim_storyboard(board_projects, "E1S02")
    assert len((await board_client.post(f"{BASE}/estimate", json=args)).json()["targets"]) == 2
    assert (await board_client.post(f"{BASE}/submit", json=args)).status_code == 422
    args.update(unit_ids=["E1S01"], revision=1)
    assert (await board_client.post(f"{BASE}/submit", json=args)).status_code == 409
    args["revision"] = 2
    batch = (await board_client.post(f"{BASE}/submit", json=args)).json()["generation_batch"]
    assert [(m["unit_id"], m["receipt"]) for m in batch["members"]] == [("E1S01", "submitted")]


async def test_asset_targets_are_unique_and_submit_rechecks_current_input(board_client, board_projects):
    board_projects.add_character(PROJECT, "Alice", "红衣")
    args = {"scope": "batch", "action": "asset", "unit_ids": ["character/Alice"] * 2}
    quote = (await board_client.post(f"{BASE}/estimate", json=args)).json()
    assert [row["unit_id"] for row in quote["targets"]] == ["character/Alice"]
    assert quote["estimated_cost"] == {"CNY": pytest.approx(0.2)}
    board_projects.update_project(PROJECT, lambda p: p["characters"]["Alice"].update(description=""))
    batch = (await board_client.post(f"{BASE}/submit", json=args)).json()["generation_batch"]
    (member,) = batch["members"]
    assert member["receipt"] == "blocked"
    assert member["problem"]["code"] == "asset_description_required"
    assert member["task"] is None


async def test_asset_type_estimate_stays_within_that_category(board_client, board_projects):
    board_projects.add_character(PROJECT, "Alice", "红衣")
    board_projects.add_prop(PROJECT, "Lamp", "铜灯")
    typed = (
        await board_client.post(
            f"{BASE}/estimate", json={"scope": "batch", "action": "asset", "asset_type": "character"}
        )
    ).json()
    whole = (await board_client.post(f"{BASE}/estimate", json={"scope": "batch", "action": "asset"})).json()
    assert [row["unit_id"] for row in typed["targets"]] == ["character/Alice"]
    assert typed["estimated_cost"] == {"CNY": pytest.approx(0.2)}
    assert [row["unit_id"] for row in whole["targets"]] == ["character/Alice", "prop/Lamp"]


async def test_named_asset_estimate_resolves_unicode_equivalent_names_once(board_client, board_projects):
    # 存量 key 是 NFD；审批卡按工具点名的 NFC 拼写报价，须对到同一个落盘对象，且等价拼写只算一次。
    stored = unicodedata.normalize("NFD", "Héro")
    board_projects.update_project(
        PROJECT,
        lambda p: p.update(
            {"characters": {stored: {"description": "旅人", "derivatives": {"雨夜": {"description": "淋雨"}}}}}
        ),
    )
    typed = unicodedata.normalize("NFC", "Héro")
    ids = [f"character/{typed}", f"character/{stored}", f"character/{typed}/雨夜", "character/Nobody"]
    quote = (
        await board_client.post(f"{BASE}/estimate", json={"scope": "batch", "action": "asset", "unit_ids": ids})
    ).json()
    # 衍生与本体同批，依赖批内本体照常报价；不存在的名字仍逐项报出，不会放宽成整批。
    assert [row["unit_id"] for row in quote["targets"]] == [f"character/{stored}", f"character/{stored}/雨夜"]
    assert quote["estimated_cost"] == {"CNY": pytest.approx(0.6)}
    assert [(row["unit_id"], row["reason"]) for row in quote["skipped"]] == [
        ("character/Nobody", "generation_unit_not_found")
    ]


@pytest.mark.parametrize(("kind", "resource"), [("character", "Alice"), ("character_derivative", "Alice/Rain")])
async def test_asset_batch_excludes_edit_occupancy_and_rechecks_before_submit(
    board_client, board_projects, board_queue, kind, resource
):
    board_projects.update_project(
        PROJECT,
        lambda p: p.update(
            characters={
                "Alice": {"description": "hero", "derivatives": {"Rain": {"description": "raincoat"}}},
                "Bob": {"description": "traveller"},
                "Eve": {"description": "pilot"},
            }
        ),
    )
    board_projects.add_prop(PROJECT, "Lamp", "铜灯")

    async def edit(target_type, name):
        await board_queue.enqueue_task(
            project_name=PROJECT,
            task_type="image_edit",
            media_type="image",
            resource_type=target_type,
            resource_id=name,
            provider_id="test",
        )

    await edit(kind, resource)
    args = {"scope": "batch", "action": "asset"}
    existing = await board_client.post(f"{BASE}/submit", json={**args, "unit_ids": ["character/Eve"]})
    existing_id = existing.json()["generation_batch"]["members"][0]["task_id"]
    quote = (await board_client.post(f"{BASE}/estimate", json=args)).json()
    assert [row["unit_id"] for row in quote["targets"]] == ["character/Bob", "prop/Lamp"]
    assert quote["estimated_cost"] == {"CNY": pytest.approx(0.4)}
    assert {row["unit_id"]: row["reason"] for row in quote["skipped"]} == {
        "character/Alice": "asset_resource_busy",
        "character/Alice/Rain": "asset_resource_busy",
        "character/Eve": "generating",
    }

    await edit("character", "Bob")
    batch = (await board_client.post(f"{BASE}/submit", json=args)).json()["generation_batch"]
    members = {member["unit_id"]: member for member in batch["members"]}
    for key in ("character/Alice", "character/Alice/Rain", "character/Bob"):
        assert members[key]["receipt"] == "blocked"
        assert members[key]["task_id"] is None
        assert members[key]["problem"]["code"] == "asset_resource_busy"
    assert members["character/Eve"]["receipt"] == "existing"
    assert members["character/Eve"]["task_id"] == existing_id
    assert members["prop/Lamp"]["receipt"] == "submitted"
    assert (await board_queue.list_tasks(project_name=PROJECT))["total"] == 4


async def test_blocked_owner_edit_occupancy_also_blocks_same_batch_derivative_regeneration(
    board_client, board_projects, board_queue
):
    board_projects.update_project(
        PROJECT,
        lambda p: p.update(
            characters={
                "Alice": {
                    "description": "hero",
                    "character_sheet": "characters/Alice.png",
                    "derivatives": {
                        "Rain": {"description": "raincoat"},
                        "Night": {"description": "cloak"},
                    },
                }
            }
        ),
    )
    root = board_projects.get_project_path(PROJECT)
    base_sheet = root / "characters/Alice.png"
    base_sheet.parent.mkdir(exist_ok=True)
    base_sheet.write_bytes(image_bytes(50))
    assert register_current_resource_artifact(root, resource_type="characters", resource_id="Alice")
    await board_queue.enqueue_task(
        project_name=PROJECT,
        task_type="image_edit",
        media_type="image",
        resource_type="character_derivative",
        resource_id="Alice/Rain",
        provider_id="test",
    )

    # 同批明确要求重生成本体与衍生 Night 时，本体因 Rain 编辑被阻断，Night 也不得绕过本体改用旧底图。
    joint = {
        "scope": "batch",
        "action": "asset",
        "unit_ids": ["character/Alice", "character/Alice/Night"],
        "force": True,
    }
    joint_quote = (await board_client.post(f"{BASE}/estimate", json=joint)).json()
    assert joint_quote["targets"] == []
    assert {row["unit_id"]: row["reason"] for row in joint_quote["skipped"]} == {
        "character/Alice": "asset_resource_busy",
        "character/Alice/Night": "asset_resource_busy",
    }

    # 仅点名衍生 Night 时，不涉及重生成本体，可直接使用已有底图且与 Rain 编辑互不冲突。
    solo = {"scope": "batch", "action": "asset", "unit_ids": ["character/Alice/Night"]}
    solo_quote = (await board_client.post(f"{BASE}/estimate", json=solo)).json()
    assert [row["unit_id"] for row in solo_quote["targets"]] == ["character/Alice/Night"]
    assert solo_quote["skipped"] == []
