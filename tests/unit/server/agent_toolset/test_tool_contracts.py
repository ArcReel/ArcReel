import pytest
from pydantic import ValidationError

from server.agent_toolset.declaration import ToolRisk
from server.agent_toolset.toolset import AGENT_TOOLSET, tool_risk


def test_discovery_risk_matches_each_domain():
    for name in ("get_project_context", "get_asset_sheet_status", "get_generation_status", "estimate_generation"):
        assert tool_risk(name) is ToolRisk.READ_ONLY, name
    for name in (
        "rename_asset",
        "cancel_generation",
        "update_provider_asset_link",
        "create_timeline",
        "export_timeline",
        "patch_project",
        "upsert_project_assets",
        "manage_episode",
    ):
        assert tool_risk(name) is ToolRisk.EDIT, name
    assert tool_risk("delete_episode") is ToolRisk.DESTRUCTIVE
    assert tool_risk("submit_generation") is ToolRisk.GENERATE


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("delete_asset", {"asset_type": "character", "name": "小林"}),
        ("merge_asset", {"table": "characters", "source": "林", "target": "小林"}),
    ],
)
def test_only_asset_previews_are_read_only(name, arguments):
    assert tool_risk(name, arguments) is ToolRisk.DESTRUCTIVE
    assert tool_risk(name, {**arguments, "dry_run": True}) is ToolRisk.READ_ONLY


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("manage_episode", {"action": "delete", "episode_id": 1}),
        ("patch_project", {"table": "characters", "entries": {"林": {"description": "人"}}}),
        ("upsert_project_assets", {"table": "props", "entries": {"灯": {"voice_style": "低沉"}}}),
        ("upsert_project_assets", {"table": "characters", "entries": {"林": {"reference_image": "x.png"}}}),
        ("rename_asset", {"table": "characters", "character_name": "林", "old_name": "甲", "new_name": "乙"}),
        ("cancel_generation", {}),
        ("cancel_generation", {"task_id": "x", "batch_id": "y"}),
        ("create_timeline", {"name": "副本", "episode": 1, "timeline": "tl-1"}),
        ("create_timeline", {"name": "副本", "episode": 1, "revision": 2}),
        ("export_timeline", {"timeline": "tl-1", "format": "jianying_draft", "burn_subtitles": True}),
        ("update_provider_asset_link", {"link_id": 1}),
    ],
)
def test_request_rejects_ambiguous_or_cross_domain_writes(name, arguments):
    tool = next(tool for tool in AGENT_TOOLSET if tool.name == name)
    with pytest.raises(ValidationError):
        tool.request_model.model_validate(arguments)


@pytest.mark.parametrize(
    ("name", "arguments", "expected_hint"),
    [
        (
            "upsert_project_assets",
            {"table": "props", "entries": {"灯": {"voice_style": "低沉"}}},
            "该表仅支持",
        ),
        (
            "get_model_capabilities",
            {"media_type": "image", "episode": 1, "script": "episode_1.json"},
            "省略 episode 与 script",
        ),
        (
            "estimate_generation",
            {"target": "storyboards", "action": "asset"},
            "请省略 action",
        ),
        (
            "estimate_generation",
            {},
            "缺少 target",
        ),
    ],
)
def test_top_failing_tool_validation_messages_guide_recovery(name, arguments, expected_hint):
    tool = next(tool for tool in AGENT_TOOLSET if tool.name == name)
    with pytest.raises(ValidationError) as exc_info:
        tool.request_model.model_validate(arguments)
    assert expected_hint in str(exc_info.value)
