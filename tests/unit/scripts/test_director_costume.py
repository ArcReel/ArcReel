import pytest
from PIL import Image, ImageChops, ImageDraw, ImageOps

from scripts.director_costume import dress, ensemble, foreground, portraits, smooth_dress_depth, turn_middle
from scripts.director_screen import dedicated


def controls():
    ids = Image.new("RGB", (1024, 576))
    pen = ImageDraw.Draw(ids)
    pen.rectangle((267, 205, 379, 546), fill="red")
    pen.rectangle((456, 204, 562, 501), fill="lime")
    pen.rectangle((721, 203, 761, 249), fill="blue")
    pen.rectangle((692, 250, 777, 385), fill="blue")
    for x in (718, 741):
        pen.rectangle((x, 386, x + 18, 457), fill="blue")
    return ids, ImageOps.grayscale(ids)


def test_skirt_fills_leg_gap_but_frees_hands_ankles_and_preserves_portrait():
    ids, z = controls()
    regions, depth = dress(ids, z)
    for channel in "RG":
        assert regions.getchannel(channel) == ids.getchannel(channel)
    assert regions.crop((0, 0, 1024, 251)) == ids.crop((0, 0, 1024, 251))
    assert depth.crop((0, 0, 1024, 251)) == z.crop((0, 0, 1024, 251))
    su = regions.getchannel("B")
    assert su.getpixel((739, 401)) == 255
    assert su.getpixel((739, 438)) == 0
    assert su.getpixel((710, 350)) == 0
    assert su.getpixel((700, 350)) == 255
    assert su.getbbox()[3] == 458
    mask = ImageChops.lighter(ImageChops.lighter(*regions.split()[:2]), su)
    assert depth.point(lambda v: 255 if v else 0) == mask
    assert dress(ImageOps.mirror(ids), ImageOps.mirror(z)) == (ImageOps.mirror(regions), ImageOps.mirror(depth))
    ids.putpixel((739, 401), (255, 0, 0))
    with pytest.raises(ValueError, match="overlap"):
        dress(ids, z)


def test_costume_and_detail_text_are_separate_interventions():
    original, _ = dedicated({"case": "depth", "arm": "C", "seed": 53849})
    dressed = ensemble(53849, detail=False)
    assert {k for k in original if original[k] != dressed[k]} == {"9", "19"}
    detail = ensemble(53849, detail=True)
    assert {k for k in dressed if dressed[k] != detail[k]} == {"75"}
    assert "黑色" in detail["75"]["inputs"]["prompt"]


def test_smoothing_removes_internal_depth_seams_without_blurring_the_outline():
    ids, z = dress(*controls())
    z.paste(90, mask=ids.getchannel("B"))
    z.putpixel((738, 386), 20)
    z.putpixel((739, 386), 103)
    z.putpixel((730, 224), 97)
    result = smooth_dress_depth(ids, z)
    assert abs(result.getpixel((738, 386)) - result.getpixel((739, 386))) <= 1
    assert result.getpixel((730, 224)) == 97
    diff = ImageChops.difference(z, result)
    assert ImageChops.subtract(diff, ids.getchannel("B")).getbbox() is None
    assert result.point(bool) == z.point(bool)
    base = ensemble(18743, detail=True)
    revised = turn_middle(18743)
    assert {k for k in base if base[k] != revised[k]} == {"9", "35"}
    assert "画面左" in revised["35"]["inputs"]["prompt"]
    turned = turn_middle(18743, frontal=False)
    assert {k for k in revised if revised[k] != turned[k]} == {"35"}
    assert "正面站立" not in turned["35"]["inputs"]["prompt"]
    assert "红领带" in turned["35"]["inputs"]["prompt"]
    assert "看向画面左边" in turned["35"]["inputs"]["prompt"]


def test_both_portraits_share_the_base_frame_but_not_the_mask_or_sampler():
    graph = portraits(53849)
    inputs = [v["inputs"]["image"] for v in graph.values() if v["class_type"] == "LoadImage"]
    assert len([name for name in inputs if name.endswith("-base.png")]) == 1
    assert not any("portrait.png" in name for name in inputs)
    assert {n["inputs"]["channel"] for n in graph.values() if n["class_type"] == "ImageToMask"} >= {"red", "blue"}
    samplers = [v["inputs"] for v in graph.values() if v["class_type"] == "KSampler"]
    assert [v["seed"] for v in samplers] == [53849, 53849]
    lin = graph[graph["14"]["inputs"]["images"][0]]["inputs"]
    su = graph[lin["destination"][0]]["inputs"]
    assert (lin["x"], lin["y"]) == (265, 186)
    assert (su["x"], su["y"]) == (701, 188)
    for paste, stop in ((lin, 268), (su, 251)):
        crop = graph[paste["source"][0]]["inputs"]
        assert crop["height"] + paste["y"] == stop
    for g in (graph, foreground(53849)):
        for node in g.values():
            for value in node["inputs"].values():
                if isinstance(value, list):
                    assert value[0] in g
