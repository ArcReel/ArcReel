"""方舟视频仅在请求指定分辨率时发送 resolution。"""

import pytest

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.backends.video_backends.ark import Seedance2VideoBackend
from tests.http_capture import capture_http, only_request, request_json


@pytest.mark.parametrize("resolution", [None, "720p"])
async def test_resolution_in_submitted_request(tmp_path, resolution):
    backend = Seedance2VideoBackend(api_key="test", model="ep-test", base_url="https://ark.test/api/v3")
    request = VideoGenerationRequest(
        prompt="x", output_path=tmp_path / "o.mp4", aspect_ratio="9:16", duration_seconds=5, resolution=resolution
    )
    with capture_http() as router:
        submit = router.post("https://ark.test/api/v3/contents/generations/tasks").respond(200, json={"id": "job"})
        await backend._create_task(request)

    body = request_json(only_request(submit))
    assert body["ratio"] == "9:16"
    assert body["duration"] == 5
    if resolution is None:
        assert "resolution" not in body
    else:
        assert body["resolution"] == resolution
