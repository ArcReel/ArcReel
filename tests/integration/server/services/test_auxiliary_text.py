import asyncio

import pytest
from sqlalchemy import select

from lib.backends.providers import CallPurpose
from lib.backends.text_backends.base import TextGenerationResult
from lib.config.service import ConfigService
from lib.db.models.api_call import ApiCall
from lib.db.repositories.agent_repo import AgentRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.infra.api_errors import ConflictError
from server.agent_runtime.driver import DriverRegistry
from server.agent_runtime.fake_driver import FakeEngineDriver, FakeEngineSessionHandle
from server.routers.system.system_config import get_system_config
from server.services import auxiliary_text as aux
from server.services.model_candidates import enumerate_candidates


async def _seed(factory):
    async with factory() as db:
        provider = await CustomProviderRepository(db).create_provider(
            "Relay",
            "openai",
            "https://relay.test",
            "key",
            models=[
                {
                    "model_id": m,
                    "display_name": m,
                    "endpoint": "openai-chat",
                    "capability_overrides": {"image_input": m == "gemini-2.5-flash"},
                }
                for m in ["minimax-text-01", "gpt-4o-mini", "claude-haiku-5-5", "gemini-2.5-flash"]
            ],
        )
        agent = await AgentRepository(db).create(
            display_name="Studio", engine_kind="codex", models=["gpt-6", "gpt-6-luna"]
        )
        await db.commit()
        return provider.id, agent.id


async def test_auto_ranks_whole_words_and_selected_agent_model_first(db_factory):
    _, agent = await _seed(db_factory)
    async with db_factory() as db:
        candidates, names = await enumerate_candidates(ConfigService(db), db)
        targets = await aux.auxiliary_targets(db, candidates, names, None)
        assert {t.model_id for t in targets[:3] if isinstance(t, aux.HttpTarget)} == {
            "gpt-4o-mini",
            "claude-haiku-5-5",
            "gemini-2.5-flash",
        }
        assert isinstance(targets[3], aux.HttpTarget)
        assert targets[3].model_id == "minimax-text-01"
        assert not targets[3].is_lightweight
        assert isinstance(targets[4], aux.AgentTarget)
        assert targets[4].model == "gpt-6-luna"
        targets = await aux.auxiliary_targets(db, candidates, names, None, f"agent:{agent}:gpt-6")
        assert isinstance(targets[0], aux.AgentTarget)
        assert targets[0].model == "gpt-6"
        assert [t.value for t in targets].count(f"agent:{agent}:gpt-6") == 1


async def test_saved_oauth_model_remains_available_without_changing_auto_priority(db_factory):
    async with db_factory() as db:
        agent = await AgentRepository(db).create(display_name="Codex", engine_kind="codex")
        selection = f"agent:{agent.id}:gpt-6"
        svc = ConfigService(db)
        await svc.set_setting("text_generation_model", selection)
        await db.commit()
        config = await get_system_config(svc, "zh-CN", db)
        choices = config["options"]["auxiliary_text_models"]
        assert [(t.value, t.model) for t in choices] == [
            (f"agent:{agent.id}", "gpt-6-luna"),
            (selection, "gpt-6"),
        ]
        targets = await aux.auxiliary_targets(db, [], {}, None, selection)
        assert targets[0].value == selection


@pytest.mark.parametrize("models", [None, ["gpt-6", "gpt-6-luna"]])
async def test_pinned_codex_model_is_metered_and_never_retried_as_luna(db_factory, models):
    async with db_factory() as db:
        agent = await AgentRepository(db).create(display_name="Codex", engine_kind="codex", models=models)
        await ConfigService(db).set_setting("text_generation_model", f"agent:{agent.id}:gpt-6")
        await db.commit()
    driver = FakeEngineDriver(engine_kind="codex", default_reply="summary")
    service = aux.AuxiliaryTextService(session_factory=db_factory, drivers=DriverRegistry({"codex": driver}))
    assert await service.generate("demo", "summarize", CallPurpose.PROJECT_OVERVIEW) == "summary"
    async with db_factory() as db:
        row = await db.scalar(select(ApiCall).where(ApiCall.model == "gpt-6"))
        assert row.purpose == "project_overview"
        assert row.session_id is None

    driver.fail_next_send = RuntimeError("unavailable")
    with pytest.raises(ConflictError, match="auxiliary_text_unavailable"):
        await service.generate("demo", "summarize", CallPurpose.PROJECT_OVERVIEW)
    assert [spec.model for spec in driver.opened_specs] == ["gpt-6", "gpt-6"]


async def test_http_metering_and_vision_fallback_to_isolated_agent(db_factory, tmp_path, monkeypatch):
    provider, agent = await _seed(db_factory)
    async with db_factory() as db:
        await ConfigService(db).set_setting("text_generation_model", f"http:custom-{provider}/minimax-text-01")
        await db.commit()
    calls = []

    class Backend:
        def __init__(self, model):
            self.model = model

        async def generate(self, request):
            calls.append(self.model)
            if request.images:
                raise ValueError("image unsupported")
            return TextGenerationResult(
                text="short", provider="relay", model=self.model, input_tokens=10, output_tokens=2
            )

    async def assemble(spec):
        return Backend(spec.snapshot.model_id)

    monkeypatch.setattr(aux, "assemble_text", assemble)
    driver = FakeEngineDriver(engine_kind="codex", default_reply="blue")
    service = aux.AuxiliaryTextService(session_factory=db_factory, drivers=DriverRegistry({"codex": driver}))
    assert await service.generate("demo", "summarize", CallPurpose.PROJECT_OVERVIEW) == "short"
    image = tmp_path / "sample.png"
    image.write_bytes(b"image")
    assert await service.generate("demo", "describe", CallPurpose.STYLE_ANALYSIS, images=(image,)) == "blue"
    assert calls == ["minimax-text-01", "gemini-2.5-flash"]
    [spec] = driver.opened_specs
    assert spec.role == "probe"
    assert not spec.mcp_servers
    assert spec.max_turns == 1
    assert spec.model == "gpt-6-luna"
    assert spec.reasoning_effort == "low"
    assert spec.connection.id == agent
    assert not spec.project_cwd.exists()
    async with db_factory() as db:
        rows = list(await db.scalars(select(ApiCall).order_by(ApiCall.id)))
        assert rows[0].purpose == "project_overview"
        assert rows[0].output_tokens == 2
        assert rows[-1].model == "gpt-6-luna"
        assert rows[-1].input_tokens == 1000
        assert rows[-1].purpose == "style_analysis"
        assert rows[-1].session_id is None


async def test_cancel_during_probe_close_still_records_usage(db_factory, monkeypatch):
    async with db_factory() as db:
        await AgentRepository(db).create(display_name="Codex", engine_kind="codex")
        await db.commit()
    driver = FakeEngineDriver(engine_kind="codex", default_reply="title")
    service = aux.AuxiliaryTextService(session_factory=db_factory, drivers=DriverRegistry({"codex": driver}))
    closing = asyncio.Event()
    original = FakeEngineSessionHandle.close

    async def slow_close(self, **kwargs):
        await original(self, **kwargs)
        closing.set()
        await asyncio.Future()

    monkeypatch.setattr(FakeEngineSessionHandle, "close", slow_close)
    task = asyncio.create_task(service.generate("demo", "name", CallPurpose.ASSISTANT_SESSION, session_id="real"))
    await asyncio.wait_for(closing.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    async with db_factory() as db:
        [row] = await db.scalars(select(ApiCall))
        assert row.session_id == "real"
        assert row.input_tokens == 1000


async def test_no_available_target(db_factory):
    with pytest.raises(ConflictError, match="auxiliary_text_unavailable"):
        await aux.AuxiliaryTextService(session_factory=db_factory).generate(
            "demo", "title", CallPurpose.ASSISTANT_SESSION
        )


async def test_rejected_acp_probe_falls_back_without_relaxing_permissions(db_factory):
    async with db_factory() as db:
        repo = AgentRepository(db)
        acp = await repo.create(
            display_name="ACP", engine_kind="acp", source_kind="local_acp", models=["large", "mini-1"]
        )
        await repo.set_default(acp.id)
        await repo.create(display_name="Claude", engine_kind="claude_code", models=["sonnet", "claude-haiku-5-5"])
        await db.commit()

    async def reject_probe(handle):
        blocked.fail_next_send = RuntimeError("cannot enforce permissions")

    blocked = FakeEngineDriver(engine_kind="acp", before_start=reject_probe)
    claude = FakeEngineDriver(default_reply="fallback")
    service = aux.AuxiliaryTextService(
        session_factory=db_factory, drivers=DriverRegistry({"acp": blocked, "claude_code": claude})
    )
    assert await service.generate("demo", "title", CallPurpose.ASSISTANT_SESSION) == "fallback"
    assert [probe.model for probe in blocked.opened_specs] == ["mini-1"]
    assert all(probe.permission_mode == "approval-required" for probe in blocked.opened_specs)
    assert claude.opened_specs[0].model == "claude-haiku-5-5"


async def test_style_image_removed_during_analysis_is_an_input_conflict(tmp_path, monkeypatch):
    import asyncio

    from lib.infra.api_errors import ConflictError
    from lib.project.project_manager import ProjectManager
    from server.services.project.style_reference import AuxiliaryTextService, describe_style

    manager = ProjectManager(tmp_path)
    root = manager.create_project("demo")
    manager.create_project_metadata("demo", "Demo")
    image = root / "style_reference.png"
    image.write_bytes(b"original")
    manager.update_project("demo", lambda project: project.update(style_image=image.name))

    async def remove_image(*args, **kwargs):
        await asyncio.to_thread(image.unlink)
        return "description"

    monkeypatch.setattr(AuxiliaryTextService, "generate", remove_image)
    with pytest.raises(ConflictError) as caught:
        await describe_style(manager, "demo")
    assert caught.value.key == "auxiliary_input_changed"
