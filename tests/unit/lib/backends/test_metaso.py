"""秘塔科技赞助商预设：发现打到 /api/minimax/v1/models、视频模型统一落 minimax-h3 并带路径覆盖。

预设的 base_url 保持裸域名供路径覆盖拼接，模型发现按 ``discovery_base_url`` 打到子路径下的
模型列表。预设下线后（``SPONSOR_PRESETS`` 清空），按发现结果保存的供应商与模型行照常发出同样的请求。
"""

from pathlib import Path

import pytest

from arcreel_market_core.video_backend_contract import VideoGenerationRequest
from lib.config import sponsors
from lib.custom_provider.discovery import discover_models
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from tests.custom_backend_support import create_custom_backend
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request

ROOT = "https://metaso.cn"
MODELS_URL = f"{ROOT}/api/minimax/v1/models"
H3_PATHS = {
    "submit": "/api/minimax/v2/video_generation",
    "poll": "/api/minimax/v2/query/video_generation/{{ task_id }}",
}

# 模型 ID → 发现给出的（调用端点, 路径覆盖）。seedance-* 与 happywan 按名字会推断到方舟 /
# 百炼端点，预设统一改写到 minimax-h3；MiniMax-H3-Image 是异步生图协议，预设不改写。
DISCOVERED = {
    "MiniMax-H3": ("minimax-h3", H3_PATHS),
    "seedance-2.0": ("minimax-h3", H3_PATHS),
    "seedance-2.5": ("minimax-h3", H3_PATHS),
    "happywan": ("minimax-h3", H3_PATHS),
    "MiniMax-H3-Image": ("minimax-h3-image", None),
}


async def _discover(model_ids) -> list[dict]:
    with capture_http() as router:
        route = router.get(MODELS_URL).respond(json={"data": [{"id": mid} for mid in model_ids]})
        models = await discover_models(discovery_format="openai", base_url=ROOT, api_key="test-key")
        assert only_request(route).headers["authorization"] == "Bearer test-key"
    return models


async def test_discovery_hits_preset_models_url_and_assigns_endpoints():
    models = {m["model_id"]: m for m in await _discover(DISCOVERED)}

    assert {mid: (m["endpoint"], m["path_overrides"]) for mid, m in models.items()} == DISCOVERED


class RequestCaptured(BaseException):
    """Stop at the transport without depending on SDK-specific response parsing."""


@pytest.mark.parametrize("sunset", [False, True], ids=["sponsored", "sunset"])
@pytest.mark.parametrize("model", ["MiniMax-H3", "seedance-2.5", "happywan"])
async def test_saved_metaso_models_send_metaso_requests(monkeypatch, tmp_path: Path, model: str, sunset: bool):
    (item,) = await _discover([model])
    provider = CustomProvider(
        id=1, display_name="秘塔科技", discovery_format="openai", base_url=ROOT, api_key="test-key"
    )
    row = CustomProviderModel(
        model_id=item["model_id"],
        display_name=item["display_name"],
        endpoint=item["endpoint"],
        path_overrides=item["path_overrides"],
    )
    if sunset:
        monkeypatch.setattr(sponsors, "SPONSOR_PRESETS", {})
    backend = create_custom_backend(
        provider=provider, model_id=row.model_id, endpoint=row.endpoint, path_overrides=row.path_overrides
    )
    output = tmp_path / "out"

    with capture_http() as router, bounded_poll_clock():
        router.post(f"{ROOT}/api/minimax/v2/video_generation").respond(json={"task_id": "job"})
        router.get(f"{ROOT}/api/minimax/v2/query/video_generation/job").mock(side_effect=RequestCaptured())
        with pytest.raises(RequestCaptured):
            await backend.generate(VideoGenerationRequest(prompt="test", duration_seconds=5, output_path=output))

    assert [(req.method, str(req.url)) for (req,) in router.calls] == [
        ("POST", f"{ROOT}/api/minimax/v2/video_generation"),
        ("GET", f"{ROOT}/api/minimax/v2/query/video_generation/job"),
    ]
    for (request,) in router.calls:
        assert request.headers["authorization"] == "Bearer test-key"
