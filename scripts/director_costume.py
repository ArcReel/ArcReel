"""P0 only: replace the distant mannequin's trouser silhouette with a dress."""

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from scripts.director_closeup import closeup
from scripts.director_screen import PREFIX, dedicated
from scripts.director_shoulder import gaze_text


def dress(ids: Image.Image, depth: Image.Image) -> tuple[Image.Image, Image.Image]:
    """Preserve the existing head, ground contact and the other two actors."""
    if ids.size != (1024, 576) or depth.size != ids.size:
        raise ValueError("Expected paired 1024×576 controls")
    ids, depth = ids.convert("RGB"), depth.convert("L")
    red, green, blue = ids.split()
    if blue.getbbox() == (246, 203, 332, 458):
        regions, z = dress(ImageOps.mirror(ids), ImageOps.mirror(depth))
        return ImageOps.mirror(regions), ImageOps.mirror(z)
    if blue.getbbox() != (692, 203, 778, 458):
        raise ValueError("Unexpected distant actor bounds")

    # Coordinates for the calibrated shot. Leave clear space between the hands and skirt.
    shape = Image.new("L", ids.size)
    pen = ImageDraw.Draw(shape)
    pen.polygon(
        [
            (728, 251),
            (752, 251),
            (767, 262),
            (760, 308),
            (776, 422),
            (766, 425),
            (715, 425),
            (704, 422),
            (720, 308),
            (713, 264),
        ],
        fill=255,
    )
    pen.polygon([(716, 261), (708, 267), (702, 307), (691, 350), (705, 354), (717, 307), (724, 272)], fill=255)
    pen.polygon([(762, 259), (772, 266), (779, 306), (787, 349), (773, 353), (763, 310), (754, 276)], fill=255)
    pen.ellipse((690, 342, 705, 363), fill=255)
    pen.ellipse((773, 342, 788, 364), fill=255)
    for x, bottom in ((720, 453), (746, 457)):
        pen.rectangle((x, 422, x + 12, bottom - 4), fill=255)
        pen.ellipse((x - 12, bottom - 12, x + 13, bottom), fill=255)
    others = ImageChops.lighter(red, green)
    if ImageChops.multiply(others, shape).getbbox():
        raise ValueError("Dress would overlap another actor")
    shape.paste(blue.crop((0, 0, ids.width, 251)), (0, 0))

    # Only extrapolate the distant actor's depths, never the foreground or the wall.
    window = (640, 168, 832, 488)
    extended = ImageChops.multiply(depth, blue).crop(window)
    for _ in range(4):
        extended = extended.filter(ImageFilter.MaxFilter(13))
    z = depth.copy()
    z.paste(extended, window, ImageChops.subtract(shape, blue).crop(window))
    z.paste(0, mask=ImageChops.subtract(blue, shape))
    if z.point(lambda v: 255 if v else 0) != ImageChops.lighter(others, shape):
        raise ValueError("Dress and depth disagree")
    return Image.merge("RGB", (red, green, shape)), z


def ensemble(seed: int, *, detail: bool) -> dict:
    graph, _ = dedicated({"case": "depth", "arm": "C", "seed": seed})
    for node, suffix in (("9", "z"), ("19", "ids")):
        graph[node]["inputs"]["image"] = f"{PREFIX}dress-{suffix}.png"
    if detail:
        graph["75"]["inputs"]["prompt"] += (
            "她穿收腰的酒红色连衣长裙，裙摆向外展开，长度到小腿下方。"
            "短袖下露出自然肤色的前臂和双手，手臂与裙摆分开。裙摆下面露出肤色的脚踝和黑色低跟皮鞋。"
        )
    return graph


def smooth_dress_depth(ids: Image.Image, depth: Image.Image) -> Image.Image:
    """Diagnostic: smooth internal leg seams without averaging background into the body."""
    blue = ids.getchannel("B")
    bounds = blue.getbbox()
    if not bounds or ids.size != depth.size:
        raise ValueError("Missing or misaligned distant actor")
    window = (bounds[0], 251, bounds[2], bounds[3])
    mask = blue.crop(window)
    z = depth.convert("L")
    blur = ImageFilter.GaussianBlur(4)
    weighted = ImageChops.multiply(z.crop(window), mask).filter(blur)
    coverage = mask.filter(blur)
    pixels = bytes(
        min(255, round(value * 255 / weight)) if weight else 0
        for value, weight in zip(weighted.tobytes(), coverage.tobytes(), strict=True)
    )
    patch = Image.frombytes("L", mask.size, pixels)
    z.paste(patch, window, mask)
    return z


def turn_middle(seed: int, *, frontal: bool = True) -> dict:
    """Diagnostic only. Each actor sees only their own masked depth and prompt."""
    graph = ensemble(seed, detail=True)
    graph["9"]["inputs"]["image"] = f"{PREFIX}dress-smooth-z.png"
    subject = graph["35"]["inputs"]
    subject["prompt"] = subject["prompt"].replace("侧身朝左", gaze_text("左", frontal=frontal))
    return graph


def _add_lin(graph: dict, destination: list, sampler_settings: dict) -> None:
    """Generate Lin's portrait independently. Only her red head matte reaches the final image."""
    x, y = 265, 186
    window = {"width": 100, "height": 120}
    patch = {"x": 0, "y": 0, "width": 100, "height": 268 - y}

    def add(key: int, kind: str, **inputs: object) -> list:
        graph[str(key)] = {"class_type": kind, "inputs": inputs}
        return [str(key), 0]

    lin = add(101, "LoadImage", image=f"{PREFIX}lin.png")
    ids = add(102, "LoadImage", image=f"{PREFIX}depth-grounded-ids.png")
    positive = add(
        103,
        "TextEncodeQwenImageEditPlus",
        clip=["4", 0],
        vae=["5", 0],
        image1=lin,
        prompt=(
            "将图中这位成年女士的头向画面右侧转约三十度，视线朝右。"
            "单人头肩肖像，四分之三正脸，眉毛、双眼、鼻子和嘴唇清晰可见。"
            "保持原图的脸型、肤色、黑色齐耳短发、红围巾、米色风衣和扁平矢量插画风格。"
            "头部居中，头发完整入画，露出脖子与双肩，浅米色纯色背景，无文字。"
        ),
    )
    negative = add(104, "ConditioningZeroOut", conditioning=positive)
    latent = add(105, "EmptySD3LatentImage", width=800, height=960, batch_size=1)
    sampler = {**sampler_settings, "positive": positive, "negative": negative, "latent_image": latent}
    samples = add(106, "KSampler", **sampler)
    portrait = add(107, "VAEDecode", samples=samples, vae=["5", 0])
    reduced = add(108, "ImageScale", image=portrait, upscale_method="lanczos", crop="disabled", **window)
    head = add(109, "ImageCrop", image=reduced, **patch)
    local = add(110, "ImageCrop", image=ids, x=x, y=y, **window)
    visible = add(111, "ImageToMask", image=local, channel="red")
    inset = add(112, "GrowMask", mask=visible, expand=-2, tapered_corners=False)
    alpha = add(113, "MaskToImage", mask=inset)
    soft = add(114, "ImageBlur", image=alpha, blur_radius=1, sigma=0.9)
    matte = add(115, "ImageToMask", image=soft, channel="red")
    clipped = add(116, "CropMask", mask=matte, **patch)
    mask = add(117, "FeatherMask", mask=clipped, left=0, right=0, top=0, bottom=6)
    frame = add(
        118, "ImageCompositeMasked", destination=destination, source=head, mask=mask, resize_source=False, x=x, y=y
    )
    add(14, "SaveImage", images=frame, filename_prefix="ArcReel/Director-P0/Costume")


def portraits(seed: int) -> dict:
    graph = closeup(seed=seed, reverse=False)
    _add_lin(graph, graph["14"]["inputs"]["images"], graph["12"]["inputs"])
    return graph


def foreground(seed: int) -> dict:
    """Diagnostic only: add Lin's head to an existing frame, with no new Su sampling."""
    template = closeup(seed=seed, reverse=False)
    graph = {k: template[k] for k in ("1", "2", "3", "4", "5", "21")}
    graph["21"]["inputs"]["image"] = f"{PREFIX}depth-{seed}-portrait.png"
    _add_lin(graph, ["21", 0], template["12"]["inputs"])
    return graph
