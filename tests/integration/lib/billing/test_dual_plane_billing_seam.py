"""High-value Seam 2: Full-path dual-plane billing snapshot, settlement, summary, and cost estimation closure."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from arcreel_market_core.video_backend_contract import VideoGenerationResult
from lib.agent.session_config import resolve_session_runtime_source
from lib.backends.providers import CallStatus
from lib.billing.ledger import Ledger
from lib.billing.metering import RequestTokens, Usage, token_usage
from lib.billing.multipliers import get_default_provider_multiplier, set_provider_multiplier
from lib.billing.usage_summary import UsageFilterOptions, build_summary
from lib.catalog import query as catalog
from lib.db.base import Base
from lib.db.models.api_call import ApiCall
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.db.repositories.usage_repo import AgentModelCall, SettlementInput, UsageRepository
from lib.generation.batch_admission import BatchAdmission
from server.services.admission.cost_estimation import (
    VideoPriceSource,
    quote_video_request_from_price,
    resolve_provider_billing_mode,
)


async def _make_db(tmp_path: Path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'seam2.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_dual_plane_start_call_snapshot_and_summary_across_media_and_agent(tmp_path: Path) -> None:
    engine, factory = await _make_db(tmp_path)
    try:
        async with factory() as db:
            assert await get_default_provider_multiplier(db, "ark-agent-plan") == 1.0
            comfy = await CustomProviderRepository(db).create_provider(
                display_name="Local ComfyUI",
                discovery_format="comfyui",
                base_url="http://127.0.0.1:8188",
                api_key="",
            )
            assert await get_default_provider_multiplier(db, f"custom-{comfy.id}") == 0.0

            sub_cred = await CredentialRepository(db).create(
                provider="ark-agent-plan",
                name="Ark Plan",
                api_key="sk-sub",
                billing_mode="subscription",
            )
            await CredentialRepository(db).create(
                provider="anthropic",
                name="Ant Payg",
                api_key="sk-metered",
                billing_mode="metered",
            )
            sub_cp = await CustomProviderRepository(db).create_provider(
                display_name="Sub Media Relay",
                discovery_format="openai",
                base_url="https://sub-media.example/v1",
                api_key="sk-sub-media",
                billing_mode="subscription",
                models=[
                    {
                        "model_id": "sora-2-pro",
                        "display_name": "Sora 2 Pro",
                        "endpoint": "openai-video",
                        "is_default": True,
                        "is_enabled": True,
                    },
                    {
                        "model_id": "grok-imagine-image",
                        "display_name": "Grok Imagine Image",
                        "endpoint": "openai-image",
                        "is_default": True,
                        "is_enabled": True,
                    },
                ],
            )
            await set_provider_multiplier(db, "anthropic", 2.0)
            await db.commit()
            sub_cred_id = sub_cred.id
            sub_cp_pid = f"custom-{sub_cp.id}"

            assert await resolve_provider_billing_mode(db, "ark-agent-plan") == "subscription"
            assert await resolve_provider_billing_mode(db, sub_cp_pid) == "subscription"
            assert await resolve_provider_billing_mode(db, "anthropic") == "metered"

            repo = UsageRepository(db)

            text_call_id = await repo.start_call(
                project_name="demo",
                call_type="text",
                model="doubao-seed-evolving",
                provider="ark-agent-plan",
                purpose="script_generation",
            )
            video_call_id = await repo.start_call(
                project_name="demo",
                call_type="video",
                model="sora-2-pro",
                provider=sub_cp_pid,
                duration_seconds=4,
                resolution="720p",
            )
            image_call_id = await repo.start_call(
                project_name="demo",
                call_type="image",
                model="grok-imagine-image",
                provider=sub_cp_pid,
                resolution="1024x1024",
            )
            interrupted_call_id = await repo.start_call(
                project_name="demo",
                call_type="video",
                model="sora-2-pro",
                provider=sub_cp_pid,
                duration_seconds=4,
                resolution="720p",
            )
            metered_call_id = await repo.start_call(
                project_name="demo",
                call_type="text",
                model="claude-sonnet-4-6",
                provider="anthropic",
                purpose="script_generation",
            )
            await db.commit()

            source = await resolve_session_runtime_source(
                db,
                source_kind="provider",
                provider_id="ark-agent-plan",
                credential_type="builtin",
                credential_id=sub_cred_id,
                wire_protocol="anthropic",
                model="doubao-seed-evolving",
            )
            ledger = Ledger(session_factory=factory)
            consumed = {}

            async def consume_then_stop(error, status):
                async with ledger.record(
                    project_name="demo", call_type="text", model="doubao-seed-evolving", provider="ark-agent-plan"
                ) as call:
                    call.record_request(RequestTokens(input_tokens=500, output_tokens=40))
                    consumed[call.call_id] = status
                    raise error()

            for error, status in ((asyncio.CancelledError, CallStatus.CANCELLED), (RuntimeError, CallStatus.FAILED)):
                with pytest.raises(error):
                    await consume_then_stop(error, status)
            await CredentialRepository(db).delete(sub_cred_id)
            await set_provider_multiplier(db, "anthropic", 0.5)
            await db.commit()

            await repo.finish_call(
                text_call_id,
                status=CallStatus.SUCCESS,
                settlement=SettlementInput(
                    usage=(Usage(quantities=token_usage(input_tokens=1000, output_tokens=500)),)
                ),
            )
            video = VideoGenerationResult(tmp_path / "video.mp4", sub_cp_pid, "sora-2-pro", 4)
            assert (
                await ledger.resume_success(
                    call_id=video_call_id,
                    result=video,
                    usage=Usage(quantities={"output_seconds": 4}, dimensions={"resolution": "720p"}),
                )
                == 1
            )
            await repo.finish_call(
                image_call_id,
                status=CallStatus.SUCCESS,
                settlement=SettlementInput(
                    usage=(Usage(quantities={"output_images": 1}, dimensions={"resolution": "1024x1024"}),)
                ),
            )
            await repo.finish_call(
                metered_call_id,
                status=CallStatus.SUCCESS,
                settlement=SettlementInput(
                    usage=(Usage(quantities=token_usage(input_tokens=1_000_000, output_tokens=0)),)
                ),
            )
            await ledger.settle_interrupted_calls(taskless_started_before=datetime.now(UTC) + timedelta(minutes=1))

            await ledger.record_agent_turn(
                project_name="demo",
                session_id="sess-1",
                prompt="hello",
                user_id="default",
                provider="ark-agent-plan",
                pricing=source.pricing,
                status=CallStatus.SUCCESS,
                billing_mode="subscription",
                calls=[
                    AgentModelCall(
                        model="doubao-seed-evolving",
                        requests=(Usage(quantities=token_usage(input_tokens=500, output_tokens=200)),),
                        input_tokens=500,
                        output_tokens=200,
                        cache_read_tokens=0,
                        cache_write_5m_tokens=0,
                        cache_write_1h_tokens=0,
                    )
                ],
            )
            await ledger.record_agent_turn(
                project_name="demo",
                session_id="sess-1-cancelled",
                prompt="stop",
                user_id="default",
                provider="ark-agent-plan",
                pricing=source.pricing,
                status=CallStatus.CANCELLED,
                billing_mode="subscription",
                calls=[
                    AgentModelCall(
                        model="doubao-seed-evolving",
                        requests=(Usage(quantities=token_usage(input_tokens=300, output_tokens=100)),),
                        input_tokens=300,
                        output_tokens=100,
                        cache_read_tokens=0,
                        cache_write_5m_tokens=0,
                        cache_write_1h_tokens=0,
                    )
                ],
            )
            await db.commit()

            by_id = {row.id: row for row in (await db.execute(select(ApiCall))).scalars().all()}
            agent_id = next(row.id for row in by_id.values() if row.session_id == "sess-1")
            agent_cancelled_id = next(row.id for row in by_id.values() if row.session_id == "sess-1-cancelled")
            failed_text_id = next(cid for cid, st in consumed.items() if st == CallStatus.FAILED)
            cancelled_text_id = next(cid for cid, st in consumed.items() if st == CallStatus.CANCELLED)
            assert by_id[failed_text_id].status == CallStatus.FAILED
            assert by_id[failed_text_id].input_tokens == 500
            assert by_id[cancelled_text_id].status == CallStatus.CANCELLED
            assert by_id[cancelled_text_id].billing_mode == "subscription"
            assert by_id[cancelled_text_id].cost_amount is None
            assert by_id[cancelled_text_id].unpriced_reason is None
            assert by_id[interrupted_call_id].status == CallStatus.FAILED
            assert by_id[interrupted_call_id].billing_mode == "subscription"
            assert by_id[interrupted_call_id].cost_amount is None
            assert by_id[interrupted_call_id].unpriced_reason is None
            for sub_id in (text_call_id, video_call_id, image_call_id, agent_id, agent_cancelled_id, failed_text_id):
                row = by_id[sub_id]
                assert row.api_equivalent_cost is not None
                assert row.api_equivalent_cost > 0
                assert row.billing_mode == "subscription"
                assert row.cost_amount is None
                assert row.unpriced_reason is None

            metered_row = by_id[metered_call_id]
            assert metered_row.billing_mode == "metered"
            assert metered_row.cost_amount == pytest.approx(6.0)

            rows = await repo.fetch_summary_rows()
            summary = build_summary(
                rows,
                tz=UTC,
                since=None,
                until=None,
                filter_options=UsageFilterOptions(projects=["demo"], providers=[], models=[]),
            )
            kpi = cast(dict[str, Any], summary["kpi"])
            assert kpi["cost"] == {"USD": pytest.approx(6.0)}
            assert kpi["unpriced_calls"] == 0
            sub_plane = cast(dict[str, Any], summary["subscription"])
            assert sub_plane["calls"] == 8
            assert sub_plane["text_calls"] == 5
            assert sub_plane["image_calls"] == 1
            assert sub_plane["video_calls"] == 2
            assert sub_plane["media_calls"] == 3
            assert sum(cast(dict[str, float], sub_plane["api_equivalent_cost"]).values()) > 0
    finally:
        await engine.dispose()


async def test_video_quote_and_batch_admission_recognize_subscription_plane(session_factory) -> None:
    from lib.custom_provider.metering import CustomPriceSource
    from lib.db.repositories.custom_provider_repo import CustomModelPricing
    from lib.generation.batch_admission import DURATION_CONFIRMATION_CODE, UnitAdmissionTicket
    from lib.generation.generation_result import (
        GenerationAction,
        GenerationProblem,
        GenerationSelection,
        GenerationSelectionMode,
    )
    from lib.generation.video_request_facts import VideoRequestCostFacts, VideoRequestFacts
    from server.services.admission.storyboard_batch import (
        StoryboardVideoBatchPlan,
        estimate_storyboard_video_batch_cost,
    )
    from server.services.admission.video_quote import quote_sheet

    async with session_factory() as db:
        cp = await CustomProviderRepository(db).create_provider(
            display_name="Plan",
            discovery_format="openai",
            base_url="https://relay.example",
            api_key="fixture",
            billing_mode="subscription",
            models=[
                {
                    "model_id": "sora-2-pro",
                    "display_name": "Video",
                    "endpoint": "openai-video",
                    "is_default": True,
                    "is_enabled": True,
                    "entry_binding": "openai/sora-2-pro",
                }
            ],
        )
        await db.commit()
    req_facts = VideoRequestFacts(
        route="storyboard",
        generation_type="i2v",
        provider_id=f"custom-{cp.id}",
        model_id="sora-2-pro",
        resolution="720p",
        supported_durations=(4, 8),
        allowed_durations=(4, 8),
        excluded_durations=(),
        duration_endpoint_fixed=False,
        requested_generate_audio=False,
        generate_audio=False,
        has_audio_track=False,
        audio_switch_controllable=False,
        max_reference_images=None,
        text_to_video=True,
        first_frame=True,
        voice_consistency="none",
        max_reference_audio_count=None,
        reference_audio_per_image=False,
    )
    facts = VideoRequestCostFacts(
        request_facts=req_facts,
        duration_seconds=4,
        aspect_ratio="16:9",
        has_first_frame=True,
    )
    sub_source = VideoPriceSource(
        custom=CustomPriceSource(CustomModelPricing(entry_binding="openai/sora-2-pro")),
        provider_multiplier=1.0,
        billing_mode="subscription",
    )
    quote = quote_video_request_from_price(facts, sub_source)
    assert quote.billing_mode == "subscription"
    assert quote.amount is None
    assert quote.unpriced_reason is None
    assert quote.api_equivalent_amount is not None
    assert quote.api_equivalent_amount > 0

    ticket = UnitAdmissionTicket(
        unit_id="u-1",
        problems=(
            GenerationProblem(
                code=DURATION_CONFIRMATION_CODE,
                detail="Confirm duration tier",
                action=GenerationAction.CONFIRM_REQUEST_DURATION,
            ),
        ),
        request_duration_seconds=4,
        request_cost=quote.to_payload(),
    )
    admission = BatchAdmission(
        operation="generate_video",
        selection=GenerationSelectionMode.EXPLICIT,
        tickets=(ticket,),
    )
    totals, unpriced = admission.quoted_total()
    assert totals == {}
    assert unpriced == 0
    tiers = admission.confirmation_tiers()
    assert len(tiers) == 1
    assert tiers[0].unpriced_count == 0
    assert tiers[0].cost_amount is None

    tier = tiers[0].to_payload()
    assert tier["subscription_count"] == 1
    assert tier["api_equivalent_amount"] == quote.api_equivalent_amount
    assert tier["api_equivalent_currency"] == quote.currency
    sheet = quote_sheet(admission)
    assert sheet.unpriced_count == 0
    assert sheet.estimated_total == {}
    assert "套餐包含" in sheet.summary()
    estimate = await estimate_storyboard_video_batch_cost(
        StoryboardVideoBatchPlan(
            script_file="script.json",
            selection=GenerationSelection(GenerationSelectionMode.EXPLICIT),
            states={},
            skips=(),
            specs=(),
            admission=admission,
            facts_by_unit={"u-1": req_facts},
            durations={"u-1": 4},
        ),
        session_factory,
    )
    assert estimate.total == {}
    assert estimate.unpriced_count == 0


@pytest.mark.parametrize("mutation", ["deleted", "edited", "rebound"])
@pytest.mark.parametrize("billing_mode", ["metered", "subscription"])
async def test_builtin_call_freezes_user_model_price_inputs(session_factory, mutation, billing_mode):
    model = catalog.UserAddedModel(
        "anthropic", "fixture-alias", "text", multiplier=2.5, entry_binding="anthropic/claude-sonnet-4-6"
    )
    catalog.install_user_added_models([model])
    try:
        async with session_factory() as db:
            repo = UsageRepository(db)
            await set_provider_multiplier(db, "anthropic", 2.0)
            call_id = await repo.start_call(
                project_name="demo",
                provider="anthropic",
                model=model.model_id,
                call_type="text",
                billing_mode=billing_mode,
            )
            if mutation == "deleted":
                catalog.install_user_added_models([])
            elif mutation == "edited":
                catalog.install_user_added_models([replace(model, multiplier=0)])
            else:
                catalog.install_user_added_models(
                    [replace(model, multiplier=0.5, entry_binding="anthropic/claude-opus-4-6")]
                )
            await repo.finish_call(
                call_id,
                status=CallStatus.SUCCESS,
                settlement=SettlementInput(
                    usage=(Usage(quantities=token_usage(input_tokens=1_000_000, output_tokens=0)),)
                ),
            )
            row = await db.get(ApiCall, call_id)
            assert row is not None
            if billing_mode == "subscription":
                assert row.cost_amount is None
                assert row.api_equivalent_cost == pytest.approx(3.0)
            else:
                assert row.cost_amount == pytest.approx(15.0)
                assert row.api_equivalent_cost is None
    finally:
        catalog.install_user_added_models([])


@pytest.mark.parametrize("billing_mode", ["metered", "subscription"])
async def test_official_anthropic_submodel_fallback_uses_reported_model_pricing(session_factory, billing_mode):
    async with session_factory() as db:
        cred = await CredentialRepository(db).create(
            provider="anthropic",
            name="Official Anthropic",
            api_key="sk-ant-official",
            billing_mode=billing_mode,
        )
        await db.commit()
        runtime_source = await resolve_session_runtime_source(
            db,
            source_kind="provider",
            provider_id="anthropic",
            credential_type="builtin",
            credential_id=cred.id,
            wire_protocol="anthropic",
            engine_kind="claude_code",
            model="claude-sonnet-4-6",
        )
        assert runtime_source.pricing.entry_binding_for("claude-sonnet-4-6") == "anthropic/claude-sonnet-4-6"
        assert runtime_source.pricing.entry_binding_for("claude-haiku-4-5-20251001") is None

        repo = UsageRepository(db)
        usage = (Usage(quantities=token_usage(input_tokens=1_000_000, output_tokens=0)),)
        ids = await repo.record_agent_turn(
            project_name="demo",
            session_id="sess-submodel",
            prompt="hello",
            user_id="default",
            provider="anthropic",
            pricing=runtime_source.pricing,
            status=CallStatus.SUCCESS,
            calls=[
                AgentModelCall(
                    model="claude-sonnet-4-6",
                    requests=usage,
                    input_tokens=1_000_000,
                    output_tokens=0,
                    cache_read_tokens=0,
                    cache_write_5m_tokens=0,
                    cache_write_1h_tokens=0,
                ),
                AgentModelCall(
                    model="claude-haiku-4-5-20251001",
                    requests=usage,
                    input_tokens=1_000_000,
                    output_tokens=0,
                    cache_read_tokens=0,
                    cache_write_5m_tokens=0,
                    cache_write_1h_tokens=0,
                ),
            ],
            billing_mode=billing_mode,
        )
        sonnet_row = await db.get(ApiCall, ids[0])
        haiku_row = await db.get(ApiCall, ids[1])
        assert sonnet_row is not None
        assert haiku_row is not None
        if billing_mode == "subscription":
            assert sonnet_row.cost_amount is None
            assert haiku_row.cost_amount is None
            assert sonnet_row.api_equivalent_cost == pytest.approx(3.0)
            assert haiku_row.api_equivalent_cost == pytest.approx(1.0)
        else:
            assert sonnet_row.cost_amount == pytest.approx(3.0)
            assert haiku_row.cost_amount == pytest.approx(1.0)


@pytest.mark.parametrize("model_multiplier", [2.5, 0.0])
async def test_primary_model_catalog_alias_keeps_frozen_binding_and_multiplier(session_factory, model_multiplier):
    async with session_factory() as db:
        cp = await CustomProviderRepository(db).create_provider(
            display_name="Alias Proxy",
            discovery_format="anthropic",
            base_url="https://proxy.example.com/v1",
            api_key="sk-proxy",
            billing_mode="metered",
            models=[
                {
                    "model_id": "claude-haiku-4-5",
                    "display_name": "Claude Haiku 4.5",
                    "endpoint": "anthropic-messages",
                    "is_default": True,
                    "is_enabled": True,
                    "multiplier": model_multiplier,
                    "entry_binding": "anthropic/claude-haiku-4-5",
                }
            ],
        )
        await db.commit()
        runtime_source = await resolve_session_runtime_source(
            db,
            source_kind="provider",
            provider_id=f"custom-{cp.id}",
            credential_type="custom",
            credential_id=cp.id,
            wire_protocol="anthropic",
            engine_kind="claude_code",
            model="claude-haiku-4-5",
        )
        assert runtime_source.pricing.matches_model("claude-haiku-4-5-20251001") is True
        assert runtime_source.pricing.entry_binding_for("claude-haiku-4-5-20251001") == "anthropic/claude-haiku-4-5"
        assert runtime_source.pricing.model_multiplier_for("claude-haiku-4-5-20251001") == pytest.approx(
            model_multiplier
        )

        repo = UsageRepository(db)
        usage = (Usage(quantities=token_usage(input_tokens=1_000_000, output_tokens=0)),)
        ids = await repo.record_agent_turn(
            project_name="demo",
            session_id="sess-alias",
            prompt="hello",
            user_id="default",
            provider=f"custom-{cp.id}",
            pricing=runtime_source.pricing,
            status=CallStatus.SUCCESS,
            calls=[
                AgentModelCall(
                    model="claude-haiku-4-5-20251001",
                    requests=usage,
                    input_tokens=1_000_000,
                    output_tokens=0,
                    cache_read_tokens=0,
                    cache_write_5m_tokens=0,
                    cache_write_1h_tokens=0,
                )
            ],
            billing_mode="metered",
        )
        row = await db.get(ApiCall, ids[0])
        assert row is not None
        assert row.cost_amount == pytest.approx(1.0 * model_multiplier)


def test_agent_pricing_separates_model_name_alias_identity_from_explicit_entry_binding():
    from lib.agent.pricing import AgentPricing

    haiku_bound_to_opus = AgentPricing(
        provider_id="custom-1",
        source_kind="custom",
        model="claude-haiku-4-5",
        model_multiplier=0.0,
        entry_binding="anthropic/claude-opus-4-6",
    )
    assert haiku_bound_to_opus.matches_model("claude-haiku-4-5-20251001") is True
    assert haiku_bound_to_opus.entry_binding_for("claude-haiku-4-5-20251001") == "anthropic/claude-opus-4-6"
    assert haiku_bound_to_opus.model_multiplier_for("claude-haiku-4-5-20251001") == 0.0

    sonnet_bound_to_haiku = AgentPricing(
        provider_id="anthropic",
        source_kind="builtin",
        model="claude-sonnet-4-6",
        model_multiplier=2.0,
        entry_binding="anthropic/claude-haiku-4-5",
    )
    assert sonnet_bound_to_haiku.matches_model("claude-haiku-4-5-20251001") is False
    assert sonnet_bound_to_haiku.entry_binding_for("claude-haiku-4-5-20251001") is None
    assert sonnet_bound_to_haiku.model_multiplier_for("claude-haiku-4-5-20251001") == 1.0


@pytest.mark.parametrize("model_multiplier", [2.5, 0.0])
def test_builtin_subscription_video_quote_excludes_model_multiplier(model_multiplier):
    from lib.generation.video_request_facts import VideoRequestCostFacts, VideoRequestFacts

    model = catalog.UserAddedModel(
        "openai",
        "sub-video-alias",
        "video",
        multiplier=model_multiplier,
        entry_binding="openai/sora-2-pro",
        endpoint="openai-video",
    )
    catalog.install_user_added_models([model])
    try:
        req_facts = VideoRequestFacts(
            route="storyboard",
            generation_type="i2v",
            provider_id="openai",
            model_id=model.model_id,
            resolution="720p",
            supported_durations=(4, 8),
            allowed_durations=(4, 8),
            excluded_durations=(),
            duration_endpoint_fixed=False,
            requested_generate_audio=False,
            generate_audio=False,
            has_audio_track=False,
            audio_switch_controllable=False,
            max_reference_images=None,
            text_to_video=True,
            first_frame=True,
            voice_consistency="none",
            max_reference_audio_count=None,
            reference_audio_per_image=False,
        )
        facts = VideoRequestCostFacts(
            request_facts=req_facts,
            duration_seconds=4,
            aspect_ratio="16:9",
            has_first_frame=True,
        )
        baseline = quote_video_request_from_price(
            facts, VideoPriceSource(custom=None, provider_multiplier=1.0, billing_mode="metered")
        )
        sub_quote = quote_video_request_from_price(
            facts, VideoPriceSource(custom=None, provider_multiplier=3.0, billing_mode="subscription")
        )
        assert sub_quote.billing_mode == "subscription"
        assert sub_quote.amount is None
        assert sub_quote.unpriced_reason is None
        assert sub_quote.api_equivalent_amount is not None
        assert sub_quote.api_equivalent_amount > 0
        if model_multiplier > 0:
            assert baseline.amount is not None
            assert sub_quote.api_equivalent_amount == pytest.approx(baseline.amount / model_multiplier)
    finally:
        catalog.install_user_added_models([])
