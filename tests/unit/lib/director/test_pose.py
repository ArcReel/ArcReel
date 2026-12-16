import json
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from lib.director.pose import RIG_VERSION, RigPose

adapter = TypeAdapter(RigPose)


def test_sparse_pose_accepts_json_arrays_in_strict_scene_and_round_trips():
    raw = {"leftShoulder": [-125, 42.25, 15], "rightKnee": [135, 0, 0], "head": [5, -0.0, 0]}
    pose = adapter.validate_python(raw, strict=True)
    assert adapter.dump_python(pose, mode="json") == raw
    assert adapter.validate_json(adapter.dump_json(pose), strict=True) == pose
    assert b"-0.0" not in adapter.dump_json(pose)


@pytest.mark.parametrize(
    "raw",
    [
        {"unknown": [0, 0, 0]},
        {"leftHand": [1, 2, 3]},
        {"head": [True, 0, 0]},
        {"head": [0, "1", 0]},
        {"head": [0, float("nan"), 0]},
        {"torso": [0, 0, float("inf")]},
        {"leftElbow": [1, 0, 0]},
        {"rightKnee": [5, 0, 1]},
        {"rightHip": [0, 0]},
        {"leftHip": [0, 0, 0, 0]},
    ],
)
def test_invalid_pose_is_rejected(raw):
    with pytest.raises(ValidationError):
        adapter.validate_python(raw)


def test_browser_joint_limits_match_server_in_both_directions():
    rig = Path(__file__).resolve().parents[4] / "frontend/src/components/canvas/director/rig"
    contract = json.loads((rig / "limits.json").read_text(encoding="utf-8"))
    assert contract["version"] == RIG_VERSION
    for joint, bounds in contract["joints"].items():
        for axis, (low, high) in enumerate(bounds):
            for angle in (low, high):
                value = [0, 0, 0]
                value[axis] = angle
                assert adapter.dump_python(adapter.validate_python({joint: value}), mode="json") == {joint: value}
            for angle in (low - 0.01, high + 0.01):
                value = [0, 0, 0]
                value[axis] = angle
                with pytest.raises(ValidationError):
                    adapter.validate_python({joint: value})
