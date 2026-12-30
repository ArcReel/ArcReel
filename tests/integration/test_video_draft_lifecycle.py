"""Integration test for draft generation -> HD upgrade -> independent metering -> expiry invalidation."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from arcreel_market_core.video_backend_contract import (
    ProviderDraftOutput,
    VideoCapabilities,
    VideoDraftCapabilities,
    VideoDraftUpgradeRequest,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.artifacts.version_manager import VersionManager
from lib.artifacts.video_draft import (
    VIDEO_STAGE_METADATA_KEY,
    DraftExpiredError,
    DraftUpgradeBinding,
    credential_fingerprint,
    evaluate_draft_eligibility,
    invalidate_draft_version,
    parse_video_stage,
)
from lib.billing.metering import Usage
from lib.generation.media_generator import MediaGenerator


class _StubDraftVideoBackend:
    name = "kling"
    model = "kling-4.5-preview"
    _base_url = "https://api-beijing.klingai.com"

    def __init__(self, *, expire_on_upgrade: bool = False) -> None:
        self.expire_on_upgrade = expire_on_upgrade
        self.generate_calls: list[VideoGenerationRequest] = []
        self.upgrade_calls: list[VideoDraftUpgradeRequest] = []

    @property
    def video_capabilities(self) -> VideoCapabilities:
        return VideoCapabilities(
            text_to_video=True,
            first_frame=True,
            last_frame=True,
            resolutions=("480p", "1080p"),
            draft=VideoDraftCapabilities(
                supported=True,
                can_upgrade=True,
                trigger="resolution",
                draft_resolutions=("480p",),
                upgrade_resolutions=("1080p",),
                ttl_hours=336,
            ),
        )

    @classmethod
    def metered_usage(
        cls,
        model: str,
        request: VideoGenerationRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: Any = None,
    ) -> Usage:
        return Usage(
            quantities={"output_seconds": float(request.duration_seconds), "requests": 1.0},
            dimensions={
                "resolution": request.resolution or "1080p",
                "video_stage": "draft" if request.draft else "direct",
            },
        )

    @classmethod
    def metered_upgrade_usage(
        cls,
        model: str,
        request: VideoDraftUpgradeRequest,
        result: VideoGenerationResult | None = None,
        *,
        entry: Any = None,
    ) -> Usage:
        return Usage(
            quantities={"output_seconds": float(request.duration_seconds), "requests": 1.0},
            dimensions={"resolution": request.target_resolution, "video_stage": "draft_upgrade"},
        )

    async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
        self.generate_calls.append(request)

        def _write() -> None:
            request.output_path.parent.mkdir(parents=True, exist_ok=True)
            request.output_path.write_bytes(b"fake-480p-draft-mp4")

        await asyncio.to_thread(_write)
        expires_at = (datetime.now(UTC) + timedelta(days=14)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        return VideoGenerationResult(
            video_path=request.output_path,
            provider=self.name,
            model=self.model,
            duration_seconds=request.duration_seconds,
            video_uri="https://example.invalid/draft.mp4",
            task_id="provider-task-draft-1",
            generate_audio=True,
            draft_output=ProviderDraftOutput(
                provider_draft_id="provider-draft-out-1",
                draft_resolution="480p",
                expires_at=expires_at,
                expires_at_source="provider",
            )
            if request.draft
            else None,
        )

    async def upgrade_draft(self, request: VideoDraftUpgradeRequest) -> VideoGenerationResult:
        self.upgrade_calls.append(request)
        if self.expire_on_upgrade:
            raise DraftExpiredError("draft expired upstream")

        def _write() -> None:
            request.output_path.parent.mkdir(parents=True, exist_ok=True)
            request.output_path.write_bytes(b"fake-1080p-hd-mp4")

        await asyncio.to_thread(_write)
        return VideoGenerationResult(
            video_path=request.output_path,
            provider=self.name,
            model=self.model,
            duration_seconds=request.duration_seconds,
            video_uri="https://example.invalid/hd.mp4",
            task_id="provider-task-upgrade-1",
            generate_audio=True,
        )

    async def resume_video(self, job_id: str, request: VideoGenerationRequest) -> VideoGenerationResult:
        raise NotImplementedError


class _RecordingCall:
    def __init__(self, record: dict[str, Any]) -> None:
        self.call_id = record["call_id"]
        self._record = record

    def success(self, result: Any, *, usage: Usage | None = None) -> None:
        self._record["status"] = "succeeded"
        self._record["usage"] = usage


class _RecordingLedger:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def record(self, **kwargs: Any):
        record = {"call_id": len(self.calls) + 1, "status": "pending", **kwargs}
        self.calls.append(record)
        call = _RecordingCall(record)

        class _Ctx:
            async def __aenter__(self) -> _RecordingCall:
                return call

            async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
                if exc is not None:
                    record["status"] = "failed"
                return False

        return _Ctx()

    async def record_provider_response(self, *, call_id: int, body: object) -> None:
        return None


@pytest.mark.asyncio
async def test_draft_generation_then_hd_upgrade_creates_two_versions_and_two_calls(tmp_path: Path) -> None:
    project_path = tmp_path / "proj"
    (project_path / "videos").mkdir(parents=True)
    backend = _StubDraftVideoBackend()
    ledger = _RecordingLedger()
    generator = MediaGenerator(
        project_path,
        video_backend=backend,
        video_provider_id="kling",
    )
    generator.ledger = ledger
    binding = DraftUpgradeBinding(
        provider_id="kling",
        endpoint_key="kling-video-model-path",
        provider_model_id="kling-4.5-preview",
        backend_model_id="kling-4.5-preview",
        base_url="https://api-beijing.klingai.com",
        credential_fingerprint=credential_fingerprint("sk-test"),
        can_upgrade=True,
        upgrade_resolutions=("1080p",),
        ttl_hours=336,
    )

    _, v1, _, _ = await generator.generate_video_async(
        prompt="a cinematic sunrise",
        resource_type="videos",
        resource_id="E1S01",
        duration_seconds=5,
        resolution="480p",
        draft=True,
        draft_binding=binding,
    )
    assert v1 == 1
    assert len(backend.generate_calls) == 1
    assert backend.generate_calls[0].draft is True

    vm = VersionManager(project_path)
    records = vm.get_versions("videos", "E1S01")["versions"]
    draft_stage = parse_video_stage(records[0])
    assert draft_stage.role == "draft"
    assert draft_stage.draft_ref is not None
    assert draft_stage.draft_ref.provider_draft_id == "provider-draft-out-1"
    assert evaluate_draft_eligibility(records[0], binding=binding).eligible is True

    from lib.artifacts.video_draft import build_upgraded_stage_metadata

    _, v2, _, _ = await generator.upgrade_video_draft_async(
        resource_type="videos",
        resource_id="E1S01",
        provider_draft_id=draft_stage.draft_ref.provider_draft_id,
        target_resolution="1080p",
        duration_seconds=draft_stage.draft_ref.duration_seconds,
        aspect_ratio=draft_stage.draft_ref.aspect_ratio,
        generate_audio=draft_stage.draft_ref.generate_audio,
        prompt="a cinematic sunrise",
        source_version=v1,
        **{
            VIDEO_STAGE_METADATA_KEY: build_upgraded_stage_metadata(
                source_version=v1,
                source_content_version_id=records[0].get("content_version_id"),
                provider_draft_id=draft_stage.draft_ref.provider_draft_id,
                target_resolution="1080p",
            ).model_dump(mode="json")
        },
    )
    assert v2 == 2
    assert len(backend.upgrade_calls) == 1
    assert backend.upgrade_calls[0].provider_draft_id == "provider-draft-out-1"
    assert backend.upgrade_calls[0].target_resolution == "1080p"

    # Both versions exist; v1 remains draft and v2 links back to v1
    all_records = vm.get_versions("videos", "E1S01")["versions"]
    by_ver = {r["version"]: r for r in all_records}
    assert parse_video_stage(by_ver[1]).role == "draft"
    final_stage = parse_video_stage(by_ver[2])
    assert final_stage.role == "final"
    assert final_stage.upgraded_from is not None
    assert final_stage.upgraded_from.source_version == 1

    # Independent ApiCalls recorded separately with distinct video_stage dimensions
    assert len(ledger.calls) == 2
    assert ledger.calls[0]["status"] == "succeeded"
    assert ledger.calls[0]["usage"].dimensions["video_stage"] == "draft"
    assert ledger.calls[1]["status"] == "succeeded"
    assert ledger.calls[1]["usage"].dimensions["video_stage"] == "draft_upgrade"

    # Upstream expiry invalidation blocks future upgrade without hitting provider
    assert invalidate_draft_version(vm, "videos", "E1S01", 1, reason="upstream_expired") is True
    refreshed_v1 = {r["version"]: r for r in vm.get_versions("videos", "E1S01")["versions"]}[1]
    check = evaluate_draft_eligibility(refreshed_v1, binding=binding)
    assert check.eligible is False
    assert check.reason == "draft_invalidated"
