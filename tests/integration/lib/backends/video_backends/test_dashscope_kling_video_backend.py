"""百炼可灵直出请求、外部图片租约、用量与断点续跑。"""

from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from arcreel_market_core.video_backend_contract import ResumeExpiredError, VideoGenerationRequest
from lib.backends.external_image_inputs import external_image_lease_context
from lib.backends.video_backends.dashscope import DASHSCOPE_VIDEO_BACKENDS
from lib.backends.video_backends.registry import create_backend
from lib.custom_provider.endpoints import ProviderConnectionSnapshot, get_endpoint_spec
from tests.fakes import bounded_poll_clock, captured_provider_job_ids
from tests.http_capture import HttpMockRouter, capture_http, only_request, request_json

V45 = "dashscope-kling-v45-video"
FLASH = "dashscope-kling-flash-video"
OMNI = "dashscope-kling-omni-video"
BASE = "https://maas.example.com/api/v1"
SUBMIT = f"{BASE}/services/aigc/video-generation/video-synthesis"
POLL = f"{BASE}/tasks/job"
VIDEO = "https://cdn.example.com/out.mp4"


def _success(router: HttpMockRouter, usage: dict):
    router.get(POLL).respond(json={"output": {"task_status": "SUCCEEDED", "video_url": VIDEO}, "usage": usage})
    router.get(VIDEO).respond(content=b"video")


@pytest.mark.parametrize(
    ("endpoint", "resolution", "clarity", "billed", "duration", "ratio"),
    [
        (V45, None, {"resolution": "1080p"}, "1080P", 45, "4:3"),
        (V45, "480P", {"resolution": "480p"}, "480P", 3, "3:4"),
        (FLASH, None, {"mode": "std"}, "720P", 20, "21:9"),
        (OMNI, "720P", {"mode": "std"}, "720P", 3, "1:1"),
    ],
)
async def test_submit_estimate_settle_and_resume(
    tmp_path: Path, endpoint: str, resolution: str | None, clarity: dict, billed: str, duration: int, ratio: str
):
    backend = create_backend(
        endpoint, api_key="sk", model="relay", base_url="https://other.example", wan3_base_url=BASE
    )
    scale = 2 if endpoint == V45 else 1
    prompt = "a" * (13000 * scale) + "云" * (5500 * scale)
    request = VideoGenerationRequest(
        prompt=prompt,
        output_path=tmp_path / "out.mp4",
        seed=42,
        resolution=resolution,
        aspect_ratio=ratio,
        duration_seconds=duration,
        task_id="local",
        execution_endpoint=endpoint,
    )
    meter = DASHSCOPE_VIDEO_BACKENDS[endpoint].metered_usage
    estimate = meter("relay", request)
    with capture_http() as router, bounded_poll_clock(), captured_provider_job_ids() as persisted:
        submit = router.post(SUBMIT).respond(json={"output": {"task_id": "job"}})
        _success(router, {"output_video_duration": "10.25", "duration": 12, "audio": True, "SR": billed})
        result = await backend.generate(request)
    sent = only_request(submit)
    assert sent.headers["X-DashScope-Async"] == "enable"
    assert request_json(sent) == {
        "model": "relay",
        "input": {"prompt": prompt},
        "parameters": {**clarity, "duration": duration, "aspect_ratio": ratio, "watermark": False},
    }
    assert [(row["endpoint"], row["base_url"], row["job_id"]) for row in persisted] == [(endpoint, BASE, "job")]
    assert result.generate_audio is True
    assert result.video_path.read_bytes() == b"video"
    settled = meter("relay", request, result)
    assert estimate.dimensions == settled.dimensions
    assert estimate.dimensions["resolution"] == billed
    assert estimate.dimensions["audio"] is True
    assert estimate.quantities["output_seconds"] == duration
    assert settled.quantities["output_seconds"] == 10.25

    resumed_backend = DASHSCOPE_VIDEO_BACKENDS[endpoint](
        model="relay", api_key="sk", wan3_base_url="https://new.example"
    )
    with capture_http() as router, bounded_poll_clock():
        _success(router, {"duration": "6.75"})
        resumed = await resumed_backend.resume_video(
            "job", replace(request, submitted_base_url=persisted[0]["base_url"])
        )
        assert [call.request.method for call in router.calls] == ["GET", "GET"]
    assert resumed.duration_seconds == 7
    assert meter("relay", request, resumed).quantities["output_seconds"] == 6.75


@pytest.mark.parametrize("endpoint", [V45, FLASH, OMNI])
async def test_unknown_expires_without_resubmission(tmp_path: Path, endpoint: str):
    backend = DASHSCOPE_VIDEO_BACKENDS[endpoint](api_key="sk", base_url=BASE)
    with capture_http() as router, bounded_poll_clock():
        router.get(POLL).respond(json={"output": {"task_status": "UNKNOWN"}})
        with pytest.raises(ResumeExpiredError):
            await backend.resume_video("job", VideoGenerationRequest(prompt="", output_path=tmp_path / "out.mp4"))
        assert [call.request.method for call in router.calls] == ["GET"]


@pytest.mark.parametrize(
    ("endpoint", "roles", "prompt", "send_ratio"),
    [
        (V45, ["first_frame", "last_frame"], "", False),
        (FLASH, ["first_frame"], "", False),
        (OMNI, ["last_frame"], "p", True),
        (OMNI, ["first_frame", "last_frame"], "p", True),
        (OMNI, ["refer"] * 10, "p", True),
    ],
)
async def test_custom_alias_uses_only_signed_media(
    monkeypatch, tmp_path: Path, endpoint: str, roles: list[str], prompt: str, send_ratio: bool
):
    backend = get_endpoint_spec(endpoint).build_backend(ProviderConnectionSnapshot(None, "relay", BASE, "sk"), "alias")
    paths = [tmp_path / f"{index}.jpg" for index in range(len(roles))]
    for path in paths:
        Image.new("RGB", (300, 750)).save(path)
    urls = [f"https://signed.example.com/{path.name}" for path in paths]
    supply = AsyncMock()
    supply.issue_url_for_path.side_effect = [(url, str(i)) for i, url in enumerate(urls)]
    monkeypatch.setattr("lib.backends.external_image_inputs._supply_adapter", supply)
    request = VideoGenerationRequest(
        prompt=prompt,
        output_path=tmp_path / "out.mp4",
        aspect_ratio="16:9",
        start_image=paths[0] if "first_frame" in roles else None,
        end_image=paths[-1] if "last_frame" in roles else None,
        reference_images=paths if "refer" in roles else None,
    )
    with (
        external_image_lease_context(holder_kind="task", holder_id="local", session_factory=object()),
        capture_http() as router,
        bounded_poll_clock(),
    ):
        submit = router.post(SUBMIT).respond(json={"output": {"task_id": "job"}})
        _success(router, {})
        result = await backend.generate(request)
    body = request_json(only_request(submit))
    assert body["input"] == {
        **({"prompt": prompt} if prompt else {}),
        "media": [{"type": role, "url": url} for role, url in zip(roles, urls, strict=True)],
    }
    if send_ratio:
        assert body["parameters"]["aspect_ratio"] == "16:9"
    else:
        assert "aspect_ratio" not in body["parameters"]
    assert [call.kwargs["path"] for call in supply.issue_url_for_path.await_args_list] == paths
    assert supply.mark_outcome.await_args.kwargs["outcome"] == "settled"
    usage = DASHSCOPE_VIDEO_BACKENDS[endpoint].metered_usage("alias", request, result)
    assert usage.quantities["output_seconds"] == request.duration_seconds
    assert usage.quantities["input_images"] == roles.count("refer")
