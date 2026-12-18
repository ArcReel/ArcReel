import asyncio
import subprocess

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select

from arcreel_market_core.video_backend_contract import VideoGenerationResult
from lib.backends.image_backends.base import ImageGenerationResult, per_image_usage
from lib.config.service import ConfigService
from lib.db.models.api_call import ApiCall
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_worker import GenerationWorker
from lib.generation.user_events import subscribe_user_events
from lib.infra.ffmpeg import ffmpeg_executable
from lib.material.global_materials import list_global_materials
from lib.material.materials import list_project_materials
from server.http.auth import CurrentUserInfo, get_current_user
from server.routers import materials
from server.services.tasks.generation_tasks import execute_generation_task
from server.services.tasks.resume_executor import execute_resume_video_task
from tests.factories import image_bytes
from tests.fakes import use_generation_queue, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import seed_real_task_project


@pytest.fixture
def video_bytes(tmp_path):
    path = tmp_path / "provider.mp4"
    subprocess.run(
        [ffmpeg_executable(), "-loglevel", "error", "-f", "lavfi", "-i", "color=s=64x64:d=0.2", str(path)], check=True
    )
    return path.read_bytes()


@pytest.mark.parametrize("project", [None, "demo"])
@pytest.mark.parametrize(
    ("media", "model"), [("image", "agnes/agnes-image-2.5-flash"), ("video", "ark/doubao-seedance-2-0-260128")]
)
async def test_free_generation(project, media, model, tmp_path, monkeypatch, bound_db_factory, video_bytes):
    pm, path = seed_real_task_project(tmp_path)
    use_project_manager(monkeypatch, pm)
    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    use_generation_queue(monkeypatch, queue)
    provider, model_id = model.split("/")
    async with bound_db_factory() as session:
        await ConfigService(session).set_provider_config(provider, "api_key", "test")
        await session.commit()

    class Crash(BaseException):
        pass

    submitted = []
    resumed = []

    class Backend:
        async def reference_image_limit(self):
            return 8

        async def generate(self, request):
            if media == "image":
                await asyncio.to_thread(Image.new("RGB", (64, 64)).save, request.output_path)
                return ImageGenerationResult(request.output_path, provider, model_id)
            submitted.append(request.task_id)
            await queue.persist_provider_job_id(request.task_id, "job-" + request.task_id)
            row = await queue.get_task(request.task_id)
            assert row["execution_checkpoint_json"]["kind"] == "free_video_submit"
            assert row["execution_checkpoint_json"]["script_file"] is None
            if len(submitted) == 2:
                from lib.backends.http_status_errors import ArtifactDownloadError

                raise ArtifactDownloadError(detail="download interrupted")
            if project is None and len(submitted) == 1:
                raise Crash
            return await self.result(request)

        async def resume_video(self, job_id, request):
            resumed.append(job_id)
            return await self.result(request)

        async def result(self, request):
            await asyncio.to_thread(request.output_path.write_bytes, video_bytes)
            return VideoGenerationResult(request.output_path, provider, model_id, request.duration_seconds)

    async def assemble(spec):
        return Backend()

    monkeypatch.setattr("lib.generation.free_generation.assemble_" + media, assemble)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="test", role="admin")
    from server.routers.generation import tasks as tasks_router

    app.include_router(tasks_router.router, prefix="/api/v1")
    app.include_router(materials.router, prefix="/api/v1")
    worker = GenerationWorker(queue=queue, executor=execute_generation_task, resume_executor=execute_resume_video_task)
    url = "/api/v1/" + ("projects/demo/materials" if project else "materials/global") + "/generate"
    data = {"prompt": "sunset", "media_type": media, "model": model, "count": 4, "client_request_id": "request"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        estimate = await client.post(url + "/estimate", json=data)
        assert estimate.status_code == 200, estimate.text
        assert estimate.json()["total_calls"] == 4
        with subscribe_user_events("default") as events, subscribe_user_events("other") as other:
            stream = materials.user_stream(CurrentUserInfo(id="default", sub="test", role="admin"))
            assert (await anext(stream)).event == "ready"
            if project:
                from server.services.runtime import CallerContext
                from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool

                harness = ToolHarness(
                    project,
                    pm.data_root,
                    pm,
                    queue=queue,
                    caller=CallerContext(
                        "default", "session_mcp", session_id="material-session", tool_call_id="material-tool"
                    ),
                )
                args = {k: v for k, v in data.items() if k != "media_type"} | {"target": "free_" + media}
                denied = await run_declared_tool("submit_generation", harness, {**args, "scope": "global"})
                assert denied.problem
                quote = await run_declared_tool("estimate_generation", harness, args)
                assert quote.value["total_calls"] == 4
                receipt = (await run_declared_tool("submit_generation", harness, args)).value
                assert receipt["generation_batch"].project == project
                from lib.db.models.wakeup_delivery import AgentWakeupDelivery

                async with bound_db_factory() as session:
                    delivery = await session.scalar(
                        select(AgentWakeupDelivery).where(AgentWakeupDelivery.batch_id == receipt["batch_id"])
                    )
                    assert delivery.origin_session_id == "material-session"
                    assert delivery.tool_call_id == "material-tool"
            else:
                receipt = (await client.post(url, json=data)).json()
            assert len(receipt["tasks"]) == 4
            retry = (await client.post(url, json=data)).json()
            assert retry["batch_id"] == receipt["batch_id"]
            assert retry["deduped"]
            for index in range(4):
                task = await queue.claim_next_task(media)
                if media == "video" and project is None and not submitted:
                    with pytest.raises(Crash):
                        await worker._process_task(task, claimed_provider_id=provider)
                    worker = GenerationWorker(
                        queue=queue, executor=execute_generation_task, resume_executor=execute_resume_video_task
                    )
                    await worker._recovery.handle_orphans()
                    await worker._recovery.wait_dispatchers()
                    assert resumed == ["job-" + task["task_id"]]
                    assert submitted == [task["task_id"]]
                elif index == 3:
                    # Simulate a crash after publishing bytes but before committing task status.
                    published = await execute_generation_task(task, claimed_provider_id=provider)
                    await worker._recovery.handle_orphans()
                    await worker._recovery.wait_dispatchers()
                    assert (await queue.get_task(task["task_id"]))["result"] == published
                else:
                    await worker._process_task(task, claimed_provider_id=provider)
                if media == "video" and len(submitted) == 2:
                    app.state.generation_worker = worker
                    response = await client.post("/api/v1/tasks/" + task["task_id"] + "/retry-download")
                    assert response.status_code == 200, response.text
                    await worker._recovery.wait_dispatchers()
                    assert resumed[-1] == "job-" + task["task_id"]
                    assert len(submitted) == 2
                row = await queue.get_task(task["task_id"])
                assert row["status"] == "succeeded", row["error_message"]
            batch = await queue.get_generation_batch(project_name=project, batch_id=receipt["batch_id"])
            assert batch.done
            assert batch.counts.succeeded == 4
            if not project:
                actions = [events.get_nowait()["action"] for _ in range(events.qsize())]
                assert actions.count("task_succeeded") == actions.count("material_created") == 4
                async with asyncio.timeout(2):
                    while (event := await anext(stream)).data["action"] != "task_succeeded":
                        assert event.event == "change"
                    assert event.data["entity_id"] in {t["task_id"] for t in receipt["tasks"]}
            await stream.aclose()
            assert other.empty()
        library = url.removesuffix("/generate")
        saved = (await client.get(library)).json()["items"][0]
        renamed = await client.patch(f"{library}/{saved['id']}", json={"name": "Horizon"})
        assert renamed.is_success
        matches = await client.get(library, params={"q": "SUNSET", "limit": 1})
        assert matches.json()["total"] == 4
        assert (await client.get(library, params={"q": "missing"})).json()["total"] == 0
        again = (await client.post(url, json={**data, "client_request_id": "again"})).json()
        assert again["batch_id"] != receipt["batch_id"]
        if not project:
            listed = await client.get("/api/v1/tasks?scope=global")
            assert listed.json()["total"] == 8
            first = again["tasks"][0]["task_id"]
            assert (await client.post(f"/api/v1/tasks/{first}/cancel")).status_code == 200
            assert (await client.get(f"/api/v1/tasks/{first}")).json()["task"]["status"] == "cancelled"
            status = await client.get("/api/v1/materials/global/batches/" + again["batch_id"])
            assert status.json()["counts"]["cancelled"] == 1
    records = await asyncio.to_thread(list_project_materials, path) if project else await list_global_materials()
    assert {r.generation_params["candidate_index"] for r in records["items"]} == set(range(4))
    assert all(
        r.source_kind == "generated" and r.prompt == "sunset" and r.generation_params["model"] == model
        for r in records["items"]
    )
    async with bound_db_factory() as session:
        rows = (await session.scalars(select(ApiCall))).all()
        assert len(rows) == 4
        assert all(
            r.status == "success" and r.project_name == project and r.scope_kind == ("project" if project else "global")
            for r in rows
        )


async def test_formal_candidates(tmp_path, monkeypatch, bound_db_factory):
    from lib.artifacts.version_manager import VersionManager
    from lib.backends.image_backends.base import ImageCapability
    from server.http.error_handlers import register_error_handlers
    from server.routers.generation import storyboard_batches

    ids = [f"E1S{i:02}" for i in range(1, 11)]
    script = {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": key,
                "duration_seconds": 4,
                "segment_break": True,
                "characters_in_segment": [],
                "scenes": [],
                "props": [],
                "image_prompt": "sunset",
            }
            for key in ids
        ],
    }
    pm, path = seed_real_task_project(
        tmp_path,
        script=script,
        project_overrides={"default_image_backend": "agnes/agnes-image-2.5-flash"},
        seed_files=False,
    )
    use_project_manager(monkeypatch, pm)
    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    use_generation_queue(monkeypatch, queue)
    async with bound_db_factory() as session:
        await ConfigService(session).set_provider_config("agnes", "api_key", "test")
        await session.commit()

    class Backend:
        name = "agnes"
        model = "agnes-image-2.5-flash"
        capabilities = frozenset(ImageCapability)

        async def reference_image_limit(self):
            return 8

        async def generate(self, request):
            assert request.aspect_ratio == "16:9"
            assert request.image_size == "1K"
            if request.task_id == failure:
                raise ValueError("failure")
            await asyncio.to_thread(Image.new("RGB", (64, 64), int(request.task_id[:4], 16)).save, request.output_path)
            return ImageGenerationResult(
                request.output_path,
                self.name,
                self.model,
                usage=per_image_usage(output_images=1, input_images=0, dimensions={"resolution": "1K"}),
            )

    async def assemble(target):
        return Backend()

    monkeypatch.setattr("server.services.tasks.generation_context._image_backend_for", assemble)
    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="test", role="admin")
    app.include_router(storyboard_batches.router)
    worker = GenerationWorker(queue=queue, executor=execute_generation_task, resume_executor=execute_resume_video_task)
    prefix = "/projects/demo/generation/"
    data = {
        "target": "storyboards",
        "model": "agnes/agnes-image-2.5-flash",
        "resolution": "1K",
        "aspect_ratio": "16:9",
        "episode_id": 1,
        "unit_ids": ids,
        "force": True,
        "count": 4,
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        estimate = await client.post(prefix + "estimate", json=data)
        assert estimate.json()["total_calls"] == 40, estimate.text
        response = await client.post(prefix + "submit", json=data)
        batch = response.json()["generation_batch"]
        assert len(batch["members"]) == 40, response.text
        again = await client.post(prefix + "submit", json=data)
        assert again.json()["generation_batch"]["batch_id"] == batch["batch_id"]
        assert {m["task_id"] for m in again.json()["generation_batch"]["members"]} == {
            m["task_id"] for m in batch["members"]
        }
        conflict = await client.post(prefix + "submit", json={**data, "count": 2})
        assert conflict.status_code == 409, conflict.text
    await queue.cancel_task(batch["members"][-1]["task_id"])
    tasks = [await queue.claim_next_task("image") for _ in range(39)]
    assert tasks[0]["payload"]["generation_options"]["resolution"] == "1K"
    failure = tasks[4]["task_id"]
    for task in reversed(tasks):
        await worker._process_task(task, claimed_provider_id="agnes")
        if task["task_id"] != failure:
            result = await queue.get_task(task["task_id"])
            assert result["status"] == "succeeded", result
    done = await queue.get_generation_batch(project_name="demo", batch_id=batch["batch_id"])
    assert done.done
    from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool

    history_result = await run_declared_tool(
        "list_resource_versions",
        ToolHarness("demo", pm.data_root, pm, queue=queue),
        {"resource_type": "storyboard", "resource_id": ids[0]},
    )
    candidates = history_result.value.versions
    assert len({v.candidate_group_id for v in candidates}) == 1
    assert candidates[0].candidate_group_id
    assert {v.candidate_index for v in candidates} == set(range(4))
    from server.routers.projects.versions import read_resource_versions

    failed_id = tasks[4]["resource_id"]
    web_history = await read_resource_versions("demo", "storyboards", failed_id)
    assert len(web_history["versions"]) == 3
    for row in web_history["versions"]:
        assert row["candidate_failed_count"] == 1
        assert row["generation_params"]["model"] == "agnes/agnes-image-2.5-flash"
        assert row["generation_params"]["resolution"] == "1K"
    assert done.counts.succeeded == 38
    assert done.counts.failed == done.counts.cancelled == 1
    for key in ids:
        history = await asyncio.to_thread(VersionManager(path).get_versions, "storyboards", key)
        assert history["current_version"] == 1, history
        assert sum(v.get("group_auto_selected", False) for v in history["versions"]) == 1
    async with bound_db_factory() as session:
        rows = (await session.scalars(select(ApiCall))).all()
        assert len(rows) == 39
        assert sum(r.status == "success" for r in rows) == 38
        total = estimate.json()["estimated_cost"]
        assert total
        assert sum(r.cost_amount for r in rows) == pytest.approx(sum(total.values()) * 38 / 40)


async def test_candidate_group_rejection_and_delete_blocks_sibling_auto_select(tmp_path):
    from datetime import UTC, datetime

    from lib.artifacts.version_manager import VersionManager
    from lib.generation.generation_queue import claimed_media_task

    project = tmp_path / "demo"
    project.mkdir()
    vm = VersionManager(project)
    current = project / "storyboards" / "E1S01.png"
    staged_a = project / "stage_a.png"
    staged_b = project / "stage_b.png"
    staged_a.write_bytes(image_bytes(1))
    staged_b.write_bytes(image_bytes(2))
    queued_at = datetime.now(UTC).isoformat()

    token = claimed_media_task.set(
        {"candidate_group_id": "grp-1", "candidate_index": 0, "batch_id": "b1", "queued_at": queued_at}
    )
    try:
        commit_a = vm.commit_staged_paid_version(
            resource_type="storyboards",
            resource_id="E1S01",
            prompt="p",
            staged_file=staged_a,
            current_file=current,
            select_current=True,
        )
    finally:
        claimed_media_task.reset(token)
    assert commit_a.selected is True
    assert (
        vm.reject_current_version("storyboards", "E1S01", rejected_version=commit_a.version, current_file=current)
        is True
    )
    snap_a = vm.get_versions("storyboards", "E1S01")["versions"][0]["file"]
    vm.delete_history_version(snap_a)

    token = claimed_media_task.set(
        {"candidate_group_id": "grp-1", "candidate_index": 1, "batch_id": "b1", "queued_at": queued_at}
    )
    try:
        commit_b = vm.commit_staged_paid_version(
            resource_type="storyboards",
            resource_id="E1S01",
            prompt="p",
            staged_file=staged_b,
            current_file=current,
            select_current=True,
        )
    finally:
        claimed_media_task.reset(token)
    assert commit_b.selected is False
    assert vm.get_versions("storyboards", "E1S01")["current_version"] == 0


async def test_active_free_task_blocks_unreferenced_material_delete_and_restore_updates_spec(
    monkeypatch, tmp_path, bound_db_factory
):
    from lib.db.models.task import Task
    from lib.db.repositories.project_records import restore_project_records, retire_project_records
    from lib.generation.generation_queue import GenerationQueue
    from lib.generation.spec import GenerationSpec, ReferenceInput
    from lib.infra.api_errors import ConflictError
    from lib.material.materials import create_project_material_from_bytes, delete_project_material
    from lib.project.project_manager import ProjectManager

    pm = ProjectManager(tmp_path / "projects")
    project_path = pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "anime", "narration", aspect_ratio="16:9")
    use_project_manager(monkeypatch, pm)

    item = await create_project_material_from_bytes(project_path, image_bytes(3), "ref.png", name="ref")
    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    spec = GenerationSpec(
        scope_kind="project",
        project_name="demo",
        media_type="video",
        task_type="free_video",
        model="p/v",
        prompt="animate",
        references=(ReferenceInput(role="reference_image", kind="material", material_id=item.id),),
        count=1,
    )
    receipt = await queue.submit_free(spec, "default", None)
    task_id = receipt["tasks"][0]["task_id"]
    assert task_id

    with pytest.raises(ConflictError) as exc_info:
        await delete_project_material(
            project_path, item.id, require_unreferenced=True, session_factory=bound_db_factory
        )
    assert exc_info.value.key == "file_view_delete_not_allowed"

    from lib.script.reference_video.execution_checkpoint import FreeVideoSubmissionCheckpoint

    checkpoint = FreeVideoSubmissionCheckpoint(
        task_id=task_id,
        scope_kind="project",
        project_name="demo",
        provider_id="p",
        provider_model_id="v",
        endpoint_guard="guard-1",
        spec=spec,
    )
    async with bound_db_factory() as session:
        task_row = await session.get(Task, task_id)
        assert task_row is not None
        task_row.status = "running"
        task_row.provider_id = "p"
        task_row.execution_checkpoint_json = checkpoint.to_dict()
        await session.commit()

    async with bound_db_factory() as session:
        tombstone, running = await retire_project_records(session, "demo")
        assert running == [task_id]
        await restore_project_records(session, tombstone, "demo-restored")
        await session.commit()

    async with bound_db_factory() as session:
        restored = await session.get(Task, task_id)
        assert restored is not None
        assert restored.project_name == "demo-restored"
        assert restored.payload_json["spec"]["project_name"] == "demo-restored"
        assert restored.execution_checkpoint_json["project_name"] == "demo-restored"
        assert restored.execution_checkpoint_json["spec"]["project_name"] == "demo-restored"
        loaded = FreeVideoSubmissionCheckpoint.load(
            {
                "task_id": restored.task_id,
                "task_type": restored.task_type,
                "project_name": restored.project_name,
                "scope_kind": restored.scope_kind,
                "script_file": restored.script_file,
                "provider_id": restored.provider_id,
                "execution_checkpoint_json": restored.execution_checkpoint_json,
            }
        )
        assert loaded.project_name == "demo-restored"
        assert loaded.spec.project_name == "demo-restored"


async def test_embedded_agent_cannot_view_or_control_global_tasks(monkeypatch, tmp_path, bound_db_factory):
    from lib.generation.spec import GenerationSpec
    from lib.project.project_manager import ProjectManager
    from server.http.auth import EMBEDDED_AGENT_SUB
    from server.http.error_handlers import register_error_handlers
    from server.routers.generation import storyboard_batches
    from server.routers.generation import tasks as tasks_router

    pm = ProjectManager(tmp_path / "projects")
    use_project_manager(monkeypatch, pm)
    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    use_generation_queue(monkeypatch, queue)
    monkeypatch.setattr(tasks_router, "get_task_queue", lambda: queue)

    spec = GenerationSpec(
        scope_kind="global",
        project_name=None,
        media_type="image",
        task_type="free_image",
        model="p/m",
        prompt="sunset",
        count=1,
    )
    receipt = await queue.submit_free(spec, "default", None)
    task_id = receipt["tasks"][0]["task_id"]

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(
        id="default", sub=EMBEDDED_AGENT_SUB, role="admin"
    )
    app.include_router(tasks_router.router, prefix="/api/v1")
    app.include_router(storyboard_batches.router, prefix="/api/v1")
    register_error_handlers(app)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/tasks/stats")).json()["stats"]["total"] == 0
        assert (await client.get("/api/v1/tasks?scope=global")).status_code == 403
        assert (await client.get("/api/v1/tasks")).json()["items"] == []
        assert (await client.get("/api/v1/tasks/active")).json()["items"] == []
        lookup = await client.post("/api/v1/tasks/lookup", json={"task_ids": [task_id]})
        assert lookup.status_code == 200
        assert lookup.json()["items"] == []
        assert lookup.json()["missing_ids"] == [task_id]
        assert (await client.get(f"/api/v1/tasks/{task_id}")).status_code == 403
        assert (await client.get(f"/api/v1/tasks/{task_id}/cancel-preview")).status_code == 403
        assert (await client.post(f"/api/v1/tasks/{task_id}/cancel")).status_code == 403
        assert (await client.post(f"/api/v1/tasks/{task_id}/retry-download")).status_code == 403
        assert (
            await client.post(
                "/api/v1/projects/demo/generation/submit",
                json={"scope": "batch", "action": "free_image", "prompt": "hi"},
            )
        ).status_code == 403
