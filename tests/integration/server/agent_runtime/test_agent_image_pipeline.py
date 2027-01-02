from unittest.mock import AsyncMock

import pytest

from lib.backends.image_capabilities import resolved_image_reference_limit
from lib.config.resolver import ConfigResolver, ProviderModel
from lib.config.service import ConfigService
from lib.db.repositories.agent_repo import AgentRepository
from lib.infra.runtime_context import bind_agent_image_resolver
from lib.video_runtime.image_assembly import build_image, image_spec_uses_image_url
from lib.video_runtime.image_resolution import ImageRuntime
from server.agent_runtime import image_adapters
from server.agent_runtime.image_adapters import resolve_agent_image_spec
from server.agent_runtime.image_adapters.base import (
    AgentImageUnavailableError,
)
from server.services.model_candidates import enumerate_candidates


async def test_agent_selection(db_factory, monkeypatch):
    monkeypatch.setattr(image_adapters.codex_images, "check_available", AsyncMock(return_value=True))
    runtime = ImageRuntime(ConfigResolver(db_factory))
    async with db_factory() as s:
        repo = AgentRepository(s)
        row = await repo.create(display_name="Studio", engine_kind="codex")
        await repo.create(display_name="No", engine_kind="codex", plan_tier=" FREE ")
        await repo.create(display_name="API", engine_kind="codex", source_kind="provider", provider_id="openai")
        await repo.create(display_name="Metered", engine_kind="codex", billing_mode="metered")
        await s.commit()
        candidates, names = await enumerate_candidates(ConfigService(s), s)
        provider = f"agent-{row.id}"
        option = f"{provider}/gpt-image"
        assert names[provider] == "Agent · Studio"
        assert [(c.option, c.buckets) for c in candidates if c.provider.startswith("agent-")] == [
            (option, {"t2i", "i2i"})
        ]
    project = {"default_image_backend": option}
    with bind_agent_image_resolver(None), pytest.raises(AgentImageUnavailableError):
        await runtime.read_identity(project, "i2i")
    with bind_agent_image_resolver(resolve_agent_image_spec):
        target = await runtime.resolve({}, {"image_provider": provider, "image_model": "gpt-image"}, bucket="i2i")
        assert not image_spec_uses_image_url(target.spec, "reference_images")
        backend = build_image(target.spec)
        assert (await resolved_image_reference_limit(target.snapshot, backend)).maximum == 5
        assert (await runtime.read_bucket(project, "t2i")) == target.snapshot
        assert await runtime.read_identity(project, "i2i") == (ProviderModel(provider, "gpt-image"), None)
        async with db_factory() as s:
            await AgentRepository(s).update(row.id, state_dir="new")
            await s.commit()
        assert (await runtime.resolve(project, None, bucket="t2i")).spec != target.spec
        for deleted in (False, True):
            async with db_factory() as s:
                if deleted:
                    await AgentRepository(s).delete(row.id)
                else:
                    await AgentRepository(s).update(row.id, plan_tier="free")
                await s.commit()
            with pytest.raises(AgentImageUnavailableError):
                await runtime.read_identity(project, "i2i")
            with pytest.raises(AgentImageUnavailableError):
                await runtime.read_bucket(project, "t2i")
            with pytest.raises(AgentImageUnavailableError):
                await runtime.resolve(project, None, bucket="t2i")


async def test_subscription_image_lane_and_costs(bound_db_factory, monkeypatch):
    from lib.backends.providers import CallStatus
    from lib.db.models.api_call import ApiCall
    from lib.db.repositories.usage_repo import SettlementInput, UsageRepository
    from lib.generation.generation_worker import CapacityTable
    from server.services.admission.cost_estimation import estimate_image_batch_cost
    from server.services.media.free_generation import FreeRequest, resolve

    monkeypatch.setattr(image_adapters.codex_images, "check_available", AsyncMock(return_value=True))
    async with bound_db_factory() as session:
        row = await AgentRepository(session).create(display_name="Studio", engine_kind="codex")
        provider = f"agent-{row.id}"
        repo = UsageRepository(session)
        call_id = await repo.start_call(project_name="demo", call_type="image", provider=provider, model="gpt-image")
        await repo.finish_call(call_id, status=CallStatus.SUCCESS, settlement=SettlementInput())
        call = await session.get(ApiCall, call_id)
        assert call.billing_mode == "subscription"
        assert call.cost_amount is None
        assert call.api_equivalent_cost is None
        assert call.unpriced_reason is None
        await session.commit()
    capacity = await CapacityTable.from_db()
    assert capacity.get(provider, "image") == 1
    assert capacity.get(provider, "video") == 0
    assert capacity.get(provider, "audio") == 0
    option = f"{provider}/gpt-image"
    with bind_agent_image_resolver(resolve_agent_image_spec):
        batch = await estimate_image_batch_cost(
            {"default_image_backend": option},
            ["i2i", "t2i"],
            aspect_ratio="4:3",
            resolver=ConfigResolver(bound_db_factory),
            session_factory=bound_db_factory,
        )
        assert batch.unpriced_count == 0
        assert batch.lane_quotes == {"i2i": (0.0, ""), "t2i": (0.0, "")}
        spec, estimate = await resolve(
            FreeRequest.model_validate({"media_type": "image", "model": option, "prompt": "Sunset"}), None
        )
        assert spec.model == option
        assert estimate["billing_mode"] == "subscription"
        assert estimate["estimated_cost"] is None
        assert estimate["capabilities"]["max_reference_images"] == 5


@pytest.mark.parametrize(
    ("engine", "preset", "model"), [("codex", None, "gpt-image"), ("acp", "antigravity", "nano-banana")]
)
async def test_agent_image_settings_to_material(tmp_path, monkeypatch, bound_db_factory, engine, preset, model):
    import asyncio
    import base64

    from fastapi import FastAPI
    from httpx2 import ASGITransport, AsyncClient
    from sqlalchemy import select

    from lib.db.models.api_call import ApiCall
    from lib.generation.generation_queue import GenerationQueue
    from lib.generation.generation_worker import CapacityTable, GenerationWorker
    from server.agent_runtime.fake_driver import FakeEngineDriver
    from server.http.auth import CurrentUserInfo, get_current_user
    from server.http.error_handlers import register_error_handlers
    from server.routers import materials
    from server.routers.projects import projects
    from server.routers.system import system_config
    from server.services.tasks.generation_tasks import execute_generation_task
    from server.services.tasks.resume_executor import execute_resume_video_task
    from tests.factories import image_bytes
    from tests.fakes import use_generation_queue, use_project_manager
    from tests.integration.server.services.tasks.generation_tasks_support import seed_real_task_project

    bitmap = image_bytes()

    async def turn(ctx):
        if engine == "codex":
            ctx.emit({"type": "image_generation", "status": "completed", "result": base64.b64encode(bitmap).decode()})
        else:
            directory = tmp_path / "app-data" / "brain" / ctx.handle.engine_thread_id
            await asyncio.to_thread(directory.mkdir, parents=True)
            await asyncio.to_thread((directory / "image.png").write_bytes, bitmap)
            ctx.emit(
                {
                    "type": "assistant",
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "invoke_subagent",
                            "id": "img",
                            "input": {"TypeName": "image-generator", "Prompt": ctx.content},
                        }
                    ],
                }
            )
            ctx.emit({"type": "user", "content": [{"type": "tool_result", "tool_use_id": "img", "is_error": False}]})
        ctx.emit({"type": "result", "subtype": "success"})

    driver = FakeEngineDriver(engine_kind=engine, turn_handler=turn)
    adapter = image_adapters.codex_images if engine == "codex" else image_adapters.antigravity_images
    monkeypatch.setattr(adapter, "_driver_factory", lambda: driver)
    pm, _ = seed_real_task_project(tmp_path)
    use_project_manager(monkeypatch, pm)
    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    use_generation_queue(monkeypatch, queue)
    async with bound_db_factory() as session:
        row = await AgentRepository(session).create(
            display_name="Studio", engine_kind=engine, preset_id=preset, state_dir=str(tmp_path)
        )
        await session.commit()
    provider = f"agent-{row.id}"
    option = f"{provider}/{model}"
    capacity = await CapacityTable.from_db()
    assert capacity.get(provider, "image") == 1
    assert capacity.get(provider, "video") == 0
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="test", role="admin")
    for router in (system_config.router, projects.router, materials.router):
        app.include_router(router, prefix="/api/v1")
    register_error_handlers(app)
    with bind_agent_image_resolver(resolve_agent_image_spec):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/v1/") as client:
            settings = await client.get("system/config")
            assert option in settings.json()["options"]["image_backends"]
            candidates = (await client.get("system/config/model-candidates")).json()
            assert candidates["image"]["buckets"] == {"t2i": [option], "i2i": [option]}
            saved = await client.put("system/config", json={"default_image_backend": option})
            assert saved.json()["settings"]["default_image_backend"] == option
            project = await client.patch("projects/demo", json={"image_provider_t2i": option})
            assert project.status_code == 200, project.text
            data = {"prompt": "Sunset", "media_type": "image", "client_request_id": "req"}
            url = "projects/demo/materials/generate"
            estimate = await client.post(url + "/estimate", json=data)
            assert estimate.json()["model"] == option
            assert estimate.json()["billing_mode"] == "subscription"
            receipt = await client.post(url, json=data)
            assert receipt.status_code == 200, receipt.text
            task = await queue.claim_next_task("image")
            assert task
            worker = GenerationWorker(
                queue=queue, executor=execute_generation_task, resume_executor=execute_resume_video_task
            )
            await worker._process_task(task, claimed_provider_id=provider)
            completed = await queue.get_task(task["task_id"])
            assert completed
            assert completed["status"] == "succeeded", completed
            async with bound_db_factory() as session:
                call = (await session.scalars(select(ApiCall))).one()
                assert call.provider == provider
                assert call.model == model
                assert call.billing_mode == "subscription"
                assert call.cost_amount is None
                assert call.api_equivalent_cost is None
                await AgentRepository(session).delete(row.id)
                await session.commit()
            unavailable = await client.post(url + "/estimate", json=data)
            assert unavailable.status_code == 422, unavailable.text


@pytest.mark.parametrize(
    ("engine", "preset", "model"), [("codex", None, "gpt-image"), ("acp", "antigravity", "nano-banana")]
)
async def test_agent_creation_seeds_empty_global_image_default(monkeypatch, bound_db_factory, engine, preset, model):
    from fastapi import FastAPI
    from httpx2 import ASGITransport, AsyncClient

    from lib.config.recommended_models import FROZEN_SETTING_KEY
    from lib.config.repository import SystemSettingRepository
    from server.agent_runtime.driver import DriverRegistry
    from server.agent_runtime.fake_driver import FakeEngineDriver
    from server.http.auth import CurrentUserInfo, get_current_user
    from server.http.error_handlers import register_error_handlers
    from server.routers.agent import agent_config

    codex_probe = AsyncMock(return_value=True)
    antigravity_probe = AsyncMock(return_value=True)
    monkeypatch.setattr(image_adapters.codex_images, "check_available", codex_probe)
    monkeypatch.setattr(image_adapters.antigravity_images, "check_available", antigravity_probe)

    registry = DriverRegistry()
    registry.register(FakeEngineDriver(engine_kind="codex"))
    registry.register(FakeEngineDriver(engine_kind="acp"))

    async with bound_db_factory() as session:
        await SystemSettingRepository(session).upsert(FROZEN_SETTING_KEY, "[]")
        await session.commit()

    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="test", role="admin")
    app.dependency_overrides[agent_config.get_driver_registry] = lambda: registry
    app.include_router(agent_config.router, prefix="/api/v1")
    register_error_handlers(app)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/v1/") as client:
        # Free-tier Codex cannot generate images and must not seed a global default.
        free = await client.post(
            "agent/agents",
            json={
                "source_kind": "oauth",
                "engine_kind": "codex",
                "plan_tier": "free",
                "account_ref": "free-acct",
                "account_label": "free@example.com",
            },
        )
        assert free.status_code == 201, free.text
        async with bound_db_factory() as session:
            assert await SystemSettingRepository(session).get("default_image_backend", "") == ""

        # First eligible subscription image agent seeds default_image_backend.
        first = await client.post(
            "agent/agents",
            json={
                "source_kind": "oauth",
                "engine_kind": engine,
                "preset_id": preset,
                "plan_tier": "pro",
                "account_ref": "paid-acct",
                "account_label": "paid@example.com",
            },
        )
        assert first.status_code == 201, first.text
        expected = f"agent-{first.json()['id']}/{model}"
        async with bound_db_factory() as session:
            assert await SystemSettingRepository(session).get("default_image_backend", "") == expected

        # Second eligible subscription image agent preserves the existing default without probing.
        codex_probe.reset_mock()
        antigravity_probe.reset_mock()
        other_engine, other_preset = ("acp", "antigravity") if engine == "codex" else ("codex", None)
        second = await client.post(
            "agent/agents",
            json={
                "source_kind": "oauth",
                "engine_kind": other_engine,
                "preset_id": other_preset,
                "plan_tier": "pro",
                "account_ref": "second-acct",
                "account_label": "second@example.com",
            },
        )
        assert second.status_code == 201, second.text
        async with bound_db_factory() as session:
            assert await SystemSettingRepository(session).get("default_image_backend", "") == expected
        codex_probe.assert_not_awaited()
        antigravity_probe.assert_not_awaited()
