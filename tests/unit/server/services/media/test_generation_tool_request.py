"""审批卡用付费工具自己的参数报价：范围不能比工具实际执行的更宽或更窄。"""

import pytest

from server.services.media.generation import generation_request_for_tool


@pytest.mark.parametrize(
    ("name", "arguments", "expected"),
    [
        ("generate_assets", {}, {"scope": "batch", "action": "asset"}),
        ("generate_assets", {"all": True}, {"scope": "batch", "action": "asset"}),
        (
            "generate_assets",
            {"type": "character", "all": True},
            {"scope": "batch", "action": "asset", "asset_type": "character"},
        ),
    ],
)
def test_asset_estimate_request_keeps_the_tool_scope(name, arguments, expected):
    request = generation_request_for_tool(name, arguments)
    assert request is not None
    assert request.model_dump(exclude_defaults=True) == expected
