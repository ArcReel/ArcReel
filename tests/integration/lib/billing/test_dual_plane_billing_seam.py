"""High-value Seam 2: Full-path dual-plane billing snapshot, settlement, summary, and cost estimation closure."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from lib.agent.pricing import AgentPricing
from lib.backends.providers import CallStatus
from lib.billing.metering import Usage, token_usage
from lib.billing.multipliers import get_default_provider_multiplier, set_provider_multiplier
from lib.billing.usage_summary import UsageFilterOptions, build_summary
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
                        "model_id": "gpt-image-1.5",
                        "display_name": "GPT Image 1.5",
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
                model="gpt-image-1.5",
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
            await repo.finish_call(
                video_call_id,
                status=CallStatus.SUCCESS,
                settlement=SettlementInput(
                    usage=(Usage(quantities={"seconds": 4}, dimensions={"resolution": "720p"}),)
                ),
            )
            await repo.finish_call(
                image_call_id,
                status=CallStatus.SUCCESS,
                settlement=SettlementInput(
                    usage=(Usage(quantities={"images": 1}, dimensions={"resolution": "1024x1024"}),)
                ),
            )
            await repo.finish_call(
                metered_call_id,
                status=CallStatus.SUCCESS,
                settlement=SettlementInput(
                    usage=(Usage(quantities=token_usage(input_tokens=1_000_000, output_tokens=0)),)
                ),
            )
            await repo.settle_interrupted_pending_calls(
                taskless_started_before=datetime.now(UTC) + timedelta(minutes=1)
            )

            await repo.record_agent_turn(
                project_name="demo",
                session_id="sess-1",
                prompt="hello",
                user_id="default",
                provider="ark-agent-plan",
                pricing=AgentPricing(
                    provider_id="ark-agent-plan",
                    source_kind="builtin",
                    billing_mode="subscription",
                ),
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
            await db.commit()

            by_id = {row.id: row for row in (await db.execute(select(ApiCall))).scalars().all()}
            for sub_id in (text_call_id, video_call_id, image_call_id, interrupted_call_id):
                row = by_id[sub_id]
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
            assert sub_plane["calls"] == 5
            assert sub_plane["text_calls"] == 2
            assert sub_plane["image_calls"] == 1
            assert sub_plane["video_calls"] == 2
            assert sub_plane["media_calls"] == 3
            assert sum(cast(dict[str, float], sub_plane["api_equivalent_cost"]).values()) > 0
    finally:
        await engine.dispose()


def test_video_quote_and_batch_admission_recognize_subscription_plane() -> None:
    from lib.custom_provider.metering import CustomPriceSource
    from lib.db.repositories.custom_provider_repo import CustomModelPricing
    from lib.generation.batch_admission import DURATION_CONFIRMATION_CODE, UnitAdmissionTicket
    from lib.generation.generation_result import GenerationAction, GenerationProblem, GenerationSelectionMode
    from lib.generation.video_request_facts import VideoRequestCostFacts, VideoRequestFacts

    req_facts = VideoRequestFacts(
        route="storyboard",
        generation_type="i2v",
        provider_id="custom-9",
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
