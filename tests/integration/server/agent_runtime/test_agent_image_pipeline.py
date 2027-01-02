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
