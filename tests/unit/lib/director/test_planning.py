import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from lib.director.continuity import check_continuity, project_point
from lib.director.planning import blocking_prompt, parse_proposal, template_scene
from lib.director.scene import DirectorScene

PAIR = (Path(__file__).parents[3] / "fixtures/director/two-person.json").read_text()
NAMES = ["林晚", "顾辰", "顾辰/É"]


@pytest.mark.parametrize(("template", "size"), [("single", 1), ("dialogue", 2), ("reverse", 2), ("trio", 3)])
@pytest.mark.parametrize("aspect", ["16:9", "9:16"])
def test_free_templates(template, size, aspect):
    scene = template_scene(template, NAMES, aspect)
    assert scene == template_scene(template, NAMES, aspect)
    assert [obj.asset.name for obj in scene.objects if obj.asset] == NAMES[:size]
    assert scene.aspect_ratio == aspect
    assert scene.active_camera_id == ("shoulder-b" if template == "reverse" else "wide")
    assert not check_continuity(scene)


def test_templates_never_invent_or_call_a_model():
    for template in ("model", "reverse", "trio"):
        with pytest.raises(ValueError, match=r"unknown template|not enough"):
            template_scene(template, ["林晚"], "16:9")


def test_reverse_shot_keeps_identities_on_the_same_side_of_the_axis():
    previous = template_scene("reverse", NAMES, "16:9")
    reverse = template_scene("reverse", NAMES[1::-1], "16:9", previous)
    assert reverse.objects == previous.objects
    assert reverse.active_camera_id == "shoulder-a"
    assert not check_continuity(reverse, previous)


def test_prompt_includes_only_requested_shot_facts():
    item = {
        "image_prompt": {"scene": "庭院", "composition": {"shot_type": "中景"}},
        "video_prompt": {"action": "走近", "camera_motion": "推镜", "dialogue": "无关台词"},
        "novel_text": "无关原文",
    }
    prior = DirectorScene.model_validate_json(PAIR)
    for previous in (prior, None):
        prompt = blocking_prompt(item, ["甲"], "9:16", 5000, previous)
        assert all(s in prompt for s in ("庭院", "中景", "走近", "推镜", "甲", "5000", "9:16"))
        assert "无关" not in prompt
        assert ("林晚" in prompt) == (previous is not None)


def test_projection_matches_three_js_on_shared_pair():
    scene = DirectorScene.model_validate_json(PAIR)
    point = project_point(scene, (-1, 1, 0))
    assert point.x == pytest.approx(-0.38338046)
    assert point.y == pytest.approx(0)
    assert point.depth == pytest.approx(4.03112887)
    scene.cameras[0].position = (0, 1.5, -4)
    assert project_point(scene, (-1, 1, 0)).x == pytest.approx(-point.x)


def test_cross_axis_is_advisory_and_direction_uses_camera_space():
    previous = DirectorScene.model_validate_json(PAIR)
    scene = previous.model_copy(deep=True)
    scene.cameras[0].position = (0, 1.5, -4)
    before = scene.model_dump()
    warnings = check_continuity(scene, previous)
    assert {w.code for w in warnings} == {"axis_crossed", "direction_changed"}
    assert scene.model_dump() == before


def test_identity_and_occlusion_use_visible_proxies():
    previous = DirectorScene.model_validate_json(PAIR)
    scene = previous.model_copy(deep=True)
    a, b = scene.objects
    a.asset, b.asset = b.asset, a.asset
    a.position = (0, 0, 0)
    b.position = (0, 0, -2)
    warnings = check_continuity(scene, previous)
    assert {"identity_changed", "occluded"} <= {w.code for w in warnings}
    b.hidden = True
    assert "occluded" not in {w.code for w in check_continuity(scene)}
    a.position = (0, 0, 10)
    assert [w.code for w in check_continuity(scene)] == ["out_of_frame"]


def test_valid_text_draft_accepts_only_scene_data():
    assert parse_proposal(PAIR, NAMES, "16:9", 6000) == DirectorScene.model_validate_json(PAIR)
    with pytest.raises(ValidationError, match="Invalid JSON"):
        parse_proposal("bad JSON", NAMES, "16:9", 6000)
    with pytest.raises(ValueError, match="shot format"):
        parse_proposal(PAIR, NAMES, "9:16", 6000)


def test_model_cannot_reference_imports_or_receive_their_content_addresses():
    data = json.loads(PAIR)
    model = "a" * 64 + ".glb"
    data["environment"] = {"model": model}
    prior = DirectorScene.model_validate(data)
    with pytest.raises(ValueError, match="environment"):
        parse_proposal(json.dumps(data), NAMES, "16:9", 6000)
    assert model not in blocking_prompt({}, NAMES, "16:9", 6000, prior)


@pytest.mark.parametrize(
    "patch",
    [
        {"asset": {"type": "character", "name": "陌生人"}},
        {"asset": None},
        {"asset": {"type": "character", "name": "顾辰"}},
        {"pose": "flying"},
        {"url": "https://example.org/file.glb"},
        {"position": [1001, 0, 0]},
        {"proxy": "orange"},
    ],
)
def test_reject_bad_model_actor(patch):
    value = json.loads(PAIR)
    value["objects"][0].update(patch)
    with pytest.raises(ValueError, match=r"objects\.0\.actor|unknown actor"):
        parse_proposal(json.dumps(value), NAMES, "16:9", 6000)


def test_reject_missing_target_and_out_of_range_motion():
    value = json.loads(PAIR)
    value["cameras"][0]["look_at"] = {"object_id": "missing"}
    with pytest.raises(ValidationError, match="look_at"):
        parse_proposal(json.dumps(value), NAMES, "16:9", 6000)
    value["cameras"][0]["look_at"] = {"object_id": "a"}
    value["motion"] = {"schema_version": 1, "duration_ms": 6500, "tracks": [], "follows": [], "markers": []}
    with pytest.raises(ValueError, match="shot format"):
        parse_proposal(json.dumps(value), NAMES, "16:9", 6000)
    value["motion"]["duration_ms"] = 6000
    assert parse_proposal(json.dumps(value), NAMES, "16:9", 6000).motion is not None
