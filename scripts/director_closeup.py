"""Build offline ComfyUI prompts for the calibrated studio's distant head-and-shoulders pass."""

import argparse
import json
from pathlib import Path

_TEMPLATE = Path(__file__).resolve().parents[1] / "tests/fixtures/director/qwen-edit-shoulder-api.json"


def closeup(*, seed: int, reverse: bool, strength: float = 0) -> dict:
    """Generate a portrait independently of the original frame, then replace only its visible head."""
    template = json.loads(_TEMPLATE.read_text(encoding="utf-8"))
    graph = {k: template[k] for k in ("1", "2", "3", "4", "5", "8", "10", "12")}
    suffix = "-reverse" if reverse else ""
    x, y = (243 if reverse else 701), 188
    width, height = 80, 96
    high = {"width": width * 10, "height": height * 10}
    patch = {"x": 0, "y": 0, "width": width, "height": 251 - y}

    def add(key: int, kind: str, title: str, **inputs: object) -> list:
        graph[str(key)] = {"class_type": kind, "_meta": {"title": title}, "inputs": inputs}
        return [str(key), 0]

    def load(key: int, name: str, title: str) -> list:
        return add(key, "LoadImage", title, image=f"ArcReel-Director-P0-{name}.png")

    def save(key: int, name: str, image: list) -> None:
        add(key, "SaveImage", name, images=image, filename_prefix=f"ArcReel/Director-P0/{name}")

    identity = load(15, "su", "Identity · Su")
    guide = load(9, f"head-both{suffix}", "R relief / B silhouette")
    direction = "右" if reverse else "左"
    prompt = (
        f"将图中这位成年女士的头向画面{direction}侧转约三十度，视线朝{direction}。"
        "单人头肩肖像，四分之三正脸，眉毛、双眼、鼻子和嘴唇清晰可见。"
        "保持原图的脸型、肤色、棕色高发髻、金耳环、酒红色衣领和扁平矢量插画风格。"
        "头部居中，发髻完整入画，露出脖子与双肩，浅米色纯色背景，无文字。"
    )
    positive = add(
        6, "TextEncodeQwenImageEditPlus", "Portrait only", clip=["4", 0], vae=["5", 0], image1=identity, prompt=prompt
    )
    negative = add(7, "ConditioningZeroOut", "Negative", conditioning=positive)
    local = add(16, "ImageCrop", "Head and shoulders", image=guide, x=x, y=y, width=width, height=height)
    relief = add(17, "ImageToMask", "Face relief", image=local, channel="red")
    grey = add(18, "MaskToImage", "Relief to image", mask=relief)
    control = add(19, "ImageScale", "10× guide", image=grey, upscale_method="bilinear", crop="disabled", **high)
    graph["10"]["inputs"].update(positive=positive, negative=negative, image=control, strength=strength)
    graph["10"]["_meta"]["title"] = "Portrait relief · set strength to 0 for comparison"
    latent = add(11, "EmptySD3LatentImage", "Independent portrait", batch_size=1, **high)
    graph["12"]["inputs"].update(seed=seed, latent_image=latent)
    portrait = add(13, "VAEDecode", "Full-resolution portrait", samples=["12", 0], vae=["5", 0])
    save(20, "Portrait", portrait)

    # The base frame is never connected to the sampler. Keep the shoulder context out of the final patch.
    frame = load(21, f"depth-{seed}-base{suffix}", "Original frame")
    reduced = add(
        22,
        "ImageScale",
        "Restore scale",
        image=portrait,
        upscale_method="lanczos",
        crop="disabled",
        width=width,
        height=height,
    )
    head = add(23, "ImageCrop", "Exclude shoulders", image=reduced, **patch)
    visible = add(24, "ImageToMask", "Distant actor", image=local, channel="blue")
    inset = add(25, "GrowMask", "Trim edge", mask=visible, expand=-2, tapered_corners=False)
    alpha = add(26, "MaskToImage", "Edge matte", mask=inset)
    soft = add(27, "ImageBlur", "Soften edge", image=alpha, blur_radius=1, sigma=0.9)
    matte = add(28, "ImageToMask", "Head matte", image=soft, channel="red")
    clipped = add(29, "CropMask", "Stop before body", mask=matte, **patch)
    mask = add(30, "FeatherMask", "Neck transition", mask=clipped, left=0, right=0, top=0, bottom=6)
    result = add(
        31,
        "ImageCompositeMasked",
        "Head only",
        destination=frame,
        source=head,
        mask=mask,
        resize_source=False,
        x=x,
        y=y,
    )
    save(14, "Closeup", result)
    return graph


def prepare(output: Path) -> None:
    output.mkdir(parents=True, exist_ok=False)
    for seed, reverse in ((41959, False), (27183, False), (80933, False), (41959, True)):
        # Keep the original pair intact; soft is a separate check for jagged edges.
        for mode, strength in (("off", 0), ("on", 0.65), ("soft", 0.35)):
            name = f"closeup-{seed}-{'reverse-' if reverse else ''}{mode}-api.json"
            graph = closeup(seed=seed, reverse=reverse, strength=strength)
            (output / name).write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    prepare(parser.parse_args().output)
