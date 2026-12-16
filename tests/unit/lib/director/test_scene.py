import json
import math
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from lib.director.scene import DirectorScene, scene_digest

SAMPLE = Path(__file__).parents[3] / "fixtures" / "director" / "two-person.json"
type Payload = dict[str, Any]


@pytest.fixture
def payload() -> Payload:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


def test_shared_scene_round_trip(payload: Payload) -> None:
    scene = DirectorScene.model_validate_json(SAMPLE.read_bytes())
    assert scene == DirectorScene.model_validate(payload)
    saved = scene.model_dump(mode="json", exclude_defaults=True)
    for obj, original in zip(saved["objects"], payload["objects"], strict=True):
        assert obj["rotation"] == pytest.approx(original["rotation"])
        assert math.hypot(*obj["rotation"]) == pytest.approx(1.0, abs=1e-14)
        original["rotation"] = obj["rotation"]
    assert saved == payload
    assert DirectorScene.model_validate_json(scene.model_dump_json()) == scene
    # 同一份已应用快照跨版本读回时，内容地址不能改变。
    assert scene_digest(scene) == "e250777bd98126e7bcc3edbaa52a9e0473655fb6912ef9bb040798a22b3812c0"


def test_director_preserves_rig_and_timeline_and_rejects_orphaned_tracks(payload: Payload) -> None:
    payload["objects"][0]["rig"] = {"head": [0, -30, 0]}
    track = {
        "target_id": "a",
        "property": "position",
        "interpolation": "linear",
        "keyframes": [{"time_ms": 0, "value": [-1, 0, 0]}, {"time_ms": 5000, "value": [0, 0, 0]}],
    }
    payload["motion"] = {"schema_version": 1, "duration_ms": 5000, "tracks": [track], "markers": [], "follows": []}
    scene = DirectorScene.model_validate(payload)
    assert DirectorScene.model_validate_json(scene.model_dump_json()) == scene
    track["target_id"] = "deleted"
    with pytest.raises(ValidationError, match="motion target"):
        DirectorScene.model_validate(payload)


def test_empty_shot_and_unbound_objects(payload: Payload) -> None:
    assert not DirectorScene.model_validate({**payload, "objects": [], "aspect_ratio": "9:16"}).objects
    actor = payload["objects"][0]
    actor.update(asset=None, pose="walk", name="路人", hidden=True, group_id="extras")
    for kind in ("box", "cylinder", "plane"):
        obj = {key: actor[key] for key in ("position", "rotation", "scale")}
        payload["objects"].append({**obj, "kind": kind, "id": kind})
    payload["objects"][2]["asset"] = {"type": "prop", "name": "桌子"}
    payload["cameras"][0].update(name="全景", look_at={"object_id": "b"})
    scene = DirectorScene.model_validate(payload)
    assert scene.model_dump(mode="json", exclude_defaults=True)["cameras"] == payload["cameras"]
    assert [obj.kind for obj in scene.objects] == ["actor", "actor", "box", "cylinder", "plane"]
    assert scene.objects[0].asset is None
    assert DirectorScene.model_validate_json(scene.model_dump_json()) == scene


def test_derivative_uses_project_name_rules(payload: Payload) -> None:
    asset = payload["objects"][0]["asset"]
    asset["name"] = " A\u0301 / E\u0301 "
    scene = DirectorScene.model_validate(payload)
    binding = scene.objects[0].asset
    assert binding is not None
    assert binding.name == "Á/É"
    asset["name"] = "Á/É"
    assert scene_digest(scene) == scene_digest(DirectorScene.model_validate(payload))


@pytest.mark.parametrize("name", ["", " ", "/晨装", "林晚/", "林晚/晨装/发型", "林晚/.."])
def test_reject_invalid_binding(payload: Payload, name: str) -> None:
    payload["objects"][0]["asset"]["name"] = name
    with pytest.raises(ValidationError):
        DirectorScene.model_validate(payload)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("schema_version", 2),
        ("schema_version", True),
        ("schema_version", 1.0),
        ("schema_version", "1"),
        ("aspect_ratio", "0:9"),
        ("revision", 1),
        ("active_camera_id", "missing"),
        ("cameras", []),
        ("objects.0.id", "wide"),
        ("cameras.0.look_at", {"object_id": "lost"}),
        ("cameras.0.look_at", {"object_id": "wide"}),
        ("cameras.0.look_at", {"point": [0, 1.5, 4]}),
        ("cameras.0.look_at", {"object_id": "b", "point": [0, 0, 0]}),
        ("cameras.0.look_at", {"point": [0, 1e9, 0]}),
        ("cameras.0.vertical_fov", 0),
        ("cameras.0.vertical_fov", 180),
        ("cameras.0.vertical_fov", "40"),
        ("objects.0.id", "b"),
        ("objects.0.id", " "),
        ("objects.0.hidden", 1),
        ("objects.0.kind", "mesh"),
        ("objects.0.pose", "fly"),
        ("objects.0.proxy", "not a color"),
        ("objects.0.proxy", "#xy3456"),
        ("objects.0.children", [{"children": [{"children": []}]}]),
        ("objects.0.asset.type", "prop"),
        ("objects.0.asset.url", "file.png"),
        ("objects.0.position", [1, 2]),
        ("objects.0.position", [False, 0, 0]),
        ("objects.0.position", [0, 0, "1"]),
        ("objects.0.position", [0, 0, -1e9]),
        ("objects.0.position", [0, float("nan"), 0]),
        ("objects.0.scale", [1, 0, 1]),
        ("objects.0.scale", [-1, 1, 1]),
        ("objects.0.scale", [1, 1e9, 1]),
        ("objects.0.rotation", [0, 0, 0, 0]),
        ("objects.0.rotation", [0, float("inf"), 0, 1]),
        ("objects.0.rotation", [0, 0, 1]),
    ],
)
def test_strict_scene_validation(payload: Payload, path: str, value: object) -> None:
    *parents, key = path.split(".")
    target: Any = payload
    for part in parents:
        target = target[int(part) if part.isdigit() else part]
    target[key] = value
    with pytest.raises(ValidationError):
        DirectorScene.model_validate(payload)
    with pytest.raises(ValidationError):
        DirectorScene.model_validate_json(json.dumps(payload))


def test_camera_cannot_look_at_coincident_object(payload: Payload) -> None:
    payload["cameras"][0].update(position=payload["objects"][0]["position"], look_at={"object_id": "a"})
    with pytest.raises(ValidationError):
        DirectorScene.model_validate(payload)


@pytest.mark.parametrize(("pose", "height"), [("stand", 1.4), ("sit", 1.05), ("walk", 1.4)])
def test_camera_cannot_occupy_scaled_actor_focus(payload: Payload, pose: str, height: float) -> None:
    payload["objects"][0].update(pose=pose, scale=[1, 2, 1])
    payload["cameras"][0].update(position=[-1, height * 2, 0], look_at={"object_id": "a"})
    with pytest.raises(ValidationError):
        DirectorScene.model_validate(payload)


def test_duplicate_camera(payload: Payload) -> None:
    payload["cameras"].append(payload["cameras"][0])
    with pytest.raises(ValidationError):
        DirectorScene.model_validate(payload)


@pytest.mark.parametrize(("field", "count"), [("objects", 256), ("cameras", 32)])
def test_scene_budgets(payload: Payload, field: str, count: int) -> None:
    entries = payload[field]
    entries.extend({**entries[0], "id": f"item-{i}"} for i in range(count - len(entries)))
    assert len(getattr(DirectorScene.model_validate(payload), field)) == count
    entries.append({**entries[0], "id": "overflow"})
    with pytest.raises(ValidationError):
        DirectorScene.model_validate(payload)


@pytest.mark.parametrize("rotation", [[0, 0, -1, 0], [1, -2, 3, 4], [-0.2, 0.3, 0.7, -0.4]])
def test_digest_stable_across_rotations_and_serializations(payload: Payload, rotation: list[float]) -> None:
    actor = payload["objects"][0]
    actor["rotation"] = rotation
    scene = DirectorScene.model_validate(payload)
    digest = scene_digest(scene)
    actor.update(rotation=[-2 * n for n in rotation], position=[-1.0, -0.0, 0.0], hidden=False)
    assert scene_digest(DirectorScene.model_validate(payload)) == digest
    for _ in range(10):
        scene = DirectorScene.model_validate_json(scene.model_dump_json())
        assert scene_digest(scene) == digest


def test_digest_tracks_whole_draft_not_generation_currency(payload: Payload) -> None:
    payload["cameras"].append({**payload["cameras"][0], "id": "other"})
    original = scene_digest(DirectorScene.model_validate(payload))
    payload["cameras"][1]["vertical_fov"] = 50
    changed = scene_digest(DirectorScene.model_validate(payload))
    assert changed != original
    payload["objects"][0]["name"] = "前景"
    assert scene_digest(DirectorScene.model_validate(payload)) != changed
