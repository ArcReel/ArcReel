import pytest
from pydantic import ValidationError

from lib.project.asset_merge import DerivativeMergePlan, merge_payload_references
from lib.project.asset_rename import rewrite_payload_references
from lib.script.script_models import AdShot, DramaScene, NarrationSegment, ReferenceVideoUnit
from lib.script.script_references import payload_reference_names


@pytest.mark.parametrize(
    ("model", "data"),
    [
        (AdShot, {"shot_id": "S", "section": "hook", "voiceover_text": "", "image_prompt": "x", "video_prompt": "y"}),
        (NarrationSegment, {"segment_id": "S", "novel_text": "x", "characters_in_segment": []}),
        (DramaScene, {"scene_id": "S", "characters_in_scene": []}),
        (ReferenceVideoUnit, {"unit_id": "U", "text": "@[林夏]"}),
    ],
)
def test_shot_views_are_optional_ordered_and_strict(model, data):
    for empty in (None, {}):
        assert model(**data, reference_views=empty).model_dump() == model(**data).model_dump()
        assert "reference_views" not in model(**data, reference_views=empty).model_dump()
    shot = model(**data, reference_views={" Cafe\u0301/礼服 ": ["back", "front"]})
    assert shot.model_dump()["reference_views"] == {"Café/礼服": ["back", "front"]}
    for invalid in ([], ["side", "side"], ["unknown"], ["front", "back", "side"], "front"):
        with pytest.raises(ValidationError, match="reference_views"):
            model(**data, reference_views={"林夏": invalid})


def test_view_keys_follow_character_and_look_renames_and_merge():
    views = {"林夏": ["back"], "林夏/礼服": ["side"], "小夏": ["closeup"]}
    script = {"video_units": [{"reference_views": views}]}
    assert "林夏/礼服" in payload_reference_names(script)
    rewrite_payload_references(script, "character", "林夏", "阿夏")
    rewrite_payload_references(script, "character", "阿夏/礼服", "阿夏/晚装")
    assert views["阿夏/晚装"] == ["side"]
    merge_payload_references(script, "character", "阿夏", "小夏", derivatives=DerivativeMergePlan())
    assert views == {"小夏": ["closeup"], "小夏/晚装": ["side"]}
