"""百炼可灵的协议选择、能力上限与提交前校验。"""

from pathlib import Path

import pytest
from PIL import Image

from arcreel_catalog_core import BUILTIN_ENDPOINTS, check_catalog, parse_catalog
from arcreel_market_core.video_backend_contract import VideoCapabilities, VideoCapabilityError, VideoGenerationRequest
from lib.backends.backend_assembly.specs import builtin_model_spec, builtin_video_snapshot
from lib.backends.endpoint_prefill import dashscope_video_endpoint_for_name, infer_builtin_endpoint, infer_endpoint
from lib.backends.video_backends.dashscope import DASHSCOPE_VIDEO_BACKENDS
from lib.billing.metering import Priced, price_usage
from lib.capabilities.kernel import IncompatibleInputsError, RequestConditions
from lib.catalog import query as catalog
from lib.custom_provider.endpoints import get_endpoint_spec
from lib.generation.generation_result import GenerationAction, problem_from_task_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from tests.catalog_support import install_catalog
from tests.http_capture import capture_http

V45 = "dashscope-kling-v45-video"
FLASH = "dashscope-kling-flash-video"
OMNI = "dashscope-kling-omni-video"
MODELS = {
    V45: "kling/kling-v4.5-preview-video-generation",
    FLASH: "kling/kling-v4-flash-video-generation",
    OMNI: "kling/kling-v4-flash-omni-reference-video-generation",
}


@pytest.mark.parametrize(("endpoint", "model"), MODELS.items())
def test_catalog_assembly_and_prefill(monkeypatch, endpoint: str, model: str):
    name = model.removeprefix("kling/")
    assert infer_builtin_endpoint("dashscope", "video", name) == endpoint
    assert dashscope_video_endpoint_for_name(name) == endpoint
    assert dashscope_video_endpoint_for_name(model) == endpoint
    assert infer_endpoint(model, "openai") == endpoint
    assert infer_builtin_endpoint("dashscope", "video", model) == endpoint
    assert BUILTIN_ENDPOINTS[endpoint].since == "1.2.0"
    assert get_endpoint_spec(endpoint).image_url_input_supported

    # 测试单价只用来区分分辨率档位，不代表供应商报价。
    prices = {"480p": 1, "1080p": 3} if endpoint == V45 else {"720p": 2}
    raw = {
        "dataset_version": "2026-12-29T00:00:00Z",
        "entries": [
            {
                "maker": "kuaishou",
                "name": name,
                "display_name": name,
                "media_type": "video",
                "release_date": "2026-12-01",
                "facts": {
                    "durations": list(range(3, 46 if endpoint == V45 else 21)),
                    "resolutions": list(prices),
                    "first_frame": True,
                    "last_frame": endpoint != FLASH,
                    "text_to_video": True,
                    "max_reference_images": 10 if endpoint == OMNI else 0,
                },
                "price": {
                    "currency": "CNY",
                    "meters": [
                        {
                            "meter": "output_seconds",
                            "dims": ["resolution"],
                            "rows": [{"when": {"resolution": key}, "price": value} for key, value in prices.items()],
                            "defaults": {"resolution": "1080p" if endpoint == V45 else "720p"},
                        }
                    ],
                },
            }
        ],
        "builtin_providers": {
            "dashscope": {
                "models": [
                    {
                        "api_model_name": model,
                        "entry": f"kuaishou/{name}",
                        "endpoint": endpoint,
                        "min_app_version": "1.2.0",
                    }
                ],
                "defaults": {},
            }
        },
    }
    assert check_catalog(raw) == []
    install_catalog(monkeypatch, parse_catalog(raw), app_version="1.2.0")
    spec = builtin_model_spec("dashscope", "video", model)
    assert spec.endpoint == endpoint
    snapshot = builtin_video_snapshot("dashscope", model)
    assert snapshot.effective["max_reference_images"] == (10 if endpoint == OMNI else 0)
    assert snapshot.effective["last_frame"] is (endpoint != FLASH)
    assert snapshot.effective["max_prompt_chars"] == (52000 if endpoint == V45 else 26000)
    if endpoint == OMNI:
        for frame in ("first_frame", "last_frame"):
            with pytest.raises(IncompatibleInputsError):
                snapshot.for_request(RequestConditions("r2v", inputs=frozenset({frame, "reference_images"})))
    entry = catalog.provider_model_entry("dashscope", model, media_type="video")
    assert entry is not None
    usage = DASHSCOPE_VIDEO_BACKENDS[spec.registry_backend].metered_usage(
        model, VideoGenerationRequest(prompt="p", output_path=Path("out.mp4")), entry=entry
    )
    cost = price_usage(entry.price, usage, multiplier=1)
    assert isinstance(cost, Priced)
    assert cost.amount == (15 if endpoint == V45 else 10)


@pytest.mark.parametrize(
    ("model", "endpoint"),
    [
        ("kling/kling-v4-image-generation", "dashscope-kling-image"),
        ("kling-v3", "kling-video-audio"),
        ("kling-4.0", "kling-video-model-path"),
        ("kling-4.0-flash", "kling-video-model-path"),
        ("kling-v4-flash-video-generation", "kling-video-silent"),
        ("wan2.7-r2v", "dashscope-reference-voice-video"),
    ],
)
def test_existing_prefill_keeps_its_protocol(model: str, endpoint: str):
    assert infer_endpoint(model, "openai") == endpoint


@pytest.mark.parametrize(
    ("endpoint", "fields", "code"),
    [
        (V45, {"resolution": "720p"}, "video_resolution_not_supported"),
        (V45, {"end_image": Path("last.png")}, "video_end_image_requires_start_image"),
        (V45, {"reference_images": [Path("ref.png")]}, "video_reference_images_unsupported"),
        (V45, {"duration_seconds": 46}, "video_duration_not_supported"),
        (V45, {"aspect_ratio": "2:3"}, "video_aspect_ratio_not_supported"),
        (FLASH, {"end_image": Path("last.png")}, "video_last_frame_unsupported"),
        (
            FLASH,
            {"end_image": Path("last.png"), "video_capabilities": VideoCapabilities(last_frame=True)},
            "video_last_frame_unsupported",
        ),
        (
            V45,
            {"start_image": Path("first.png"), "video_capabilities": VideoCapabilities(first_frame=False)},
            "video_first_frame_unsupported",
        ),
        (FLASH, {"reference_images": [Path("ref.png")]}, "video_reference_images_unsupported"),
        (FLASH, {"resolution": "480p"}, "video_resolution_not_supported"),
        (FLASH, {"duration_seconds": 21}, "video_duration_not_supported"),
        (FLASH, {"aspect_ratio": "4:3"}, "video_aspect_ratio_not_supported"),
        (
            OMNI,
            {"start_image": Path("first.png"), "reference_images": [Path("ref.png")]},
            "video_reference_images_with_frames_unsupported",
        ),
        (
            OMNI,
            {"end_image": Path("last.png"), "reference_images": [Path("ref.png")]},
            "video_reference_images_with_frames_unsupported",
        ),
        (OMNI, {"reference_images": [Path("ref.png")] * 11}, "video_reference_images_exceeded"),
        (
            OMNI,
            {
                "reference_images": [Path("ref.png")] * 11,
                "video_capabilities": VideoCapabilities(max_reference_images=50),
            },
            "video_reference_images_exceeded",
        ),
        (OMNI, {"start_image": Path("first.png"), "aspect_ratio": "3:4"}, "video_aspect_ratio_not_supported"),
        (OMNI, {"start_image": Path("first.png"), "prompt": ""}, "prompt_text_empty"),
        (OMNI, {"resolution": "1080p"}, "video_resolution_not_supported"),
        (OMNI, {"duration_seconds": 21}, "video_duration_not_supported"),
    ],
)
async def test_invalid_model_inputs_are_rejected_before_submit(tmp_path: Path, endpoint: str, fields: dict, code: str):
    await _assert_rejection(tmp_path, endpoint, fields, code)


@pytest.mark.parametrize("endpoint", MODELS)
@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"duration_seconds": 2}, "video_duration_not_supported"),
        ({"duration_seconds": 3.5}, "video_duration_invalid"),
        ({"reference_audio_files": [Path("ref.wav")]}, "video_reference_audio_unsupported"),
        ({"generate_audio": False}, "video_audio_switch_not_supported"),
        ({"prompt": "  "}, "prompt_text_empty"),
    ],
)
async def test_shared_rejections(tmp_path: Path, endpoint: str, fields: dict, code: str):
    await _assert_rejection(tmp_path, endpoint, fields, code)


@pytest.mark.parametrize("endpoint", MODELS)
async def test_mixed_prompt_just_over_limit(tmp_path: Path, endpoint: str):
    scale = 2 if endpoint == V45 else 1
    prompt = "a" * (13000 * scale) + "云" * (5500 * scale) + "a"
    await _assert_rejection(tmp_path, endpoint, {"prompt": prompt}, "video_weighted_prompt_too_long")


@pytest.mark.parametrize(
    ("slot", "size", "fmt", "code"),
    [
        ("start_image", (300, 300), "WEBP", "image_reference_image_format_unsupported"),
        ("end_image", (300, 299), "PNG", "image_reference_image_too_small"),
        ("end_image", (300, 751), "JPEG", "image_reference_image_aspect_ratio_out_of_range"),
        ("reference_images", (751, 300), "JPEG", "image_reference_image_aspect_ratio_out_of_range"),
        ("reference_images", (300, 300), "PNG", "image_reference_image_size_exceeded"),
    ],
)
async def test_all_images_checked_before_first_url(
    tmp_path: Path, slot: str, size: tuple[int, int], fmt: str, code: str
):
    image = tmp_path / "frame.png"
    Image.new("RGB", size).save(image, format=fmt)
    if code == "image_reference_image_size_exceeded":
        with image.open("ab") as stream:
            stream.truncate(30 * 1024 * 1024 + 1)
    fields = {slot: [tmp_path / "valid.jpg", image] if slot == "reference_images" else image}
    await _assert_rejection(tmp_path, OMNI, fields, code)


@pytest.mark.parametrize(
    ("extension", "size", "code"),
    [
        (".webp", 500, "image_reference_image_format_unsupported"),
        (".jpg", 30 * 1024 * 1024 + 1, "image_reference_image_size_exceeded"),
    ],
)
async def test_remote_frame_uses_stored_format_and_size(
    monkeypatch, tmp_path: Path, extension: str, size: int, code: str
):
    monkeypatch.setattr("lib.backends.external_image_inputs._image_metadata_lookup", lambda path: (extension, size))
    await _assert_rejection(tmp_path, FLASH, {"start_image": tmp_path / "remote.png"}, code)


async def _assert_rejection(tmp_path: Path, endpoint: str, fields: dict, code: str):
    backend = DASHSCOPE_VIDEO_BACKENDS[endpoint](api_key="sk", model="alias")
    request = VideoGenerationRequest(**{"prompt": "p", "output_path": tmp_path / "out.mp4", **fields})
    with capture_http() as router, pytest.raises(VideoCapabilityError) as exc:
        await backend.generate(request)
    assert exc.value.code == code
    assert router.calls.call_count == 0
    if code in {"prompt_text_empty", "video_weighted_prompt_too_long"}:
        problem = problem_from_task_failure(encode_task_failure_message(exc.value))
        assert problem.code == code
        assert problem.action == GenerationAction.FIX_INPUT
