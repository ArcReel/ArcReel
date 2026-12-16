import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from lib.director.motion import DirectorMotion
from lib.director.scene import DirectorScene, scene_digest

type Payload = dict[str, Any]
SAMPLE = Path(__file__).parents[3] / "fixtures" / "director" / "two-person.json"


def track(target: str, prop: str, value: object) -> Payload:
    return {
        "target_id": target,
        "property": prop,
        "interpolation": "linear",
        "keyframes": [{"time_ms": 0, "value": value}],
    }


def follow(target: str, subject: str) -> Payload:
    return {
        "target_id": target,
        "subject_id": subject,
        "start_ms": 100,
        "end_ms": 800,
        "distance": 3,
        "height": 2,
        "angle_deg": -45,
        "focus_height": 1.4,
    }


@pytest.fixture
def motion() -> Payload:
    move = track("a", "position", [-1, 0, 0])
    move["keyframes"].append({"time_ms": 1000, "value": [3, 0, 0]})
    return {
        "schema_version": 1,
        "duration_ms": 1000,
        "tracks": [
            move,
            track("a", "rotation", [0, 0, 0, 1]),
            track("wide", "vertical_fov", 55),
            track("wide", "look_at", [0, 1, 0]),
        ],
        "follows": [follow("wide", "b"), follow("b", "a")],
        "markers": [0, 500, 1000],
    }


def scene_with(motion: Payload) -> DirectorScene:
    return DirectorScene.model_validate({**json.loads(SAMPLE.read_bytes()), "motion": motion})


def test_motion_roundtrips_with_scene_and_affects_draft_digest(motion: Payload) -> None:
    scene = scene_with(motion)
    assert scene.motion == DirectorMotion.model_validate_json(json.dumps(motion))
    assert scene.model_dump(mode="json")["motion"] == motion
    assert DirectorScene.model_validate_json(scene.model_dump_json()) == scene
    motion["tracks"][0]["interpolation"] = "ease"
    assert scene_digest(scene_with(motion)) != scene_digest(scene)


@pytest.mark.parametrize(
    "invalid",
    [
        {"schema_version": True},
        {"schema_version": 2},
        {"duration_ms": 0},
        {"duration_ms": 1000.0},
        {"duration_ms": 600001},
        {"markers": [500, 500]},
        {"markers": [1001]},
        {"tracks": [track("a", "position", [0, 1])]},
        {"tracks": [track("a", "position", [0, 1, float("nan")])]},
        {"tracks": [track("a", "rotation", [0, 0, 0, 0])]},
        {"tracks": [track("wide", "vertical_fov", 180)]},
        {"tracks": [track("wide", "unknown", 1)]},
        {"tracks": [{**track("a", "position", [1, 2, 3]), "keyframes": []}]},
        {"follows": [{**follow("wide", "a"), "end_ms": 100}]},
        {"follows": [{**follow("wide", "a"), "end_ms": 1001}]},
        {"follows": [{**follow("wide", "a"), "distance": 0}]},
        {"unexpected": 1},
    ],
)
def test_motion_rejects_invalid_payload(motion: Payload, invalid: Payload) -> None:
    with pytest.raises(ValidationError):
        DirectorMotion.model_validate({**motion, **invalid})


@pytest.mark.parametrize("time_ms", [-1, 0.5, True, 0, 1001])
def test_keyframes_require_unique_ordered_integer_times(motion: Payload, time_ms: object) -> None:
    motion["tracks"][0]["keyframes"][1]["time_ms"] = time_ms
    with pytest.raises(ValidationError):
        DirectorMotion.model_validate(motion)


@pytest.mark.parametrize(
    "invalid",
    [
        {"tracks": [track("a", "position", [0, 0, 0])] * 2},
        {"tracks": [track("missing", "position", [0, 0, 0])]},
        {"tracks": [track("wide", "rotation", [0, 0, 0, 1])]},
        {"tracks": [track("a", "vertical_fov", 45)]},
        {"tracks": [track("a", "look_at", [0, 1, 0])]},
        {"follows": [follow("wide", "missing")]},
        {"follows": [follow("missing", "a")]},
        {"follows": [follow("a", "wide")]},
        {"follows": [follow("a", "a")]},
        {"follows": [follow("wide", "a"), follow("wide", "b")]},
        {"follows": [follow("a", "b"), follow("b", "a")]},
    ],
)
def test_scene_rejects_invalid_track_bindings(motion: Payload, invalid: Payload) -> None:
    with pytest.raises(ValidationError):
        scene_with({**motion, **invalid})
