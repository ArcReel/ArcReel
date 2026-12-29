"""PixVerse 端点预填、装配与协议上限。"""

import pytest

from arcreel_catalog_core import BUILTIN_ENDPOINTS
from lib.backends.backend_assembly.specs import get_provider_spec
from lib.backends.endpoint_prefill import dashscope_video_endpoint_for_name, infer_builtin_endpoint, infer_endpoint
from lib.backends.video_backends.registry import describe_video_endpoint
from lib.capabilities.kernel import AudioProtocol
from lib.custom_provider.endpoints import get_endpoint_spec

_ENDPOINT = "dashscope-pixverse-reference-video"
_MODEL = "pixverse/pixverse-v7-r2v"


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (_MODEL, _ENDPOINT),
        ("pixverse-v7-r2v", _ENDPOINT),
        ("pixverse/custom-r2v", _ENDPOINT),
        ("pixverse/pixverse-v7-t2v", "dashscope-pixverse-video"),
        ("PIXVERSE-V7-IT2V", "dashscope-pixverse-video"),
        ("pixverse/pixverse-v6-max-t2v", "dashscope-pixverse-video"),
        ("pixverse-v6-max-it2v", "dashscope-pixverse-video"),
        ("wan2.7-r2v", "dashscope-reference-voice-video"),
    ],
)
def test_endpoint_prefill(model: str, expected: str):
    assert dashscope_video_endpoint_for_name(model) == expected
    assert infer_builtin_endpoint("dashscope", "video", model) == expected
    assert infer_endpoint(model, "openai") == expected


def test_builtin_and_custom_pixverse_reference_capabilities():
    assert BUILTIN_ENDPOINTS[_ENDPOINT].since == "1.2.0"
    spec = get_provider_spec("dashscope", "video", _ENDPOINT)
    endpoint = describe_video_endpoint(spec.registry_backend, _MODEL, None)
    describe = get_endpoint_spec(_ENDPOINT).describe_video
    assert describe is not None
    assert describe(_MODEL, None) == endpoint
    assert endpoint.slots == {"reference_images", "reference_audio"}
    assert endpoint.audio == AudioProtocol.SWITCH
    assert endpoint.limits == {
        "max_reference_images": 30,
        "max_reference_audio_count": 5,
        "max_reference_audio_total_seconds": 30,
        "max_prompt_chars": 20000,
    }
