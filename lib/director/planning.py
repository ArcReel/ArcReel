"""无供应商依赖的确定性摆位，以及不可信文本输出到片场模型的校验边界。"""

import json
import math
from typing import Any, Literal, get_args

from lib.director.scene import DirectorActor, DirectorAsset, DirectorCamera, DirectorScene, PointTarget
from lib.prompts.prompt_templates.builtin import builtin_templates

TemplateName = Literal["single", "dialogue", "reverse", "trio"]
TEMPLATES: tuple[str, ...] = get_args(TemplateName)

# (x, z, yaw°) 与前端 layout-presets.ts 的基础布局一致。
_PAIR = [(-0.86, 0, 70), (0.86, 0, -70)]
_SLOTS = {
    "single": [(0, 0, 0)],
    "dialogue": _PAIR,
    "reverse": _PAIR,
    "trio": [(-1.05, 0.6, 35), (0, -1.1, 0), (1.05, 0, -35)],
}


def template_scene(
    template: str, assets: list[str], aspect: str, previous: DirectorScene | None = None
) -> DirectorScene:
    slots = _SLOTS.get(template)
    if slots is None or len(assets) < len(slots):
        raise ValueError("unknown template or not enough characters")
    cast = assets[: len(slots)]
    if previous and template == "reverse":
        # 剧本中提及顺序可能改变；匹配上一镜的左右角色，不按数组下标交换身份。
        prior = [o.asset.name for o in previous.objects if o.kind == "actor" and o.asset and o.asset.name in cast]
        if sorted(prior) == sorted(cast):
            cast = prior
    actors = []
    for i, (x, z, yaw) in enumerate(slots):
        angle = math.radians(yaw / 2)
        actors.append(
            DirectorActor(
                id=f"actor-{i + 1}",
                kind="actor",
                asset=DirectorAsset(type="character", name=cast[i]),
                position=(x, 0, z),
                rotation=(0, math.sin(angle), 0, math.cos(angle)),
                scale=(1, 1, 1),
                pose="stand",
                proxy=("blue", "orange", "green")[i],
            )
        )
    width, height = map(int, aspect.split(":"))
    cameras = [
        DirectorCamera(
            id="wide",
            position=(0, 1.5, max(3.6, (len(actors) * 0.7 + 0.5) * height / width * 1.65)),
            look_at=PointTarget(point=(0, 0.95, 0)),
            vertical_fov=40,
        )
    ]
    if len(actors) == 2:
        for side, camera_id in ((-1, "shoulder-a"), (1, "shoulder-b")):
            cameras.append(
                DirectorCamera(
                    id=camera_id,
                    position=(side * 2.7, 1.54, 0.7),
                    look_at=PointTarget(point=(0, 1.4, 0)),
                    vertical_fov=35,
                )
            )
    active = "wide"
    if template == "reverse":
        active = "shoulder-a" if previous and previous.active_camera_id == "shoulder-b" else "shoulder-b"
    return DirectorScene(
        schema_version=1, aspect_ratio=aspect, objects=actors, cameras=cameras, active_camera_id=active
    )


def blocking_prompt(
    item: dict[str, Any], assets: list[str], aspect: str, duration_ms: int, previous: DirectorScene | None
) -> str:
    video = item.get("video_prompt")
    context = {
        "image": item.get("image_prompt"),
        "characters": assets,
        "action": video.get("action") if isinstance(video, dict) else video,
        "camera_motion": video.get("camera_motion") if isinstance(video, dict) else None,
        "duration_ms": duration_ms,
        "aspect_ratio": aspect,
    }
    return builtin_templates.render(
        "text/director_blocking",
        shot=json.dumps(context, ensure_ascii=False),
        previous=previous.model_dump_json(exclude_none=True, exclude={"motion", "environment"}) if previous else "null",
    )


def parse_proposal(text: str, assets: list[str], aspect: str, duration_ms: int) -> DirectorScene:
    scene = DirectorScene.model_validate_json(text)
    # 片场可保存受管导入资源，但文本模型不能自行选取已有模型、全景图等资源。
    if "environment" in scene.model_fields_set:
        raise ValueError("environment not allowed in model proposals")
    if scene.aspect_ratio != aspect or (scene.motion and scene.motion.duration_ms != duration_ms):
        raise ValueError("shot format mismatch")
    available = set(assets)
    colors: set[str] = set()
    for obj in scene.objects:
        if obj.kind != "actor":
            if obj.asset:
                raise ValueError("primitive must not bind a resource")
            continue
        if not obj.asset or obj.asset.name not in available or obj.proxy.lower() in colors or obj.hidden:
            raise ValueError("unbound, hidden, duplicate or unknown actor")
        available.remove(obj.asset.name)
        colors.add(obj.proxy.lower())
    return scene
