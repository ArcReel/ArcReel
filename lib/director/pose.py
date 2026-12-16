"""片场 v1 人偶：只保存覆盖预设的局部欧拉角（度），不保存 IK 目标或渲染坐标。"""

from typing import Annotated

from pydantic import AfterValidator, BeforeValidator, Field

RIG_VERSION = 1

# 与浏览器 rig/limits.json 的双向边界契约由 test_pose.py 校验。服务端部署不依赖前端源码。
_LIMITS = {
    "torso": ((-40, 75), (-85, 85), (-45, 45)),
    "head": ((-60, 60), (-85, 85), (-45, 45)),
}
for _side in ("left", "right"):
    _LIMITS.update(
        {
            f"{_side}Shoulder": ((-180, 180), (-100, 100), (-90, 90)),
            f"{_side}Elbow": ((-150, 0), (0, 0), (0, 0)),
            f"{_side}Hip": ((-135, 60), (-80, 80), (-75, 75)),
            f"{_side}Knee": ((0, 150), (0, 0), (0, 0)),
        }
    )


def _angles(value: object) -> object:
    return tuple(value) if isinstance(value, list) else value


type _Degree = Annotated[float, Field(strict=True, allow_inf_nan=False), AfterValidator(lambda n: n or 0.0)]
type _Angles = Annotated[tuple[_Degree, _Degree, _Degree], BeforeValidator(_angles)]


def _check_joints(pose: dict[str, _Angles]) -> dict[str, _Angles]:
    for joint, angles in pose.items():
        limits = _LIMITS.get(joint)
        if limits is None:
            raise ValueError("unknown rig joint")
        if any(not low <= angle <= high for angle, (low, high) in zip(angles, limits, strict=True)):
            raise ValueError(f"{joint} rotation outside joint limits")
    return pose


type RigPose = Annotated[dict[str, _Angles], Field(max_length=len(_LIMITS)), AfterValidator(_check_joints)]
