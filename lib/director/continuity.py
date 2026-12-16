"""拍摄机位的静态构图提示。只读，越轴、遮挡等均允许创作者有意保留。"""

import math
from dataclasses import dataclass
from itertools import combinations
from typing import Literal, NamedTuple

from pydantic import BaseModel

from lib.director.scene import DirectorActor, DirectorScene, ObjectTarget, Vec3, _focus_point

type WarningCode = Literal["out_of_frame", "occluded", "identity_changed", "axis_crossed", "direction_changed"]


class ContinuityWarning(BaseModel):
    code: WarningCode
    subjects: list[str]


class Projection(NamedTuple):
    x: float
    y: float
    depth: float

    @property
    def visible(self) -> bool:
        return 0.02 <= self.depth <= 4000 and abs(self.x) <= 1 and abs(self.y) <= 1


@dataclass(frozen=True)
class _View:
    eye: Vec3
    forward: Vec3
    right: Vec3
    up: Vec3
    tangent: float
    aspect: float

    @classmethod
    def for_scene(cls, scene: DirectorScene) -> _View:
        camera = next(c for c in scene.cameras if c.id == scene.active_camera_id)
        target = camera.look_at
        point = (
            _focus_point(next(o for o in scene.objects if o.id == target.object_id))
            if isinstance(target, ObjectTarget)
            else target.point
        )
        distance = math.dist(point, camera.position)
        x, y, z = ((p - e) / distance for p, e in zip(point, camera.position, strict=True))
        # 同 Three.js Matrix4.lookAt：正俯视/仰视时略微偏移，避免与 Y 轴平行。
        if x == z == 0:
            length = math.hypot(y, 0.0001)
            y, z = y / length, -0.0001 / length
        horizontal = math.hypot(x, z)
        right = (-z / horizontal, 0.0, x / horizontal)
        up = (-right[2] * y, horizontal, right[0] * y)
        w, h = map(int, scene.aspect_ratio.split(":"))
        return cls(camera.position, (x, y, z), right, up, math.tan(math.radians(camera.vertical_fov / 2)), w / h)

    def project(self, point: Vec3) -> Projection:
        offset = tuple(p - e for p, e in zip(point, self.eye, strict=True))
        depth = math.sumprod(offset, self.forward)
        scale = max(1e-12, depth * self.tangent)
        return Projection(
            math.sumprod(offset, self.right) / (scale * self.aspect), math.sumprod(offset, self.up) / scale, depth
        )

    def direction(self, actor: DirectorActor) -> float:
        # 人偶朝局部 +Z。四元数旋转后的前向量在屏幕右轴上的分量。
        x, y, z, w = actor.rotation
        return self.right[0] * 2 * (x * z + w * y) + self.right[2] * (1 - 2 * (x * x + y * y))

    def axis_side(self, a: DirectorActor, b: DirectorActor) -> float:
        ax, _, az = a.position
        bx, _, bz = b.position
        return (bx - ax) * (self.eye[2] - az) - (bz - az) * (self.eye[0] - ax)


def project_point(scene: DirectorScene, point: Vec3) -> Projection:
    """与前端 shootingCamera 一致的 NDC 横纵坐标和相机空间正向深度（米）。"""
    return _View.for_scene(scene).project(point)


def _actors(scene: DirectorScene) -> list[DirectorActor]:
    return [o for o in scene.objects if o.kind == "actor" and not o.hidden]


def _name(actor: DirectorActor) -> str:
    return actor.asset.name if actor.asset else actor.name or actor.id


def check_continuity(scene: DirectorScene, previous: DirectorScene | None = None) -> list[ContinuityWarning]:
    view = _View.for_scene(scene)
    actors = _actors(scene)
    old = _actors(previous) if previous else []
    old_ids = {o.id: _name(o) for o in old}
    old_cast = {o.asset.name: o for o in old if o.asset}
    old_view = _View.for_scene(previous) if previous else None
    points = {o.id: view.project(_focus_point(o)) for o in scene.objects if not o.hidden}
    warnings: list[ContinuityWarning] = []

    def warn(code: WarningCode, *names: str) -> None:
        warnings.append(ContinuityWarning(code=code, subjects=list(names)))

    seen: set[str] = set()
    for actor in actors:
        name = _name(actor)
        if not actor.asset or name in seen or old_ids.get(actor.id, name) != name:
            warn("identity_changed", name)
        seen.add(name)
        p = points[actor.id]
        if not p.visible:
            warn("out_of_frame", name)
            continue
        # 近似判断主体注视点是否落在较近对象的投影内，不当作逐像素遮挡证明。
        for obj in scene.objects:
            if obj.hidden:
                continue
            q = points[obj.id]
            if not 0.02 <= q.depth < p.depth:
                continue
            sx, sy, _ = obj.scale
            half_width = (0.22 if obj.kind == "actor" else 0.5) * sx
            scale = q.depth * view.tangent
            if abs(p.x - q.x) * scale * view.aspect < half_width and abs(p.y - q.y) * scale < 0.5 * sy:
                warn("occluded", name, _name(obj) if obj.kind == "actor" else obj.name or obj.id)
                break
        if old_view and name in old_cast:
            before, after = old_view.direction(old_cast[name]), view.direction(actor)
            if min(abs(before), abs(after)) > 0.15 and before * after < 0:
                warn("direction_changed", name)

    if old_view:
        shared = [a for a in actors if a.asset and a.asset.name in old_cast]
        for a, b in combinations(shared, 2):
            left, right = _name(a), _name(b)
            before = old_view.axis_side(old_cast[left], old_cast[right])
            after = view.axis_side(a, b)
            if min(abs(before), abs(after)) > 1e-6 and before * after < 0:
                warn("axis_crossed", left, right)
                break  # 多人镜仅指出第一条跨越的对话轴，避免二次方数量的提示。
    return warnings
