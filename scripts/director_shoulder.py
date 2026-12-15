"""Calibrated shoulder-shot controls for the P0 studio only. No model calls."""

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from scripts.director_screen import PREFIX, dedicated

# Screen-space outline from the collar to the cuffs. Keep the original hands and trousers.
_JACKET = (
    (726, 261),
    (717, 270),
    (672, 291),
    (659, 298),
    (653, 308),
    (646, 349),
    (636, 414),
    (621, 515),
    (662, 521),
    (675, 438),
    (681, 396),
    (676, 485),
    (675, 521),
    (822, 521),
    (824, 403),
    (829, 440),
    (826, 521),
    (869, 521),
    (876, 427),
    (868, 357),
    (861, 313),
    (855, 304),
    (842, 296),
    (790, 271),
    (781, 261),
)


def jacket(ids: Image.Image, depth: Image.Image) -> tuple[Image.Image, Image.Image]:
    """Align the visible matte and depth support without redrawing the foreground or head."""
    if ids.size != (1024, 576) or depth.size != ids.size:
        raise ValueError("Expected paired 1024×576 controls")
    ids, depth = ids.convert("RGB"), depth.convert("L")
    box = ids.getchannel("G").getbbox()
    if box == (143, 130, 407, 576):
        regions, z = jacket(ImageOps.mirror(ids), ImageOps.mirror(depth))
        return ImageOps.mirror(regions), ImageOps.mirror(z)
    if box != (617, 130, 881, 576):
        raise ValueError("Unexpected subject bounds for the shoulder camera")
    red, subject, blue = ids.split()
    outline = Image.new("L", ids.size)
    ImageDraw.Draw(outline).polygon(_JACKET, fill=255)
    if ImageChops.multiply(outline, ImageChops.lighter(red, blue)).getbbox():
        raise ValueError("Jacket would overlap another actor")
    window = (617, 261, 881, 522)
    updated = subject.copy()
    updated.paste(outline.crop(window), window)
    # Extend nearby depths into the new shoulder seam; don't introduce a black band.
    extended = depth.crop(window)
    for _ in range(4):
        extended = extended.filter(ImageFilter.MaxFilter(13))
    z = depth.copy()
    z.paste(extended, window, ImageChops.subtract(updated, subject).crop(window))
    z.paste(0, mask=ImageChops.subtract(subject, updated))
    if z.point(lambda v: 255 if v else 0) != ImageChops.lighter(ImageChops.lighter(red, updated), blue):
        raise ValueError("Depth and visible actors disagree")
    return Image.merge("RGB", (red, updated, blue)), z


def gaze_text(side: str, *, frontal: bool) -> str:
    """Keep the lapel and tie visible. Frontal stance is a separate, optional instruction."""
    text = f"胸前的西装翻领和红领带清晰可见，正脸轻轻转向画面{side}侧，双眼透过眼镜看向画面{side}边"
    return f"正面站立，{text}" if frontal else text


def shoulder_graph(seed: int, *, gaze: bool, reverse: bool = False, frontal: bool = True) -> dict:
    (shot,) = dedicated({"case": "shoulder", "arm": "C", "seed": seed})
    stem = "jacket-reverse" if reverse else "jacket"
    for node, suffix in (("9", "z"), ("19", "ids")):
        shot[node]["inputs"]["image"] = f"{PREFIX}{stem}-{suffix}.png"
    if gaze:
        side = "右" if reverse else "左"
        subject = shot["35"]["inputs"]
        subject["prompt"] = subject["prompt"].replace("正面对着镜头略微侧头", gaze_text(side, frontal=frontal))
    return shot
