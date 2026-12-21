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
from server.agent_runtime.fake_driver import FakeEngineDriver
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
            display_name="Studio", engine_kind="codex", model="gpt-6", models=["gpt-6", "gpt-6-luna"]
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


async def test_unrestricted_codex_tries_luna_then_configured_model(db_factory):
    async with db_factory() as db:
        agent = await AgentRepository(db).create(
            display_name="Codex", engine_kind="codex", provider_id=None, models=None, model="gpt-6.3-astra"
        )
        await db.commit()
    driver = FakeEngineDriver(engine_kind="codex", default_reply="summary", fail_next_send=RuntimeError("unavailable"))
    service = aux.AuxiliaryTextService(session_factory=db_factory, drivers=DriverRegistry({"codex": driver}))
    assert await service.generate("demo", "summarize", CallPurpose.PROJECT_OVERVIEW) == "summary"
    first, fallback = driver.opened_specs
    assert first.model == "gpt-6-luna"
    assert first.reasoning_effort == "low"
    assert fallback.model == "gpt-6.3-astra"

    async with db_factory() as db:
        await ConfigService(db).set_setting("text_generation_model", f"agent:{agent.id}:gpt-6-luna")
        await db.commit()
    driver.fail_next_send = RuntimeError("unavailable")
    with pytest.raises(ConflictError, match="auxiliary_text_unavailable"):
        await service.generate("demo", "summarize", CallPurpose.PROJECT_OVERVIEW)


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


async def test_no_available_target(db_factory):
    with pytest.raises(ConflictError, match="auxiliary_text_unavailable"):
        await aux.AuxiliaryTextService(session_factory=db_factory).generate(
            "demo", "title", CallPurpose.ASSISTANT_SESSION
        )


async def test_rejected_acp_probe_falls_back_without_relaxing_permissions(db_factory):
    async with db_factory() as db:
        repo = AgentRepository(db)
        acp = await repo.create(
            display_name="ACP", engine_kind="acp", source_kind="local_acp", model="large", models=["large", "mini-1"]
        )
        await repo.set_default(acp.id)
        await repo.create(
            display_name="Claude", engine_kind="claude_code", model="sonnet", models=["sonnet", "claude-haiku-5-5"]
        )
        await db.commit()
    blocked = FakeEngineDriver(engine_kind="acp", fail_next_send=RuntimeError("cannot enforce permissions"))
    claude = FakeEngineDriver(default_reply="fallback")
    service = aux.AuxiliaryTextService(
        session_factory=db_factory, drivers=DriverRegistry({"acp": blocked, "claude_code": claude})
    )
    assert await service.generate("demo", "title", CallPurpose.ASSISTANT_SESSION) == "fallback"
    [probe] = blocked.opened_specs
    assert probe.model == "mini-1"
    assert probe.permission_mode == "approval-required"
    assert claude.opened_specs[0].model == "claude-haiku-5-5"
