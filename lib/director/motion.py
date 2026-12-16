"""运动草稿 v1。时间以整数毫秒存储，播放游标不属于草稿。"""

import math
from graphlib import CycleError, TopologicalSorter
from itertools import pairwise
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

if TYPE_CHECKING:
    from lib.director.scene import DirectorScene

MAX_DURATION_MS = 600_000
type TimeMs = Annotated[int, Field(ge=0, le=MAX_DURATION_MS)]
type Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
type Coordinate = Annotated[float, Field(ge=-1000, le=1000)]
type Point = Annotated[list[Coordinate], Field(min_length=3, max_length=3)]
type Rotation = Annotated[list[float], Field(min_length=4, max_length=4)]
type Fov = Annotated[float, Field(gt=0, lt=180)]


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class _Keyframe[T](_Model):
    time_ms: TimeMs
    value: T


class _Track[T](_Model):
    target_id: Identifier
    interpolation: Literal["linear", "ease", "step"]
    keyframes: list[_Keyframe[T]] = Field(min_length=1, max_length=1024)


class _PointTrack(_Track[Point]):
    property: Literal["position", "look_at"]


class _RotationTrack(_Track[Rotation]):
    property: Literal["rotation"]

    @model_validator(mode="after")
    def check_rotations(self) -> Self:
        if any(abs(math.hypot(*frame.value) - 1) > 1e-6 for frame in self.keyframes):
            raise ValueError("rotation keyframes must contain unit quaternions")
        return self


class _FovTrack(_Track[Fov]):
    property: Literal["vertical_fov"]


type Track = Annotated[_PointTrack | _RotationTrack | _FovTrack, Field(discriminator="property")]


class _Follow(_Model):
    target_id: Identifier
    subject_id: Identifier
    start_ms: TimeMs
    end_ms: TimeMs
    distance: float = Field(gt=0, le=1000)
    height: Coordinate
    angle_deg: float = Field(ge=-360, le=360)
    focus_height: Coordinate


class DirectorMotion(_Model):
    schema_version: Literal[1]
    duration_ms: int = Field(gt=0, le=MAX_DURATION_MS)
    tracks: list[Track] = Field(max_length=608)  # 256 objects × 2 + 32 cameras × 3
    follows: list[_Follow] = Field(max_length=288)
    markers: list[TimeMs] = Field(max_length=256)

    @field_validator("schema_version", mode="before")
    @classmethod
    def check_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("motion schema_version must be an integer")
        return value

    @model_validator(mode="after")
    def check_timeline(self) -> Self:
        def check_times(times: list[int]) -> None:
            if times and (times[-1] > self.duration_ms or any(a >= b for a, b in pairwise(times))):
                raise ValueError("timeline entries must be strictly increasing and within duration")

        check_times(self.markers)
        if len({(t.target_id, t.property) for t in self.tracks}) != len(self.tracks):
            raise ValueError("duplicate motion track")
        for track in self.tracks:
            check_times([frame.time_ms for frame in track.keyframes])

        dependencies = {f.target_id: [f.subject_id] for f in self.follows}
        if len(dependencies) != len(self.follows):
            raise ValueError("duplicate follow target")
        if any(not f.start_ms < f.end_ms <= self.duration_ms for f in self.follows):
            raise ValueError("invalid follow interval")
        try:
            TopologicalSorter(dependencies).prepare()
        except CycleError as exc:
            raise ValueError("cyclic follow") from exc
        return self


def validate_motion(scene: DirectorScene) -> None:
    """IDs are unique across objects and cameras; only objects have a followable heading."""
    motion = scene.motion
    if motion is None:
        return
    objects = {obj.id for obj in scene.objects}
    cameras = {camera.id for camera in scene.cameras}
    targets = objects | cameras
    for track in motion.tracks:
        if track.target_id not in targets:
            raise ValueError("unknown motion target")
        if track.property == "rotation" and track.target_id not in objects:
            raise ValueError("rotation requires an object")
        if track.property in ("vertical_fov", "look_at") and track.target_id not in cameras:
            raise ValueError("camera track requires a camera")
    for follow in motion.follows:
        if follow.target_id not in targets or follow.subject_id not in objects:
            raise ValueError("unknown follower or invalid follow subject")
