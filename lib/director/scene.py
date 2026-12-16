"""可编辑片场 v1。右手系，米为单位，Y 向上，相机朝局部 −Z。"""

import math
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from lib.director.environment import DirectorEnvironment
from lib.director.motion import DirectorMotion, validate_motion
from lib.director.pose import RigPose
from lib.infra.content_digest import canonical_json_digest
from lib.project.asset_types import ASSET_SPECS, validate_asset_name
from lib.references.reference_catalog import derivative_reference, split_derivative_reference

MAX_OBJECTS = 256
MAX_CAMERAS = 32


def _array(value: object) -> object:
    # FastAPI 已把 JSON 数组解码为 list；只放行这一种额外容器，不放宽分量类型。
    return tuple(value) if isinstance(value, list) else value


type Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
type DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
type ProxyColor = Annotated[str, StringConstraints(pattern=r"^(?:[a-zA-Z]{1,24}|#[a-fA-F0-9]{6})$")]
type Coordinate = Annotated[float, Field(ge=-1000, le=1000), AfterValidator(lambda n: n or 0.0)]
type Extent = Annotated[float, Field(gt=0, le=1000)]
type Vec3 = Annotated[tuple[Coordinate, Coordinate, Coordinate], BeforeValidator(_array)]
type Scale = Annotated[tuple[Extent, Extent, Extent], BeforeValidator(_array)]
type Quaternion = Annotated[tuple[float, float, float, float], BeforeValidator(_array)]


class _SceneModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class DirectorAsset(_SceneModel):
    type: Literal["character", "prop", "scene"]
    name: str

    @model_validator(mode="after")
    def normalize_reference(self) -> Self:
        base, derivative = split_derivative_reference(self.name)
        if derivative and ASSET_SPECS[self.type].supports_derivatives:
            self.name = derivative_reference(validate_asset_name(base), validate_asset_name(derivative))
        else:
            self.name = validate_asset_name(self.name)
        return self


class _Transform(_SceneModel):
    id: Identifier
    name: DisplayName | None = None
    hidden: bool = False
    group_id: Identifier | None = None
    asset: DirectorAsset | None = None
    position: Vec3
    rotation: Quaternion
    scale: Scale

    @field_validator("rotation")
    @classmethod
    def normalize_rotation(cls, value: Quaternion) -> Quaternion:
        length = math.hypot(*value)
        if not math.isfinite(length) or length < 1e-12:
            raise ValueError("rotation must be a non-zero quaternion")
        # 已归一的值反复除以接近 1 的模长会改变末位，导致读回快照后摘要漂移。
        if abs(length - 1) <= 1e-15:
            length = 1.0
        x, y, z, w = (n / length for n in value)
        # q 与 −q 表示同一旋转。优先令 w 为正，半转时按 xyz 定号，并去掉负零。
        if (w or x or y or z) < 0:
            x, y, z, w = -x, -y, -z, -w
        return x or 0.0, y or 0.0, z or 0.0, w or 0.0


class DirectorActor(_Transform):
    kind: Literal["actor"]
    proxy: ProxyColor
    pose: Literal["stand", "sit", "walk"]
    # 新增可选通道缺省时不进入 v1 已保存快照的内容地址。
    rig: RigPose | None = Field(default=None, exclude_if=lambda value: value is None)


class _Primitive(_Transform):
    proxy: ProxyColor | None = None


class DirectorBox(_Primitive):
    kind: Literal["box"]


class DirectorCylinder(_Primitive):
    kind: Literal["cylinder"]


class DirectorPlane(_Primitive):
    kind: Literal["plane"]


type DirectorObject = Annotated[
    DirectorActor | DirectorBox | DirectorCylinder | DirectorPlane, Field(discriminator="kind")
]


def _focus_point(obj: DirectorObject) -> Vec3:
    """与前端 scene-model.ts 的 focusPoint 一致：对象原点在底部，注视点随姿势、缩放变化。"""
    x, y, z = obj.position
    height = 0.5
    if obj.kind == "actor":
        height = 1.05 if obj.pose == "sit" else 1.4
    return x, y + height * obj.scale[1], z


class PointTarget(_SceneModel):
    point: Vec3


class ObjectTarget(_SceneModel):
    object_id: Identifier


class DirectorCamera(_SceneModel):
    id: Identifier
    name: DisplayName | None = None
    position: Vec3
    look_at: PointTarget | ObjectTarget
    vertical_fov: float = Field(gt=0, lt=180)


class DirectorScene(_SceneModel):
    """只允许固定深度：编组和注视使用 ID，不接受递归对象树或任意扩展字段。"""

    schema_version: Literal[1]
    aspect_ratio: str = Field(pattern=r"^[1-9][0-9]{0,3}:[1-9][0-9]{0,3}$")
    objects: list[DirectorObject] = Field(max_length=MAX_OBJECTS)
    cameras: list[DirectorCamera] = Field(min_length=1, max_length=MAX_CAMERAS)
    active_camera_id: Identifier
    motion: DirectorMotion | None = Field(default=None, exclude_if=lambda value: value is None)
    environment: DirectorEnvironment | None = Field(default=None, exclude_if=lambda value: value is None)

    @field_validator("schema_version", mode="before")
    @classmethod
    def require_integer_version(cls, value: object) -> object:
        # Literal[1] 即使在严格模式下也接受 True 和 1.0。
        if type(value) is not int:
            raise ValueError("schema_version must be an integer")
        return value

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        objects = {obj.id: obj for obj in self.objects}
        camera_ids = {camera.id for camera in self.cameras}
        if len(objects.keys() | camera_ids) != len(self.objects) + len(self.cameras):
            raise ValueError("object and camera IDs must be unique")
        if self.active_camera_id not in camera_ids:
            raise ValueError("active_camera_id must reference a camera")
        for obj in self.objects:
            if obj.asset and (obj.kind == "actor") != (obj.asset.type == "character"):
                raise ValueError("only actors can bind characters and only characters can bind actors")
        for camera in self.cameras:
            target = camera.look_at
            if isinstance(target, ObjectTarget):
                if target.object_id not in objects:
                    raise ValueError("look_at must reference an object")
                subject = objects[target.object_id]
                if subject.position == camera.position:
                    raise ValueError("camera cannot occupy the target object's origin")
                point = _focus_point(subject)
            else:
                point = target.point
            if point == camera.position:
                raise ValueError("camera position and target must differ")
        validate_motion(self)
        return self


def scene_digest(scene: DirectorScene) -> str:
    """完整草稿的内容地址，包含名称与备用机位。正式生成依据只消费实发构图与身份映射。"""
    return canonical_json_digest(scene.model_dump(mode="json"), allow_nan=False)
