"""Tests for two-sided DraftProtocol evaluation, draft request facts, and stage pricing."""

from pathlib import Path

from arcreel_catalog_core import Meter, PriceRow, PriceTable, VideoDraftFacts, VideoFacts
from arcreel_market_core.video_backend_contract import VideoDraftUpgradeRequest, VideoGenerationRequest
from lib.backends.video_backends.metering import video_upgrade_usage, video_usage
from lib.backends.video_capabilities import projected_video_capabilities, resolve_video_model
from lib.billing.metering import Priced, Unpriced, UnpricedReason, price_usage
from lib.capabilities.kernel import AudioProtocol, DraftProtocol, Endpoint
from lib.generation.video_request_facts import (
    ResolutionOverride,
    VideoRequestFacts,
    VideoRequestFactsFailure,
    project_video_capabilities_with_facts,
    snapshot_video_request_facts,
)


def _endpoint(*, draft: DraftProtocol | None) -> Endpoint:
    return Endpoint(
        "video",
        frozenset({"text_to_video", "first_frame", "last_frame"}),
        audio=AudioProtocol.NO_SWITCH,
        draft=draft,
    )


def _facts(*, draft: VideoDraftFacts | None) -> VideoFacts:
    return VideoFacts(
        durations=(5, 10),
        resolutions=("480p", "1080p", "4k"),
        text_to_video=True,
        first_frame=True,
        last_frame=True,
        draft=draft,
    )


def test_endpoint_without_draft_protocol_suppresses_model_draft_facts() -> None:
    snapshot = resolve_video_model(
        _endpoint(draft=None),
        _facts(draft=VideoDraftFacts(resolutions=("480p",), upgrade_resolutions=("1080p",), ttl_hours=336)),
        provider_id="kling",
        model_id="kling-4.5-preview",
    )
    assert snapshot.draft_capabilities is None
    assert projected_video_capabilities(snapshot).draft is None

    failure = snapshot_video_request_facts(
        snapshot,
        None,
        route="storyboard",
        generation_type="i2v",
        requested_audio=True,
        draft=True,
    )
    assert isinstance(failure, VideoRequestFactsFailure)
    assert failure.code == "video_draft_unsupported"


def test_two_sided_draft_capabilities_intersection_and_resolution_selection() -> None:
    snapshot = resolve_video_model(
        _endpoint(
            draft=DraftProtocol(
                trigger="flag",
                can_upgrade=True,
                draft_resolutions=("480p",),
                upgrade_resolutions=("1080p", "4k"),
                default_ttl_hours=168,
            )
        ),
        _facts(draft=VideoDraftFacts(resolutions=("480p", "720p"), upgrade_resolutions=("1080p",), ttl_hours=336)),
        provider_id="ark",
        model_id="doubao-seedance-2.5",
        default_resolution="720p",
    )
    assert snapshot.draft_capabilities is not None
    assert snapshot.draft_capabilities.can_generate_draft is True
    assert snapshot.draft_capabilities.can_upgrade_draft is True
    assert snapshot.draft_capabilities.trigger == "flag"
    assert snapshot.draft_capabilities.draft_resolutions == ("480p",)
    assert snapshot.draft_capabilities.upgrade_resolutions == ("1080p",)
    assert snapshot.draft_capabilities.ttl_hours == 336

    draft_facts = snapshot_video_request_facts(
        snapshot,
        None,
        route="storyboard",
        generation_type="i2v",
        requested_audio=True,
        draft=True,
    )
    assert isinstance(draft_facts, VideoRequestFacts)
    assert draft_facts.draft is True
    assert draft_facts.resolution == "480p"

    bad_res = snapshot_video_request_facts(
        snapshot,
        None,
        route="storyboard",
        generation_type="i2v",
        requested_audio=True,
        resolution_override=ResolutionOverride("1080p"),
        draft=True,
    )
    assert isinstance(bad_res, VideoRequestFactsFailure)
    assert bad_res.code == "video_draft_resolution_unsupported"

    payload, _ = project_video_capabilities_with_facts(snapshot, None, generation_type="i2v", requested_audio=True)
    assert payload["draft"] == {
        "supported": True,
        "can_upgrade": True,
        "trigger": "flag",
        "draft_resolutions": ["480p"],
        "upgrade_resolutions": ["1080p"],
        "ttl_hours": 336,
    }


def test_video_stage_pricing_separates_draft_upgrade_and_preserves_unknown_rate() -> None:
    stage_table = PriceTable(
        currency="CNY",
        meters=(
            Meter(
                meter="output_seconds",
                dims=("resolution", "video_stage"),
                rows=(
                    PriceRow({"resolution": "480p", "video_stage": "direct"}, 0.5),
                    PriceRow({"resolution": "480p", "video_stage": "draft"}, 0.2),
                    PriceRow({"resolution": "1080p", "video_stage": "direct"}, 1.5),
                ),
            ),
        ),
    )
    direct_req = VideoGenerationRequest(prompt="p", output_path=Path("a.mp4"), duration_seconds=5, resolution="480p")
    draft_req = VideoGenerationRequest(
        prompt="p", output_path=Path("b.mp4"), duration_seconds=5, resolution="480p", draft=True
    )
    upgrade_req = VideoDraftUpgradeRequest(
        provider_draft_id="d-1",
        output_path=Path("c.mp4"),
        target_resolution="1080p",
        duration_seconds=5,
        generate_audio=True,
    )

    direct_cost = price_usage(
        stage_table,
        video_usage(direct_req, None, seconds=5, resolution="480p", audio=True),
        multiplier=1.0,
        estimate=True,
    )
    draft_cost = price_usage(
        stage_table,
        video_usage(draft_req, None, seconds=5, resolution="480p", audio=True),
        multiplier=1.0,
        estimate=True,
    )
    upgrade_cost = price_usage(stage_table, video_upgrade_usage(upgrade_req, None), multiplier=1.0, estimate=True)

    assert direct_cost == Priced(2.5, "CNY")
    assert draft_cost == Priced(1.0, "CNY")
    assert upgrade_cost == Unpriced(UnpricedReason.MISSING_RATE)

    resolution_only_table = PriceTable(
        currency="CNY",
        meters=(
            Meter(
                meter="output_seconds",
                dims=("resolution",),
                rows=(
                    PriceRow({"resolution": "480p"}, 0.3),
                    PriceRow({"resolution": "1080p"}, 1.2),
                ),
            ),
        ),
    )
    assert price_usage(
        resolution_only_table,
        video_usage(draft_req, None, seconds=5, resolution="480p", audio=True),
        multiplier=1.0,
        estimate=True,
    ) == Priced(1.5, "CNY")
    assert price_usage(
        resolution_only_table,
        video_upgrade_usage(upgrade_req, None),
        multiplier=1.0,
        estimate=True,
    ) == Priced(6.0, "CNY")
