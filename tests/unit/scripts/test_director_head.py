"""The optional head guide must never change other actors or the original control maps."""

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageOps

from scripts.director_head import head_guide, turn_gu_face


def controls():
    ids = Image.new("RGB", (1024, 576))
    draw = ImageDraw.Draw(ids)
    draw.ellipse((721, 203, 761, 250), fill="blue")
    draw.rectangle((719, 249, 767, 457), fill="blue")
    draw.rectangle((476, 206, 556, 502), fill="green")
    depth = ids.convert("L").point(lambda v: 92 if v else 0)
    return ids, depth


@pytest.mark.parametrize("bounds", [(456, 204, 563, 502), (457, 204, 554, 502), (466, 207, 551, 506)])
def test_middle_actor_face_moves_toward_screen_left_without_touching_the_body(bounds):
    left, top, right, bottom = bounds
    ids = Image.new("RGB", (1024, 576))
    draw = ImageDraw.Draw(ids)
    draw.ellipse((489, top, 534, top + 55), fill="lime")
    draw.rectangle((left, top + 53, right - 1, bottom - 1), fill="lime")
    depth = Image.new("L", ids.size)
    depth.paste(176, mask=ids.getchannel("G"))
    turned = turn_gu_face(ids, depth)
    assert turned.getpixel((492, top + 28)) > turned.getpixel((530, top + 28)) + 40
    assert turned.getpixel((511, 400)) == 176
    assert turned.crop((0, 0, 1024, top + 4)) == depth.crop((0, 0, 1024, top + 4))
    assert turn_gu_face(ImageOps.mirror(ids), ImageOps.mirror(depth)) == ImageOps.mirror(turned)
    ids.putpixel((400, 230), (0, 255, 0))
    with pytest.raises(ValueError, match="bounds"):
        turn_gu_face(ids, depth)


def test_face_and_bun_are_independent_and_mirror_with_the_actor():
    ids, depth = controls()
    original = ids.getchannel("B")
    face = head_guide(ids, depth, facing=True, bun=False)
    hair = head_guide(ids, depth, facing=False, bun=True)
    both = head_guide(ids, depth, facing=True, bun=True)
    assert face.getchannel("B") == original
    assert hair.getchannel("B") == both.getchannel("B")
    assert both.getchannel("B").getbbox() == (719, 193, 768, 458)
    assert both.getchannel("R").point(lambda v: 255 if v else 0) == both.getchannel("B")
    assert both.getchannel("R").crop((0, 249, 1024, 576)) == ImageChops.multiply(depth, original).crop(
        (0, 249, 1024, 576)
    )
    assert both.crop((0, 216, 1024, 576)) == face.crop((0, 216, 1024, 576))
    assert both.crop((0, 0, 1024, 203)) == hair.crop((0, 0, 1024, 203))
    nose = both.getpixel((731, 231))
    cheek = both.getpixel((751, 231))
    assert isinstance(nose, tuple)
    assert isinstance(cheek, tuple)
    assert nose[0] > cheek[0]
    assert both.getpixel((500, 220)) == (0, 0, 0)
    assert head_guide(ImageOps.mirror(ids), ImageOps.mirror(depth), facing=True, bun=True) == ImageOps.mirror(both)
    assert (ids, depth) == controls()


def test_bun_cannot_expand_into_another_actor_or_leave_the_sampling_window():
    ids, depth = controls()
    ids.putpixel((748, 198), (255, 0, 0))
    with pytest.raises(ValueError, match="overlap"):
        head_guide(ids, depth, facing=True, bun=True)
    ids, depth = controls()
    with pytest.raises(ValueError, match="margin"):
        head_guide(ImageChops.offset(ids, 0, -4), ImageChops.offset(depth, 0, -4), facing=True, bun=True)


def test_wrong_camera_depth_is_not_silently_used_for_the_distant_actor():
    ids, depth = controls()
    with pytest.raises(ValueError, match="depth"):
        head_guide(ids, ImageOps.mirror(depth), facing=True, bun=True)
