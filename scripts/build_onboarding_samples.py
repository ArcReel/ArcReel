#!/usr/bin/env python3
"""重建首次使用引导的示例项目归档（server/services/system/onboarding_samples/{zh,en}.zip）。

示例项目只经由公开 REST 接口写入，再用项目导出生成归档，导入时与备份导入走同一条迁移与校验链路：

    uv run python scripts/local_instance.py start --port 18177
    uv run python scripts/build_onboarding_samples.py --base-url http://127.0.0.1:18177 --art-dir <图片目录>
    uv run python scripts/local_instance.py stop --data-dir <DATA_DIR>

图片目录需包含 char-mei.jpg、char-old-chen.jpg、scene-night-market.jpg 与 shot-1.jpg 至 shot-4.jpg。
"""

import argparse
import io
import json
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT / "server/services/system/onboarding_samples"

SAMPLES = {
    "zh": {
        "name": "arcreel-sample",
        "title": "示例：最后一盏灯笼",
        "episode": "第 1 集 · 雨夜",
        "source": "暴雨夜，夜市的灯笼一盏盏熄灭。少女小梅冲进老陈的灯笼铺，想为生病的奶奶带回一盏能点亮回家路的灯。老陈把亲手做的最后一盏灯笼交给她。她提灯走出小巷，身后的灯笼重新亮起，雨也停了。",
        "characters": {
            "小梅": ("char-mei.jpg", "17 岁少女，黑色齐耳短发，黄色雨衣，黑色雨靴，倔强又温柔。"),
            "老陈": ("char-old-chen.jpg", "年迈的灯笼匠，灰白胡子，圆框眼镜，深蓝色工作围裙，慈祥。"),
        },
        "scene": (
            "夜市小巷",
            "scene-night-market.jpg",
            "雨水打湿的窄巷，两侧挂满红色与琥珀色纸灯笼，石板路倒映着灯光。",
        ),
        "shots": [
            (
                "小梅冲进雨夜小巷，头顶的灯笼忽明忽暗。",
                "@[小梅] 在暴雨中冲进 @[夜市小巷]，远景，头顶灯笼大多熄灭。",
                "镜头缓慢推进，雨丝斜落，灯笼一盏盏闪烁熄灭。",
                [("voiceover", None, "那一夜，整条夜市的灯都快灭了。")],
            ),
            (
                "小梅推开灯笼铺的门，老陈抬起头。",
                "灯笼铺内中景，@[老陈] 从工作台前抬头，@[小梅] 浑身湿透站在门口。",
                "小梅喘着气推门，老陈放下竹骨缓缓起身。",
                [
                    ("dialogue", "小梅", "陈爷爷，还有灯笼吗？奶奶说想看灯回家。"),
                    ("dialogue", "老陈", "这么大的雨，你一个人跑来的？"),
                ],
            ),
            (
                "老陈把最后一盏灯笼交到小梅手里。",
                "特写，@[老陈] 布满皱纹的双手把一盏发光的纸灯笼递给 @[小梅]。",
                "老陈双手微颤地递出灯笼，暖光映亮两人的脸。",
                [("dialogue", "老陈", "这是最后一盏。拿稳了，它会带你回家。")],
            ),
            (
                "小梅提灯走出小巷，身后的灯笼依次亮起，雨停了。",
                "背影远景，@[小梅] 提着灯笼走向 @[夜市小巷] 深处，两侧灯笼依次亮起。",
                "小梅提灯远去，两侧灯笼由近及远依次亮起，雨停。",
                [("voiceover", None, "她走过的地方，灯一盏一盏亮了起来。")],
            ),
        ],
    },
    "en": {
        "name": "arcreel-sample",
        "title": "Sample: The Last Lantern",
        "episode": "Episode 1 · Rainy Night",
        "source": "On a stormy night, the lanterns of the night market go dark one by one. Mei runs into Old Chen's lantern shop, hoping to bring home a lantern for her sick grandmother. Old Chen hands her the last lantern he made. As she walks out of the alley, every lantern behind her lights up again and the rain stops.",
        "characters": {
            "Mei": (
                "char-mei.jpg",
                "17-year-old girl, short black bob, yellow raincoat, black rain boots. Stubborn but gentle.",
            ),
            "Old Chen": (
                "char-old-chen.jpg",
                "Elderly lantern maker, grey beard, round glasses, dark blue work apron. Kind.",
            ),
        },
        "scene": (
            "Night Market Alley",
            "scene-night-market.jpg",
            "Narrow rain-soaked alley lined with red and amber paper lanterns, wet cobblestones reflecting the light.",
        ),
        "shots": [
            (
                "Mei runs into the rainy alley as the lanterns flicker.",
                "Wide shot, @[Mei] runs through heavy rain into @[Night Market Alley], most lanterns overhead are dark.",
                "Slow push-in, slanting rain, lanterns flicker and go dark one by one.",
                [("voiceover", None, "That night, every light in the market was about to go out.")],
            ),
            (
                "Mei bursts into the lantern shop and Old Chen looks up.",
                "Medium shot inside the lantern shop, @[Old Chen] looks up from his workbench, @[Mei] stands dripping in the doorway.",
                "Mei pushes the door open, out of breath; Old Chen sets down the bamboo frame and rises.",
                [
                    (
                        "dialogue",
                        "Mei",
                        "Grandpa Chen, do you have any lanterns left? Grandma wants a light to come home by.",
                    ),
                    ("dialogue", "Old Chen", "In this rain? You came all this way alone?"),
                ],
            ),
            (
                "Old Chen places the last lantern in Mei's hands.",
                "Close-up, @[Old Chen]'s wrinkled hands pass a glowing paper lantern to @[Mei].",
                "Old Chen's hands tremble slightly as he passes the lantern; warm light fills both faces.",
                [("dialogue", "Old Chen", "This is the last one. Hold it tight, it will lead you home.")],
            ),
            (
                "Mei walks away with the lantern; the lanterns behind her light up and the rain stops.",
                "Wide rear shot, @[Mei] carries the lantern deeper into @[Night Market Alley] as the lanterns light up one by one.",
                "Mei walks away with the lantern; the lanterns light up from near to far and the rain stops.",
                [("voiceover", None, "Wherever she walked, the lanterns came back to life.")],
            ),
        ],
    },
}


def _request(base: str, method: str, path: str, payload: object = None, *, files: tuple[str, bytes] | None = None):
    headers = {}
    data = None
    if files is not None:
        boundary = uuid.uuid4().hex
        filename, content = files
        data = (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                f"Content-Type: application/octet-stream\r\n\r\n"
            ).encode()
            + content
            + f"\r\n--{boundary}--\r\n".encode()
        )
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    elif payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req) as resp:
        body = resp.read()
    return json.loads(body) if body and resp.headers.get_content_type() == "application/json" else body


def _storyboard_png(path: Path) -> bytes:
    image = Image.open(path).convert("RGB").resize((288, 512), Image.Resampling.LANCZOS)
    flat = image.filter(ImageFilter.MedianFilter(3)).quantize(colors=64, dither=Image.Dither.NONE).convert("RGB")
    buffer = io.BytesIO()
    flat.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def build(base: str, art: Path, locale: str) -> Path:
    spec = SAMPLES[locale]
    api = base + "/api/v1"
    name = f"{spec['name']}-{locale}"
    project = f"/projects/{name}"
    _request(
        api,
        "POST",
        "/projects",
        {
            "name": name,
            "title": spec["title"],
            "content_mode": "drama",
            "aspect_ratio": "9:16",
            "generation_mode": "storyboard",
            "style_template_id": "anim_ghibli",
        },
    )
    _request(api, "POST", f"{project}/episodes", {"title": spec["episode"], "source_text": spec["source"]})
    for char_name, (image, description) in spec["characters"].items():
        _request(api, "POST", f"{project}/characters", {"name": char_name, "description": description})
        _request(
            api,
            "POST",
            f"{project}/upload/character?name={urllib.parse.quote(char_name)}",
            files=(image, (art / image).read_bytes()),
        )
    scene_name, scene_image, scene_description = spec["scene"]
    _request(api, "POST", f"{project}/scenes", {"name": scene_name, "description": scene_description})
    _request(
        api,
        "POST",
        f"{project}/upload/scene?name={urllib.parse.quote(scene_name)}",
        files=(scene_image, (art / scene_image).read_bytes()),
    )
    characters = list(spec["characters"])
    items = [
        {
            "characters_in_scene": [c for c in characters if f"@[{c}]" in prompt],
            "scenes": [scene_name] if f"@[{scene_name}]" in prompt else [],
            "source_text": source,
            "scene_description": source,
            "image_prompt": prompt,
            "video_prompt": motion,
            "duration_seconds": 8 if len(lines) > 1 else 5,
            "utterances": [{"kind": kind, "speaker": speaker, "text": text} for kind, speaker, text in lines],
        }
        for source, prompt, motion, lines in spec["shots"]
    ]
    edit = _request(
        api,
        "POST",
        f"{project}/script-edits",
        {
            "episode": 1,
            "expected_revision": 0,
            "operations": [{"op": "append", "items": items}],
        },
    )
    workspace = _request(api, "GET", f"{project}/workspace")
    script_file = Path(workspace["project"]["episodes"][0]["script_file"]).name
    script = _request(api, "GET", f"{project}/scripts/{script_file}")["script"]
    for index, scene in enumerate(script["scenes"], start=1):
        _request(
            api,
            "POST",
            f"{project}/shots/{scene['scene_id']}/upload/storyboard?script_file={script_file}",
            files=(f"shot-{index}.png", _storyboard_png(art / f"shot-{index}.jpg")),
        )
    _request(api, "POST", f"{project}/episodes/1/edit-timelines", {"from": "script", "name": spec["episode"]})
    token = _request(api, "POST", f"{project}/export/token?scope=current")["download_token"]
    archive = _request(api, "GET", f"{project}/export?scope=current&download_token={token}")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    target = OUTPUT_DIR / f"{locale}.zip"
    target.write_bytes(archive)
    print(target, len(archive), edit.get("revision"))
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--art-dir", type=Path, required=True)
    args = parser.parse_args()
    for locale in SAMPLES:
        build(args.base_url.rstrip("/"), args.art_dir, locale)


if __name__ == "__main__":
    main()
