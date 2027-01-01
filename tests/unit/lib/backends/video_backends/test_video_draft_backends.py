"""三大视频供应商后端（Kling 4.5 / 百炼可灵 V4.5 / 方舟 Seedance 2.5）样片采集与转正片契约测试。"""

from pathlib import Path

import pytest

from arcreel_catalog_core import CatalogEntry, VideoDraftFacts, VideoFacts
from arcreel_market_core.video_backend_contract import (
    DraftExpiredError,
    VideoCapabilityError,
    VideoDraftUpgradeRequest,
    VideoGenerationRequest,
)
from lib.backends.ark_shared import ARK_BASE_URL
from lib.backends.video_backends.ark import Seedance2VideoBackend, Seedance25VideoBackend
from lib.backends.video_backends.dashscope import (
    DashScopeKlingFlashVideoBackend,
    DashScopeKlingV45VideoBackend,
)
from lib.backends.video_backends.kling_model_path import KlingModelPathVideoBackend
from lib.custom_provider.backends import CustomVideoBackend
from lib.custom_provider.endpoints import ProviderConnectionSnapshot, get_endpoint_spec
from tests.catalog_support import catalog_of, install_catalog
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json

_KLING_BASE = "https://api-beijing.klingai.com"
_DASHSCOPE_BASE = "https://dashscope.test/api/v1"
_VIDEO_URL = "https://cdn.example.com/video.mp4"


def _kling_entry(model: str, *, with_draft: bool = True) -> CatalogEntry:
    return CatalogEntry(
        maker="kling",
        name=model,
        media_type="video",
        display_name=model,
        facts=VideoFacts(
            resolutions=("480p", "1080p") if with_draft else ("720p", "1080p"),
            draft=(
                VideoDraftFacts(
                    resolutions=("480p",),
                    upgrade_resolutions=("1080p",),
                    ttl_hours=336,
                )
                if with_draft
                else None
            ),
        ),
    )


class TestKlingModelPathDraft:
    def test_describe_endpoint_exposes_draft_only_for_45(self) -> None:
        ep_45 = KlingModelPathVideoBackend.describe_video_endpoint("kling-4.5-preview")
        assert ep_45.draft is not None
        assert ep_45.draft.trigger == "resolution"
        assert ep_45.draft.draft_resolutions == ("480p",)
        assert ep_45.draft.upgrade_resolutions == ("1080p",)

        ep_40 = KlingModelPathVideoBackend.describe_video_endpoint("kling-4.0")
        assert ep_40.draft is None

    async def test_draft_generate_captures_output_id_and_expires_at(self, monkeypatch, tmp_path: Path) -> None:
        install_catalog(monkeypatch, catalog_of((_kling_entry("kling-4.5-preview", with_draft=True),), {}))
        backend = KlingModelPathVideoBackend(api_key="test-key", model="kling-4.5-preview", base_url=_KLING_BASE)
        with capture_http() as router, bounded_poll_clock():
            submit = router.post(f"{_KLING_BASE}/text-to-video/kling-4.5-preview").respond(
                200,
                json={"code": 0, "message": "SUCCEED", "data": {"id": "task-123", "status": "submitted"}},
            )
            router.get(f"{_KLING_BASE}/tasks").respond(
                200,
                json={
                    "code": 0,
                    "message": "SUCCEED",
                    "data": [
                        {
                            "id": "task-123",
                            "status": "succeeded",
                            "usage": {"output_duration": "5"},
                            "outputs": [
                                {
                                    "type": "video",
                                    "id": "draft-video-output-999",
                                    "url": _VIDEO_URL,
                                    "expires_at": "2026-06-15T12:00:00Z",
                                }
                            ],
                        }
                    ],
                },
            )
            router.get(_VIDEO_URL).respond(200, content=b"mp4")

            result = await backend.generate(
                VideoGenerationRequest(
                    prompt="sunset over ocean",
                    output_path=tmp_path / "draft.mp4",
                    duration_seconds=5,
                    draft=True,
                )
            )

        body = request_json(only_request(submit))
        assert body["settings"]["resolution"] == "480p"
        assert result.draft_output is not None
        assert result.draft_output.provider_draft_id == "draft-video-output-999"
        assert result.draft_output.provider_draft_id != result.task_id
        assert result.draft_output.draft_resolution == "480p"
        assert result.draft_output.expires_at == "2026-06-15T12:00:00Z"

    async def test_direct_1080p_generate_does_not_capture_draft(self, monkeypatch, tmp_path: Path) -> None:
        install_catalog(monkeypatch, catalog_of((_kling_entry("kling-4.5-preview", with_draft=True),), {}))
        backend = KlingModelPathVideoBackend(api_key="test-key", model="kling-4.5-preview", base_url=_KLING_BASE)
        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_KLING_BASE}/text-to-video/kling-4.5-preview").respond(
                200,
                json={"code": 0, "message": "SUCCEED", "data": {"id": "task-124", "status": "submitted"}},
            )
            router.get(f"{_KLING_BASE}/tasks").respond(
                200,
                json={
                    "code": 0,
                    "message": "SUCCEED",
                    "data": [
                        {
                            "id": "task-124",
                            "status": "succeeded",
                            "outputs": [{"type": "video", "id": "vid-1080", "url": _VIDEO_URL}],
                        }
                    ],
                },
            )
            router.get(_VIDEO_URL).respond(200, content=b"mp4")

            result = await backend.generate(
                VideoGenerationRequest(
                    prompt="sunset",
                    output_path=tmp_path / "hd.mp4",
                    resolution="1080p",
                    duration_seconds=5,
                )
            )
        assert result.draft_output is None

    @pytest.mark.parametrize("custom", [False, True])
    async def test_upgrade_draft_sends_minimal_payload_and_returns_final(
        self, monkeypatch, tmp_path: Path, custom: bool
    ) -> None:
        entry = _kling_entry("kling-4.5-preview", with_draft=True)
        install_catalog(monkeypatch, catalog_of((entry,), {}))
        if custom:
            spec = get_endpoint_spec("kling-video-model-path")
            connection = ProviderConnectionSnapshot(1, "custom-1", _KLING_BASE, "test-key")
            backend = spec.build_backend(connection, entry.name)
            assert isinstance(backend, CustomVideoBackend)
            backend = backend.with_endpoint(spec.key).with_catalog_entry(entry)
        else:
            backend = KlingModelPathVideoBackend(api_key="test-key", model=entry.name, base_url=_KLING_BASE)
        with capture_http() as router, bounded_poll_clock():
            submit = router.post(f"{_KLING_BASE}/draft-to-video/kling-4.5-preview").respond(
                200,
                json={"code": 0, "message": "SUCCEED", "data": {"id": "upgrade-task-1", "status": "submitted"}},
            )
            router.get(f"{_KLING_BASE}/tasks").respond(
                200,
                json={
                    "code": 0,
                    "message": "SUCCEED",
                    "data": [
                        {
                            "id": "upgrade-task-1",
                            "status": "succeeded",
                            "usage": {"output_duration": "6"},
                            "outputs": [{"type": "video", "id": "final-vid-1", "url": _VIDEO_URL}],
                        }
                    ],
                },
            )
            router.get(_VIDEO_URL).respond(200, content=b"hd-mp4")

            result = await backend.upgrade_draft(
                VideoDraftUpgradeRequest(
                    provider_draft_id="draft-video-output-999",
                    target_resolution="1080p",
                    output_path=tmp_path / "upgraded.mp4",
                    duration_seconds=5,
                )
            )

        body = request_json(only_request(submit))
        assert body == {"draft_id": "draft-video-output-999", "settings": {"resolution": "1080p"}}
        assert result.draft_output is None
        assert result.duration_seconds == 6
        assert (tmp_path / "upgraded.mp4").read_bytes() == b"hd-mp4"

    async def test_upgrade_draft_maps_expired_error_and_rejects_unsupported(self, monkeypatch, tmp_path: Path) -> None:
        install_catalog(
            monkeypatch,
            catalog_of(
                (_kling_entry("kling-4.5-preview", with_draft=True), _kling_entry("kling-4.0", with_draft=False)), {}
            ),
        )
        backend_40 = KlingModelPathVideoBackend(api_key="test-key", model="kling-4.0", base_url=_KLING_BASE)
        with pytest.raises(NotImplementedError):
            await backend_40.upgrade_draft(
                VideoDraftUpgradeRequest(
                    provider_draft_id="d1",
                    target_resolution="1080p",
                    output_path=tmp_path / "o.mp4",
                    duration_seconds=5,
                )
            )

        backend_45 = KlingModelPathVideoBackend(api_key="test-key", model="kling-4.5-preview", base_url=_KLING_BASE)
        with pytest.raises(VideoCapabilityError):
            await backend_45.upgrade_draft(
                VideoDraftUpgradeRequest(
                    provider_draft_id="d1",
                    target_resolution="4k",
                    output_path=tmp_path / "o.mp4",
                    duration_seconds=5,
                )
            )

        with capture_http() as router:
            router.post(f"{_KLING_BASE}/draft-to-video/kling-4.5-preview").respond(
                200,
                json={"code": 1201, "message": "draft_id expired or not found"},
            )
            with pytest.raises(DraftExpiredError):
                await backend_45.upgrade_draft(
                    VideoDraftUpgradeRequest(
                        provider_draft_id="d-expired",
                        target_resolution="1080p",
                        output_path=tmp_path / "o.mp4",
                        duration_seconds=5,
                    )
                )

    def test_metered_usage_and_upgrade_usage_stages(self, tmp_path: Path) -> None:
        draft_usage = KlingModelPathVideoBackend.metered_usage(
            "kling-4.5-preview",
            VideoGenerationRequest(prompt="p", output_path=tmp_path / "d.mp4", duration_seconds=5, draft=True),
        )
        assert draft_usage.dimensions["video_stage"] == "draft"
        assert draft_usage.dimensions["resolution"] == "480p"

        upgrade_usage = KlingModelPathVideoBackend.metered_upgrade_usage(
            "kling-4.5-preview",
            VideoDraftUpgradeRequest(
                provider_draft_id="d1",
                target_resolution="1080p",
                output_path=tmp_path / "u.mp4",
                duration_seconds=5,
            ),
        )
        assert upgrade_usage.dimensions["video_stage"] == "draft_upgrade"
        assert upgrade_usage.dimensions["resolution"] == "1080p"


class TestDashScopeKlingV45Draft:
    @pytest.fixture
    def backend(self) -> DashScopeKlingV45VideoBackend:
        return DashScopeKlingV45VideoBackend(
            api_key="test-key",
            model="kling/kling-v4.5-preview-video-generation",
            base_url=_DASHSCOPE_BASE,
        )

    def test_describe_endpoint_exposes_draft_only_for_v45(self) -> None:
        ep_v45 = DashScopeKlingV45VideoBackend.describe_video_endpoint("kling/kling-v4.5-preview-video-generation")
        assert ep_v45.draft is not None
        assert ep_v45.draft.trigger == "resolution"
        assert ep_v45.draft.draft_resolutions == ("480p",)
        assert ep_v45.draft.upgrade_resolutions == ("1080p",)

        ep_flash = DashScopeKlingFlashVideoBackend.describe_video_endpoint("kling/kling-v4-flash-video-generation")
        assert ep_flash.draft is None

    async def test_draft_generate_captures_output_id_not_task_id(
        self, tmp_path: Path, backend: DashScopeKlingV45VideoBackend
    ) -> None:
        with capture_http() as router, bounded_poll_clock():
            submit = router.post(f"{_DASHSCOPE_BASE}/services/aigc/video-generation/video-synthesis").respond(
                200,
                json={"output": {"task_id": "ds-task-001", "task_status": "PENDING"}},
            )
            router.get(f"{_DASHSCOPE_BASE}/tasks/ds-task-001").respond(
                200,
                json={
                    "output": {
                        "task_id": "ds-task-001",
                        "id": "ds-draft-output-id-777",
                        "task_status": "SUCCEEDED",
                        "video_url": _VIDEO_URL,
                        "output_video_duration": 5,
                    }
                },
            )
            router.get(_VIDEO_URL).respond(200, content=b"ds-draft-mp4")

            result = await backend.generate(
                VideoGenerationRequest(
                    prompt="cyberpunk alley rain",
                    output_path=tmp_path / "ds_draft.mp4",
                    duration_seconds=5,
                    draft=True,
                )
            )

        body = request_json(only_request(submit))
        assert body["parameters"]["resolution"] == "480p"
        assert result.draft_output is not None
        assert result.draft_output.provider_draft_id == "ds-draft-output-id-777"
        assert result.draft_output.draft_resolution == "480p"

    async def test_draft_without_output_id_does_not_fallback_to_task_id(
        self, tmp_path: Path, backend: DashScopeKlingV45VideoBackend
    ) -> None:
        with capture_http() as router, bounded_poll_clock():
            router.post(f"{_DASHSCOPE_BASE}/services/aigc/video-generation/video-synthesis").respond(
                200,
                json={"output": {"task_id": "ds-task-002", "task_status": "PENDING"}},
            )
            router.get(f"{_DASHSCOPE_BASE}/tasks/ds-task-002").respond(
                200,
                json={
                    "output": {
                        "task_id": "ds-task-002",
                        "task_status": "SUCCEEDED",
                        "video_url": _VIDEO_URL,
                    }
                },
            )
            router.get(_VIDEO_URL).respond(200, content=b"mp4")

            result = await backend.generate(
                VideoGenerationRequest(
                    prompt="rain",
                    output_path=tmp_path / "ds_missing_id.mp4",
                    duration_seconds=5,
                    draft=True,
                )
            )
        assert result.draft_output is None

    async def test_upgrade_draft_sends_only_model_and_draft_id(
        self, tmp_path: Path, backend: DashScopeKlingV45VideoBackend
    ) -> None:
        with capture_http() as router, bounded_poll_clock():
            submit = router.post(f"{_DASHSCOPE_BASE}/services/aigc/video-generation/video-synthesis").respond(
                200,
                json={"output": {"task_id": "ds-up-001", "task_status": "PENDING"}},
            )
            router.get(f"{_DASHSCOPE_BASE}/tasks/ds-up-001").respond(
                200,
                json={
                    "output": {
                        "task_id": "ds-up-001",
                        "id": "ds-final-999",
                        "task_status": "SUCCEEDED",
                        "video_url": _VIDEO_URL,
                    }
                },
            )
            router.get(_VIDEO_URL).respond(200, content=b"ds-hd-mp4")

            result = await backend.upgrade_draft(
                VideoDraftUpgradeRequest(
                    provider_draft_id="ds-draft-output-id-777",
                    target_resolution="1080p",
                    output_path=tmp_path / "ds_hd.mp4",
                    duration_seconds=5,
                )
            )

        body = request_json(only_request(submit))
        assert body == {
            "model": "kling/kling-v4.5-preview-video-generation",
            "input": {"draft_id": "ds-draft-output-id-777"},
        }
        assert result.draft_output is None
        assert (tmp_path / "ds_hd.mp4").read_bytes() == b"ds-hd-mp4"

    async def test_upgrade_draft_maps_expired_error_and_rejects_bad_resolution(
        self, tmp_path: Path, backend: DashScopeKlingV45VideoBackend
    ) -> None:
        with pytest.raises(VideoCapabilityError):
            await backend.upgrade_draft(
                VideoDraftUpgradeRequest(
                    provider_draft_id="d1",
                    target_resolution="720p",
                    output_path=tmp_path / "o.mp4",
                    duration_seconds=5,
                )
            )

        with capture_http() as router:
            router.post(f"{_DASHSCOPE_BASE}/services/aigc/video-generation/video-synthesis").respond(
                400,
                json={"code": "InvalidParameter", "message": "draft_id has expired"},
            )
            with pytest.raises(DraftExpiredError):
                await backend.upgrade_draft(
                    VideoDraftUpgradeRequest(
                        provider_draft_id="d-old",
                        target_resolution="1080p",
                        output_path=tmp_path / "o.mp4",
                        duration_seconds=5,
                    )
                )

    def test_metered_upgrade_usage_stage(self, tmp_path: Path) -> None:
        usage = DashScopeKlingV45VideoBackend.metered_upgrade_usage(
            "kling/kling-v4.5-preview-video-generation",
            VideoDraftUpgradeRequest(
                provider_draft_id="d1",
                target_resolution="1080p",
                output_path=tmp_path / "u.mp4",
                duration_seconds=5,
            ),
        )
        assert usage.dimensions["video_stage"] == "draft_upgrade"
        assert usage.dimensions["resolution"] == "1080P"


class TestArkSeedance25Draft:
    def test_describe_endpoint_exposes_flag_draft_only_for_25(self) -> None:
        ep_25 = Seedance25VideoBackend.describe_video_endpoint("doubao-seedance-2-5-260101")
        assert ep_25.draft is not None
        assert ep_25.draft.trigger == "flag"
        assert ep_25.draft.draft_resolutions == ("480p",)
        assert ep_25.draft.upgrade_resolutions == ("1080p", "4k")

        ep_20 = Seedance2VideoBackend.describe_video_endpoint("doubao-seedance-2-0-260101")
        assert ep_20.draft is None

    @pytest.mark.parametrize("resolution", [None, " "])
    async def test_draft_flag_true_captures_task_id_while_regular_480p_does_not(
        self, tmp_path: Path, resolution: str | None
    ) -> None:
        backend = Seedance25VideoBackend(api_key="test-ark-key", model="doubao-seedance-2-5-260101")
        tasks_url = f"{ARK_BASE_URL}/contents/generations/tasks"

        # 1. Explicit draft=True
        with capture_http() as router, bounded_poll_clock():
            submit = router.post(tasks_url).respond(200, json={"id": "cgt-draft-100"})
            router.get(f"{tasks_url}/cgt-draft-100").respond(
                200,
                json={
                    "id": "cgt-draft-100",
                    "status": "succeeded",
                    "content": {"video_url": _VIDEO_URL},
                    "usage": {"completion_tokens": 48000},
                },
            )
            router.get(_VIDEO_URL).respond(200, content=b"ark-draft")
            draft_res = await backend.generate(
                VideoGenerationRequest(
                    prompt="mountain sunrise",
                    output_path=tmp_path / "ark_draft.mp4",
                    resolution=resolution,
                    duration_seconds=5,
                    draft=True,
                )
            )
        draft_body = request_json(only_request(submit))
        assert draft_body["draft"] is True
        assert draft_body["resolution"] == "480p"
        assert draft_res.draft_output is not None
        assert draft_res.draft_output.provider_draft_id == "cgt-draft-100"
        assert draft_res.draft_output.draft_resolution == "480p"

        # 2. Regular 480p (draft=False) MUST NOT send draft=True or capture draft_output
        with capture_http() as router, bounded_poll_clock():
            submit_plain = router.post(tasks_url).respond(200, json={"id": "cgt-plain-480"})
            router.get(f"{tasks_url}/cgt-plain-480").respond(
                200,
                json={
                    "id": "cgt-plain-480",
                    "status": "succeeded",
                    "content": {"video_url": _VIDEO_URL},
                    "usage": {"completion_tokens": 48000},
                },
            )
            router.get(_VIDEO_URL).respond(200, content=b"ark-plain")
            plain_res = await backend.generate(
                VideoGenerationRequest(
                    prompt="mountain sunrise",
                    output_path=tmp_path / "ark_plain.mp4",
                    resolution="480p",
                    duration_seconds=5,
                    draft=False,
                )
            )
        plain_body = request_json(only_request(submit_plain))
        assert "draft" not in plain_body
        assert plain_body["resolution"] == "480p"
        assert plain_res.draft_output is None

    async def test_seedance_2_rejects_draft_flag(self, tmp_path: Path) -> None:
        backend = Seedance2VideoBackend(api_key="test-ark-key", model="doubao-seedance-2-0-260101")
        with pytest.raises(VideoCapabilityError) as exc_info:
            await backend.generate(
                VideoGenerationRequest(
                    prompt="test",
                    output_path=tmp_path / "o.mp4",
                    draft=True,
                )
            )
        assert exc_info.value.code == "video_draft_unsupported"

    @pytest.mark.parametrize("target_res", ["1080p", "4k"])
    async def test_upgrade_draft_sends_draft_task_only(self, tmp_path: Path, target_res: str) -> None:
        backend = Seedance25VideoBackend(api_key="test-ark-key", model="doubao-seedance-2-5-260101")
        tasks_url = f"{ARK_BASE_URL}/contents/generations/tasks"
        with capture_http() as router, bounded_poll_clock():
            submit = router.post(tasks_url).respond(200, json={"id": "cgt-hd-200"})
            router.get(f"{tasks_url}/cgt-hd-200").respond(
                200,
                json={
                    "id": "cgt-hd-200",
                    "status": "succeeded",
                    "content": {"video_url": _VIDEO_URL},
                    "usage": {"completion_tokens": 243000},
                },
            )
            router.get(_VIDEO_URL).respond(200, content=b"ark-hd")
            result = await backend.upgrade_draft(
                VideoDraftUpgradeRequest(
                    provider_draft_id="cgt-draft-100",
                    target_resolution=target_res,
                    output_path=tmp_path / f"ark_{target_res}.mp4",
                    duration_seconds=5,
                )
            )

        body = request_json(only_request(submit))
        assert body == {
            "model": "doubao-seedance-2-5-260101",
            "content": [{"type": "draft_task", "draft_task": {"id": "cgt-draft-100"}}],
            "resolution": target_res,
            "watermark": False,
        }
        assert result.draft_output is None
        assert result.usage_tokens == 243000

    async def test_upgrade_draft_maps_expired_error_and_rejects_bad_resolution(self, tmp_path: Path) -> None:
        backend = Seedance25VideoBackend(api_key="test-ark-key", model="doubao-seedance-2-5-260101")
        tasks_url = f"{ARK_BASE_URL}/contents/generations/tasks"
        with pytest.raises(VideoCapabilityError):
            await backend.upgrade_draft(
                VideoDraftUpgradeRequest(
                    provider_draft_id="cgt-1",
                    target_resolution="720p",
                    output_path=tmp_path / "o.mp4",
                    duration_seconds=5,
                )
            )

        with capture_http() as router:
            router.post(tasks_url).respond(
                404,
                json={"error": {"code": "InvalidParameter", "message": "draft_task task_not_found"}},
            )
            with pytest.raises(DraftExpiredError):
                await backend.upgrade_draft(
                    VideoDraftUpgradeRequest(
                        provider_draft_id="cgt-expired",
                        target_resolution="1080p",
                        output_path=tmp_path / "o.mp4",
                        duration_seconds=5,
                    )
                )

        # Model/endpoint 404 or generic InvalidParameter must NOT invalidate the source draft
        from lib.backends.http_status_errors import ProviderRejectedError

        with capture_http() as router:
            router.post(tasks_url).respond(
                404,
                json={"error": {"code": "InvalidEndpointOrModel.NotFound", "message": "model does not exist"}},
            )
            with pytest.raises(ProviderRejectedError):
                await backend.upgrade_draft(
                    VideoDraftUpgradeRequest(
                        provider_draft_id="cgt-valid",
                        target_resolution="1080p",
                        output_path=tmp_path / "o.mp4",
                        duration_seconds=5,
                    )
                )

    def test_metered_usage_and_upgrade_usage_tokens(self, tmp_path: Path) -> None:
        draft_usage = Seedance25VideoBackend.metered_usage(
            "doubao-seedance-2-5-260101",
            VideoGenerationRequest(
                prompt="p",
                output_path=tmp_path / "d.mp4",
                aspect_ratio="16:9",
                duration_seconds=5,
                draft=True,
            ),
        )
        assert draft_usage.dimensions["video_stage"] == "draft"
        assert draft_usage.dimensions["resolution"] == "480p"
        assert draft_usage.quantities["video_tokens"] == pytest.approx(5 * 854 * 480 * 24 / 1024)

        upgrade_usage = Seedance25VideoBackend.metered_upgrade_usage(
            "doubao-seedance-2-5-260101",
            VideoDraftUpgradeRequest(
                provider_draft_id="cgt-1",
                target_resolution="4k",
                output_path=tmp_path / "u.mp4",
                aspect_ratio="16:9",
                duration_seconds=5,
            ),
        )
        assert upgrade_usage.dimensions["video_stage"] == "draft_upgrade"
        assert upgrade_usage.dimensions["resolution"] == "4k"
        assert upgrade_usage.quantities["video_tokens"] == pytest.approx(5 * 3840 * 2160 * 24 / 1024)
