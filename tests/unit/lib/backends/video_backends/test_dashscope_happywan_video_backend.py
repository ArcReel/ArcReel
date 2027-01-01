"""HappyWan 官方协议：经 HTTP 边界验证映射、计量与提交前拒绝。"""

import base64
import json
import wave
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from PIL import Image

from arcreel_catalog_core import CatalogEntry, check_catalog, parse_catalog
from arcreel_market_core.video_backend_contract import VideoCapabilityError, VideoGenerationRequest
from lib.backends.endpoint_prefill import infer_builtin_endpoint, infer_endpoint
from lib.backends.video_backends.dashscope import DASHSCOPE_VIDEO_BACKENDS
from lib.backends.video_capabilities import entry_video_facts, resolve_video_model
from lib.billing.metering import Priced, price_usage
from lib.capabilities.kernel import IncompatibleInputsError, RequestConditions
from lib.custom_provider.capabilities import synthesize_video_capabilities
from lib.generation.generation_result import GenerationAction, problem_from_task_failure
from lib.generation.task_failure import render_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import _ as translate_key
from lib.i18n.display_names import DisplayNames
from tests.catalog_support import install_catalog
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json

_BASE = "https://ws-test.cn-beijing.maas.aliyuncs.com/api/v1"
_VIDEO = "https://cdn.example.invalid/happywan.mp4"


_FIXTURES = Path(__file__).resolve().parents[4] / "fixtures/provider_contracts"
_CATALOG_PATH = _FIXTURES / "dashscope-happywan.catalog.json"


def _entry(name: str = "happywan") -> CatalogEntry:
    data = parse_catalog(json.loads(_CATALOG_PATH.read_text()))
    return next(entry for entry in data.entries if entry.name == name)


def _wav(path: Path, seconds: int = 2) -> Path:
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\x00\x00" * (8000 * seconds))
    return path


@pytest.mark.parametrize("model", ["happywan", "happywan-prime", "custom-video-alias"])
async def test_text_generation_uses_endpoint_contract_and_output_seconds(tmp_path: Path, model: str):
    backend_cls = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"]
    backend = backend_cls(api_key="sk-test", model=model, wan3_base_url=_BASE)
    request = VideoGenerationRequest(
        prompt="A cat on a roof",
        output_path=tmp_path / "out.mp4",
        duration_seconds=5,
        resolution="1080p",
        aspect_ratio="21:9",
        generate_audio=False,
        seed=42,
    )
    with capture_http() as router, bounded_poll_clock():
        submit = router.post(f"{_BASE}/services/aigc/video-generation/video-synthesis").respond(
            200,
            json={"output": {"task_id": "hw-1", "task_status": "PENDING"}},
        )
        poll = router.get(f"{_BASE}/tasks/hw-1").respond(
            200,
            json={
                "output": {"task_status": "SUCCEEDED", "video_url": _VIDEO},
                "usage": {"duration": 8.5, "input_video_duration": 0, "output_video_duration": 5.25},
            },
        )
        download = router.get(_VIDEO).respond(200, content=b"video")
        result = await backend.generate(request)
    sent = only_request(submit)
    assert sent.headers["X-DashScope-Async"] == "enable"
    assert sent.headers["Authorization"] == "Bearer sk-test"
    assert request_json(sent) == {
        "model": model,
        "input": {"prompt": "A cat on a roof"},
        "parameters": {
            "resolution": "1080P",
            "duration": 5,
            "ratio": "21:9",
            "watermark": False,
            "audio": False,
            "reference_task_type": "auto",
        },
    }
    assert poll.call_count == 1
    assert result.task_id == "hw-1"
    assert result.video_path.read_bytes() == b"video"
    assert "Authorization" not in only_request(download).headers
    usage = backend_cls.metered_usage(model, request, result)
    assert usage.quantities["output_seconds"] == 5.25
    assert usage.quantities["input_video_seconds"] == 0
    assert usage.dimensions["resolution"] == "1080P"


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"resolution": "4k"}, "video_resolution_not_supported"),
        ({"duration_seconds": 1}, "video_duration_not_supported"),
        ({"duration_seconds": 46}, "video_duration_not_supported"),
        ({"duration_seconds": 2.5}, "video_duration_invalid"),
        (
            {"start_image": Path("start.png"), "reference_images": [Path("ref.png")]},
            "video_reference_images_with_frames_unsupported",
        ),
        (
            {"end_image": Path("end.png"), "reference_audio_files": [Path("ref.wav")]},
            "video_reference_images_with_frames_unsupported",
        ),
        ({"reference_images": [Path("ref.png")] * 51}, "video_reference_images_exceeded"),
        ({"reference_audio_files": [Path("ref.wav")] * 11}, "video_reference_audio_exceeded"),
        ({"prompt": "p" * 25001}, "video_prompt_too_long"),
        ({"aspect_ratio": "3:2"}, "video_aspect_ratio_not_supported"),
    ],
)
async def test_invalid_request_is_rejected_without_billable_submission(tmp_path: Path, fields: dict, code: str):
    entry = _entry()
    backend = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"](api_key="sk", model="happywan").with_catalog_entry(
        entry
    )
    request = VideoGenerationRequest(**{"prompt": "p", "output_path": tmp_path / "out.mp4", **fields})
    with capture_http() as router:
        with pytest.raises(VideoCapabilityError) as error:
            await backend.generate(request)
        assert error.value.code == code
        assert router.calls.call_count == 0


@pytest.mark.invariant
@example(mode="direct", limit=None)
@example(mode="direct", limit=20)
@example(mode="none", limit=20)
@given(mode=st.sampled_from(["direct", "none"]), limit=st.one_of(st.none(), st.integers(min_value=0, max_value=45)))
def test_unbound_alias_reference_audio_total_respects_endpoint_and_override(mode: str, limit: int | None):
    overrides: dict[str, object] = {"reference_audio_mode": mode, "max_reference_audio_count": 10}
    if limit is not None:
        overrides["max_reference_audio_total_seconds"] = limit
    caps = synthesize_video_capabilities(
        endpoint="dashscope-happywan-video", model_id="relay-alias", overrides=overrides
    )
    if mode == "none":
        assert caps.max_reference_audio_total_seconds is None
    else:
        assert caps.max_reference_audio_total_seconds == (45 if limit is None else limit)


@pytest.mark.parametrize("model", ["happywan", "relay-alias"])
async def test_reference_audio_combined_duration_is_rejected_before_submit(tmp_path: Path, model: str):
    paths = [_wav(tmp_path / "one.wav", 23), _wav(tmp_path / "two.wav", 23)]
    backend = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"](api_key="sk", model=model)
    caps = None
    if model == "relay-alias":
        caps = synthesize_video_capabilities(
            endpoint="dashscope-happywan-video",
            model_id=model,
            overrides={"reference_audio_mode": "direct", "max_reference_audio_count": 10},
        )
    else:
        backend = backend.with_catalog_entry(_entry())
    with capture_http() as router:
        with pytest.raises(VideoCapabilityError) as error:
            await backend.generate(
                VideoGenerationRequest(
                    prompt="p", output_path=tmp_path / "o.mp4", reference_audio_files=paths, video_capabilities=caps
                )
            )
        assert error.value.code == "video_reference_audio_duration_exceeded"
        assert router.calls.call_count == 0


@pytest.mark.parametrize("mode", ["frames", "last_frame", "references", "audio_only"])
async def test_media_mapping_preserves_roles_and_order(tmp_path: Path, mode: str):
    first, last = _FIXTURES / "320x240.heic", _FIXTURES / "1024x740.heif"
    fields: dict
    if mode == "references":
        ref = tmp_path / "ref.png"
        Image.new("RGB", (240, 240), (20, 50, 80)).save(ref)
        other = tmp_path / "other.png"
        Image.new("RGB", (240, 240), (80, 50, 20)).save(other)
        images = [ref] * 49 + [other]
        clips = [_wav(tmp_path / "voice.wav")] * 9 + [_wav(tmp_path / "other.wav", seconds=3)]
        fields = {"reference_images": images, "reference_audio_files": clips}
        expected = [("reference_image", "image/png", image) for image in images]
        expected.extend(("reference_audio", "audio/wav", clip) for clip in clips)
    elif mode == "frames":
        fields = {"start_image": first, "end_image": last}
        expected = [("first_frame", "image/heic", first), ("last_frame", "image/heif", last)]
    elif mode == "last_frame":
        fields = {"end_image": last}
        expected = [("last_frame", "image/heif", last)]
    else:
        audio = _wav(tmp_path / "voice.wav")
        fields = {"reference_audio_files": [audio]}
        expected = [("reference_audio", "audio/wav", audio)]
    backend = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"](
        api_key="sk",
        model="happywan-prime",
        wan3_base_url=_BASE,
    ).with_catalog_entry(_entry("happywan-prime"))
    with capture_http() as router, bounded_poll_clock():
        submit = router.post(f"{_BASE}/services/aigc/video-generation/video-synthesis").respond(
            200,
            json={"output": {"task_id": "media"}},
        )
        router.get(f"{_BASE}/tasks/media").respond(
            200,
            json={
                "output": {"task_status": "SUCCEEDED", "video_url": _VIDEO},
                "usage": {"output_video_duration": 2},
            },
        )
        router.get(_VIDEO).respond(200, content=b"video")
        await backend.generate(
            VideoGenerationRequest(
                prompt="p",
                output_path=tmp_path / "out.mp4",
                duration_seconds=2,
                resolution="480p",
                aspect_ratio="3:2" if mode == "last_frame" else "4:3",
                **fields,
            )
        )
    body = request_json(only_request(submit))
    assert body["input"]["media"] == [
        {"type": role, "url": f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode()}
        for role, mime, path in expected
    ]
    assert body["parameters"]["ratio"] == ("adaptive" if mode in {"frames", "last_frame"} else "4:3")
    assert body["parameters"]["reference_task_type"] == ("auto" if mode in {"frames", "last_frame"} else "reference")
    assert body["parameters"]["duration"] == 2
    assert body["parameters"]["resolution"] == "480P"


@pytest.mark.parametrize(
    ("model", "resolution", "expected_cost"),
    [
        ("happywan", "480p", 2.4),
        ("happywan", "720p", 4.8),
        ("happywan", "1080p", 9.6),
        ("happywan-prime", "480p", 3.6),
        ("happywan-prime", "720p", 7.2),
        ("happywan-prime", "1080p", 14.4),
    ],
)
def test_catalog_contract_prices_only_generated_seconds(monkeypatch, model: str, resolution: str, expected_cost: float):
    from lib.backends.backend_assembly.specs import builtin_model_spec
    from lib.catalog import query as catalog

    raw = json.loads(_CATALOG_PATH.read_text())
    assert check_catalog(raw) == []
    install_catalog(monkeypatch, parse_catalog(raw), app_version="0.40.1")
    entry = catalog.provider_model_entry("dashscope", model, media_type="video")
    assert entry is not None
    spec = builtin_model_spec("dashscope", "video", model)
    assert spec.endpoint == "dashscope-happywan-video"
    backend_cls = DASHSCOPE_VIDEO_BACKENDS[spec.endpoint]
    request = VideoGenerationRequest(prompt="p", output_path=Path("out.mp4"), resolution=resolution, duration_seconds=8)
    usage = backend_cls.metered_usage(model, request, entry=entry)
    price = price_usage(entry.price, usage, multiplier=1)
    assert isinstance(price, Priced)
    assert price.currency == "CNY"
    assert price.amount == pytest.approx(expected_cost)


@pytest.mark.invariant
@given(inputs=st.sets(st.sampled_from(["first_frame", "last_frame", "reference_images", "reference_audio"])))
def test_capability_snapshot_rejects_exactly_the_incompatible_media_groups(inputs: set[str]):
    endpoint = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"].describe_video_endpoint("alias")
    request = RequestConditions("r2v", inputs=frozenset(inputs))
    if inputs & {"first_frame", "last_frame"} and inputs & {"reference_images", "reference_audio"}:
        with pytest.raises(IncompatibleInputsError):
            resolve_video_model(endpoint, entry_video_facts(_entry()), request=request)
    else:
        snapshot = resolve_video_model(endpoint, entry_video_facts(_entry()), request=request)
        assert snapshot.effective["last_frame"] is True
        assert snapshot.effective["max_reference_images"] == 50


@pytest.mark.parametrize("reported", [None, "NaN", -1, 0, 1000000])
async def test_resume_uses_request_fallback_for_invalid_output_seconds_without_resubmitting(
    tmp_path: Path, reported: object
):
    backend_cls = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"]
    backend = backend_cls(api_key="sk", model="happywan", wan3_base_url=_BASE)
    request = VideoGenerationRequest(prompt="p", output_path=tmp_path / "resume.mp4", duration_seconds=7)
    with capture_http() as router, bounded_poll_clock():
        router.get(f"{_BASE}/tasks/existing").respond(
            200,
            json={
                "output": {"task_status": "SUCCEEDED", "video_url": _VIDEO},
                "usage": {"duration": 99, "output_video_duration": reported},
            },
        )
        router.get(_VIDEO).respond(200, content=b"resumed")
        result = await backend.resume_video("existing", request)
        assert [(call.request.method, str(call.request.url)) for call in router.calls] == [
            ("GET", f"{_BASE}/tasks/existing"),
            ("GET", _VIDEO),
        ]
    assert request.output_path.read_bytes() == b"resumed"
    assert result.duration_seconds == 7
    assert backend_cls.metered_usage("happywan", request, result).quantities["output_seconds"] == 7


@pytest.mark.parametrize(
    ("role", "size"),
    [
        ("start_image", (239, 240)),
        ("end_image", (8001, 240)),
        ("reference_images", (240, 1921)),
    ],
)
async def test_invalid_image_dimensions_are_rejected_for_every_slot(tmp_path: Path, role: str, size: tuple[int, int]):
    path = tmp_path / "image.png"
    Image.new("RGB", size).save(path)
    fields = {role: [path] if role == "reference_images" else path}
    backend = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"](api_key="sk", model="happywan").with_catalog_entry(
        _entry()
    )
    with capture_http() as router:
        with pytest.raises(VideoCapabilityError) as error:
            await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", **fields))
        assert error.value.code == "video_image_constraints_invalid"
        assert router.calls.call_count == 0
    _assert_structured_failure_renders(error.value, "video_image_constraints_invalid", GenerationAction.FIX_INPUT)


@pytest.mark.parametrize("oversized_file", [False, True], ids=["aspect-ratio", "file-size"])
async def test_local_heic_constraints_reject_before_submit(tmp_path: Path, oversized_file: bool):
    path = _FIXTURES / "2080x240.heic"
    if oversized_file:
        path = tmp_path / "large.heic"
        with path.open("wb") as image:
            image.write((_FIXTURES / "320x240.heic").read_bytes())
            image.truncate(30 * 1024 * 1024 + 1)
    backend = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"](api_key="sk", model="happywan")
    with capture_http() as router:
        with pytest.raises(VideoCapabilityError) as error:
            await backend.generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", start_image=path)
            )
        assert error.value.code == "video_image_constraints_invalid"
        assert router.calls.call_count == 0


@pytest.mark.parametrize(
    ("seconds", "size_bytes", "code"),
    [
        (1, 0, "audio_duration_out_of_range"),
        (46, 0, "audio_duration_out_of_range"),
        (2, 15 * 1024 * 1024 + 1, "upload_too_large"),
    ],
)
async def test_reference_audio_individual_limits_are_checked_before_submit(
    tmp_path: Path, seconds: int, size_bytes: int, code: str
):
    path = _wav(tmp_path / "voice.wav", seconds)
    if size_bytes:
        with path.open("ab") as audio:
            audio.truncate(size_bytes)
    backend = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"](api_key="sk", model="happywan").with_catalog_entry(
        _entry()
    )
    with capture_http() as router:
        with pytest.raises(VideoCapabilityError) as error:
            await backend.generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", reference_audio_files=[path])
            )
        assert error.value.code == code
        assert router.calls.call_count == 0
    _assert_structured_failure_renders(error.value, code, GenerationAction.FIX_INPUT)


@pytest.mark.parametrize(
    ("role", "code"),
    [
        ("start_image", "video_start_image_unreadable"),
        ("end_image", "video_end_image_unreadable"),
        ("reference_images", "video_reference_images_unreadable"),
    ],
)
async def test_unreadable_local_image_raises_slot_specific_registered_failure(tmp_path: Path, role: str, code: str):
    corrupt = tmp_path / "broken.heic"
    corrupt.write_bytes((_FIXTURES / "320x240.heic").read_bytes()[:64])
    fields = {role: [corrupt] if role == "reference_images" else corrupt}
    backend = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"](api_key="sk", model="happywan").with_catalog_entry(
        _entry()
    )
    with capture_http() as router:
        with pytest.raises(VideoCapabilityError) as error:
            await backend.generate(VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", **fields))
        assert error.value.code == code
        assert router.calls.call_count == 0
    _assert_structured_failure_renders(error.value, code, GenerationAction.GENERATE_DEPENDENCY)


async def test_reference_audio_total_still_rejects_when_known_clips_already_exceed_limit(tmp_path: Path):
    unprobed = tmp_path / "broken.mp3"
    unprobed.write_bytes(b"not-audio")
    paths = [_wav(tmp_path / "a.wav", 23), _wav(tmp_path / "b.wav", 23), unprobed]
    backend = DASHSCOPE_VIDEO_BACKENDS["dashscope-happywan-video"](api_key="sk", model="happywan").with_catalog_entry(
        _entry()
    )
    with capture_http() as router:
        with pytest.raises(VideoCapabilityError) as error:
            await backend.generate(
                VideoGenerationRequest(prompt="p", output_path=tmp_path / "out.mp4", reference_audio_files=paths)
            )
        assert error.value.code == "video_reference_audio_duration_exceeded"
        assert router.calls.call_count == 0


def test_happywan_endpoint_prefill_reaches_builtin_and_custom_paths():
    for model in ("happywan", "happywan-prime", "proxy/happywan-prime"):
        assert infer_builtin_endpoint("dashscope", "video", model) == "dashscope-happywan-video"
        assert infer_endpoint(model, "openai", "video") == "dashscope-happywan-video"


def _assert_structured_failure_renders(
    error: VideoCapabilityError, code: str, expected_action: GenerationAction
) -> None:
    encoded = encode_task_failure_message(error)
    assert encoded.startswith(f"[{code}]")
    problem = problem_from_task_failure(encoded)
    assert problem.code == code
    assert problem.action == expected_action
    for locale in ("zh", "en", "ru", "vi"):
        rendered = render_failure(
            encoded,
            lambda key, loc=locale, **kw: translate_key(key, locale=loc, **kw),
            DisplayNames(providers={}, models={}, deleted_provider="deleted"),
        )
        assert rendered is not None
        assert code not in rendered
