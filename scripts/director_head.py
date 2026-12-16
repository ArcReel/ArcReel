"""Offline P0 controls for the calibrated three-actor shot only. No provider calls."""

import argparse
import json
from math import exp
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageOps


def _face_relief(dx: int, dy: int) -> int:
    """Asymmetric facial features in local pixels, relative to the crown."""

    def bump(x: int, y: int, w: int, h: int) -> float:
        return exp(-(((dx - x) / w) ** 2 + ((dy - y) / h) ** 2))

    value = 92 + 60 * bump(-7, 26, 15, 15) + 75 * bump(-10, 28, 3, 5)
    value -= 51 * (bump(-15, 22, 3, 2) + bump(-2, 22, 5, 2)) + 37 * bump(-8, 35, 6, 2)
    return round(value)


def turn_gu_face(ids: Image.Image, depth: Image.Image) -> Image.Image:
    """Bring the middle actor's nearer face toward screen-left. Leave the body untouched."""
    if ids.size != (1024, 576) or depth.size != ids.size:
        raise ValueError("Expected paired 1024×576 controls")
    green = ids.convert("RGB").getchannel("G")
    # The original two probes and the editor rig use different head heights.
    calibrated = {(456, 204, 563, 502), (457, 204, 554, 502), (466, 207, 551, 506)}
    bounds = green.getbbox()
    mirrored = {(ids.width - right, top, ids.width - left, bottom) for left, top, right, bottom in calibrated}
    if bounds in mirrored:
        return ImageOps.mirror(turn_gu_face(ImageOps.mirror(ids), ImageOps.mirror(depth)))
    if bounds is None or bounds not in calibrated:
        raise ValueError("Unexpected middle actor bounds")
    top = bounds[1]
    source = depth.convert("L")
    turned = source.copy()
    for y in range(top + 4, top + 53):
        xs = [x for x in range(bounds[0], bounds[2]) if green.getpixel((x, y))]
        if len(xs) < 2:
            continue
        left, right = xs[0], xs[-1]
        span = right - left
        for x in xs:
            side = (right - x) / span * 2 - 1
            nose = exp(-(((x - (left + span * 0.32)) / 3) ** 2 + ((y - top - 28) / 6) ** 2))
            value = source.getpixel((x, y))
            if not isinstance(value, int):
                raise ValueError("Expected grayscale depth")
            turned.putpixel((x, y), max(1, min(255, value + round(36 * side + 28 * nose))))
    changed = ImageChops.difference(turned, source)
    if changed.crop((0, 0, 1024, top + 4)).getbbox() or changed.crop((0, top + 53, 1024, 576)).getbbox():
        raise ValueError("Face turn left the head")
    if ImageChops.subtract(changed, green).getbbox():
        raise ValueError("Face turn left the actor")
    return turned


def head_guide(ids: Image.Image, depth: Image.Image, *, facing: bool, bun: bool) -> Image.Image:
    """Pack a stylised relief (R) and the visible distant silhouette (B), not metric depth."""
    if ids.size != (1024, 576) or depth.size != ids.size:
        raise ValueError("Expected paired 1024×576 controls")
    red, green, visible = ids.convert("RGB").split()
    box = visible.getbbox()
    if not box:
        raise ValueError("Missing distant actor")
    top = box[1]
    # The calibrated mannequin has a 41 × 48 px head. Exclude its neck and shoulders.
    head = visible.crop((0, top + 12, ids.width, top + 36)).getbbox()
    if not head or not 39 <= head[2] - head[0] <= 43:
        raise ValueError("Unexpected head size")
    cx = (head[0] + head[2] - 1) // 2
    sign = 1 if cx > ids.width // 2 else -1
    relief = ImageChops.multiply(depth.convert("L"), visible)
    if relief.point(lambda value: 255 if value else 0) != visible:
        raise ValueError("Distant silhouette has missing or misaligned depth")
    if facing:
        # Relief relative to the crown, facing inwards: brow sockets, nose and lips.
        for dy in range(10, 46):
            for dx in range(-20, 21):
                point = cx + sign * dx, top + dy
                if visible.getpixel(point):
                    relief.putpixel(point, _face_relief(dx, dy))
    if bun:
        # Keep the original head pixels; only add the projecting part of the bun.
        hair = Image.new("L", ids.size)
        x = cx + sign * 7
        ImageDraw.Draw(hair).ellipse((x - 11, top - 10, x + 11, top + 12), fill=255)
        if ImageChops.multiply(hair, ImageChops.lighter(red, green)).getbbox():
            raise ValueError("Bun would overlap another actor")
        relief.paste(88, (0, 0, *ids.size), ImageChops.subtract(hair, visible))
        visible = ImageChops.lighter(visible, hair)
    left, upper = (640 if sign == 1 else 192), 168
    bounds = visible.getbbox()
    if not bounds or min(bounds[0] - left, left + 192 - bounds[2], bounds[1] - upper, upper + 320 - bounds[3]) < 24:
        raise ValueError("Insufficient sampling margin in the fixed 192×320 window")
    return Image.merge("RGB", (relief, Image.new("L", ids.size), visible))


def head_composite(*, reverse: bool, seed: int = 41959) -> dict:
    """Re-use two finished PNGs; never sample again to restore the body."""
    suffix = "-reverse" if reverse else ""
    window = {"x": 192 if reverse else 640, "y": 168, "width": 192, "height": 83}

    def load(name: str, title: str) -> dict:
        return {
            "class_type": "LoadImage",
            "inputs": {"image": f"ArcReel-Director-P0-{name}{suffix}.png"},
            "_meta": {"title": title},
        }

    return {
        "1": load(f"depth-{seed}-base", "Original frame"),
        "2": load(f"depth-{seed}-both", "Candidate frame"),
        "3": load("head-both", "Distant silhouette · B"),
        "4": {"class_type": "ImageToMask", "inputs": {"image": ["3", 0], "channel": "blue"}},
        "5": {"class_type": "CropMask", "inputs": {"mask": ["4", 0], **window}},
        "6": {
            "class_type": "FeatherMask",
            "inputs": {"mask": ["5", 0], "left": 0, "right": 0, "top": 0, "bottom": 6},
        },
        "7": {"class_type": "ImageCrop", "inputs": {"image": ["2", 0], **window}},
        "8": {
            "class_type": "ImageCompositeMasked",
            "inputs": {
                "destination": ["1", 0],
                "source": ["7", 0],
                "mask": ["6", 0],
                "x": window["x"],
                "y": window["y"],
                "resize_source": False,
            },
        },
        "14": {
            "class_type": "SaveImage",
            "inputs": {"images": ["8", 0], "filename_prefix": "ArcReel/Director-P0/HeadOnly"},
        },
    }


def prepare(source: Path, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=False)
    for suffix in ("", "-reverse"):
        shot = source / f"depth-grounded{suffix}"
        (output / f"head-only{suffix}-api.json").write_text(
            json.dumps(head_composite(reverse=bool(suffix)), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with Image.open(f"{shot}-ids.png") as ids, Image.open(f"{shot}-z.png") as depth:
            for variant in ("base", "facing", "bun", "both"):
                key = f"head-{variant}{suffix}"
                guide = head_guide(ids, depth, facing=variant in ("facing", "both"), bun=variant in ("bun", "both"))
                guide.save(output / f"{key}.png")
                graph = json.loads(Path(f"{shot}-zoom-api.json").read_text(encoding="utf-8"))
                # Isolate the changed controls so the other two branches can be cached.
                graph["101"] = {
                    "class_type": "LoadImage",
                    "inputs": {"image": f"ArcReel-Director-P0-{key}.png"},
                    "_meta": {"title": "Distant actor · R relief / B silhouette"},
                }
                graph["102"] = {"class_type": "ImageToMask", "inputs": {"image": ["101", 0], "channel": "red"}}
                graph["70"]["inputs"]["image"] = ["101", 0]
                graph["71"]["inputs"]["destination"] = ["102", 0]
                graph["14"]["inputs"]["filename_prefix"] = "ArcReel/Director-P0/Qwen-Head"
                for node in ("38", "58", "78"):
                    graph[node]["inputs"]["seed"] = 41959
                (output / f"{key}-api.json").write_text(
                    json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8"
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.source, args.output)
