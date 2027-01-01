from tests.happywan_support import FIXTURES as _FIXTURES

"""HappyWan 官方协议：经 HTTP 边界验证映射、计量与提交前拒绝。"""

import base64
import wave
from pathlib import Path

import pytest
from PIL import Image

from arcreel_market_core.video_backend_contract import VideoCapabilityError, VideoGenerationRequest
from lib.backends.video_backends.dashscope import DASHSCOPE_VIDEO_BACKENDS
from lib.custom_provider.capabilities import synthesize_video_capabilities
from lib.generation.generation_result import GenerationAction
from tests.fakes import bounded_poll_clock
from tests.happywan_support import BASE as _BASE
from tests.happywan_support import VIDEO as _VIDEO
from tests.happywan_support import assert_structured_failure_renders as _assert_structured_failure_renders
from tests.happywan_support import catalog_entry as _entry
from tests.http_capture import capture_http, only_request, request_json


def _wav(path: Path, seconds: int = 2) -> Path:
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\x00\x00" * (8000 * seconds))
    return path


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
