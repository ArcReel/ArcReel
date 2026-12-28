import pytest
from pydantic import ValidationError

from server.agent_toolset.declaration import ToolRisk
from server.agent_toolset.script_editing import PATCH_EPISODE_SCRIPT
from server.agent_toolset.toolset import tool_risk
from server.services.episodes.script_editing import PatchEpisodeScriptRequest

SHOT = {
    "characters_in_scene": [],
    "image_prompt": "走廊",
    "video_prompt": '推门 <say who="甲">喂？</say>',
}


def test_script_schema_explains_character_speech_and_asset_mentions():
    models = PATCH_EPISODE_SCRIPT.input_schema["$defs"]
    assert "Utterance" not in models
    scene = models["DramaSceneInput"]["properties"]
    assert "utterances" not in scene
    assert "@[" in scene["image_prompt"]["description"]
    assert "@[" not in scene["video_prompt"]["description"]
    assert "<say who=" in scene["video_prompt"]["description"]
    assert "voiceover" in scene
    ref_unit = models["ReferenceVideoUnitInput"]["properties"]
    assert "@[" in ref_unit["text"]["description"]
    assert "<say who=" in ref_unit["text"]["description"]
    assert "voiceover" in ref_unit


@pytest.mark.parametrize("revision", ["abcd" * 16, "1", True, 1.0, None, 0])
def test_revision_error_identifies_integer_source(revision):
    with pytest.raises(ValidationError, match=r"get_episode_script.*整数 revision"):
        PatchEpisodeScriptRequest.model_validate(
            {
                "script": "episode_1.json",
                "operations": [{"op": "remove", "id": "E1S01"}],
                **({"base_revision": revision} if revision is not None else {}),
            }
        )


@pytest.mark.parametrize(
    "bad",
    [
        {"characters_in_scene": "甲"},
        {"novel_text": "甲", "characters_in_segment": [], "generated_assets": {}},
        {"text": "场景", "duration_seconds": "5"},
        {**SHOT, "utterances": [{"kind": "dialogue", "speaker": "甲", "text": "喂？"}]},
    ],
)
def test_invalid_shot_is_located_in_the_batch(bad):
    with pytest.raises(ValidationError) as error:
        PatchEpisodeScriptRequest.model_validate(
            {"script": "episode_1.json", "operations": [{"op": "append", "items": [SHOT, bad]}]}
        )
    assert error.value.errors()[0]["loc"][:5] == ("operations", 0, "append", "items", 1)


def test_risk_tracks_whole_episode_replacement():
    def risk(op, **kwargs):
        return tool_risk(
            "patch_episode_script",
            {"script": "episode_1.json", "base_revision": 1, "operations": [{"op": op, **kwargs}]},
        )

    assert risk("append", items=[SHOT]) is ToolRisk.EDIT
    assert risk("insert", item=SHOT) is ToolRisk.EDIT
    assert risk("replace", items=[SHOT]) is ToolRisk.DESTRUCTIVE
    assert risk("replace", items=[]) is ToolRisk.DESTRUCTIVE
    assert tool_risk("upload_source") is ToolRisk.EDIT


@pytest.mark.parametrize(
    "bad_update",
    [
        {"op": "update", "id": "E1S01"},
        {"op": "update", "id": "E1S01", "fields": {}},
        {
            "op": "update",
            "id": "E1S01",
            "fields": {"video_prompt": "推镜"},
            "replacements": {"video_prompt": [{"old_text": "旧", "new_text": "新"}]},
        },
    ],
)
def test_update_rejects_empty_or_overlapping_fields_and_replacements(bad_update):
    with pytest.raises(ValidationError):
        PatchEpisodeScriptRequest.model_validate(
            {"script": "episode_1.json", "base_revision": 1, "operations": [bad_update]}
        )
