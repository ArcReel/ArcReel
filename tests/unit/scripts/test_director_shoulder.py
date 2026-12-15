import pytest
from PIL import Image, ImageChops, ImageDraw, ImageOps

from scripts.director_shoulder import jacket, shoulder_graph


def test_jacket_preserves_foreground_and_head_and_mirrors_depth():
    ids = Image.new("RGB", (1024, 576))
    draw = ImageDraw.Draw(ids)
    draw.rectangle((0, 0, 405, 575), fill="red")
    draw.rectangle((617, 298, 880, 575), fill="lime")
    draw.rectangle((726, 130, 781, 304), fill="lime")
    draw.ellipse((651, 288, 690, 324), fill="lime")
    z = ImageOps.grayscale(ids)
    regions, depth = jacket(ids, z)
    assert regions.getchannel("R") == ids.getchannel("R")
    assert regions.crop((0, 0, 1024, 261)) == ids.crop((0, 0, 1024, 261))
    assert depth.crop((0, 0, 1024, 261)) == z.crop((0, 0, 1024, 261))
    assert regions.getpixel((670, 289)) == (0, 0, 0)
    assert regions.getpixel((709, 281)) == (0, 255, 0)
    assert depth.point(lambda v: 255 if v else 0) == ImageChops.lighter(
        regions.getchannel("R"), regions.getchannel("G")
    )
    assert jacket(ImageOps.mirror(ids), ImageOps.mirror(z)) == (ImageOps.mirror(regions), ImageOps.mirror(depth))
    draw.point((700, 310), fill="red")
    with pytest.raises(ValueError, match="overlap"):
        jacket(ids, z)


def test_direction_only_changes_subject_text():
    base = shoulder_graph(41959, gaze=False)
    guided = shoulder_graph(41959, gaze=True)
    assert [k for k in base if base[k] != guided[k]] == ["35"]
    assert "画面左" in guided["35"]["inputs"]["prompt"]
    assert "画面右" in shoulder_graph(41959, gaze=True, reverse=True)["35"]["inputs"]["prompt"]
    turned = shoulder_graph(41959, gaze=True, frontal=False)
    assert [k for k in guided if guided[k] != turned[k]] == ["35"]
    assert "正面站立" not in turned["35"]["inputs"]["prompt"]
    assert "看向画面左边" in turned["35"]["inputs"]["prompt"]
    assert {base[k]["inputs"]["seed"] for k in ("38", "58")} == {41959}
