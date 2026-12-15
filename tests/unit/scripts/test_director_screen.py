import copy
import json

import pytest
from PIL import Image, ImageDraw, PngImagePlugin

from scripts.director_screen import PREFIX, anonymize, comparison, dedicated, evaluate, prepare, samples


def test_qwen_pair_only_adds_composition_and_its_legend():
    rows = samples()
    assert len({r["id"] for r in rows}) == 27
    for a, b, c in zip(rows[::3], rows[1::3], rows[2::3], strict=True):
        assert a["seed"] == b["seed"] == c["seed"]
        assert a["expected"] == b["expected"] == c["expected"]
        left, right = comparison(a), comparison(b)
        encoder = right["6"]["inputs"]
        control = right.pop(encoder.pop("image3")[0])
        layout = "depth-grounded" if a["case"] == "depth" else a["case"]
        assert control["inputs"]["image"] == f"{PREFIX}{layout}.png"
        assert "蓝色人偶对应林晚，橙色人偶对应顾辰" in encoder["prompt"]
        assert ("绿色人偶对应苏云" in encoder["prompt"]) == (a["case"] == "depth")
        encoder["prompt"] = encoder["prompt"].split("\n图3")[0]
        assert left == right
        with pytest.raises(ValueError, match="dedicated"):
            comparison(c)
        stages = dedicated(c)
        assert len(stages) == (2 if c["case"] == "depth" else 1)
        for stage in stages:
            assert {v["inputs"]["seed"] for v in stage.values() if v["class_type"] == "KSampler"} == {a["seed"]}
        assert stages[0]["9"]["inputs"]["image"] == f"{PREFIX}{layout}-z.png"
        assert stages[0]["19"]["inputs"]["image"] == f"{PREFIX}{layout}-ids.png"
        if len(stages) == 2:
            assert stages[1]["21"]["inputs"]["image"] == f"{PREFIX}depth-{a['seed']}-base.png"
            assert stages[1]["10"]["inputs"]["strength"] == 0


def test_roundtrip_preserves_cast_order_and_strips_workflow_metadata(tmp_path):
    for name, color in zip(("lin", "gu", "su"), ("red", "orange", "green"), strict=True):
        Image.new("RGB", (640, 800), color).save(tmp_path / f"{name}.png")
    frame = Image.new("RGB", (1024, 576), "tan")
    frame.save(tmp_path / "studio.png")
    for layout in ("dialogue", "shoulder", "depth-grounded"):
        for suffix in ("", "-ids", "-z"):
            frame.save(tmp_path / f"{layout}{suffix}.png")
    ids = Image.new("RGB", frame.size)
    ImageDraw.Draw(ids).rectangle((721, 203, 761, 250), fill="blue")
    ids.save(tmp_path / "depth-grounded-ids.png")
    out = tmp_path / "trial"
    prepare(tmp_path, out)
    with Image.open(out / "cast-3.png") as sheet:
        assert [sheet.getpixel((x, 100)) for x in (0, 640, 1280)] == [(255, 0, 0), (255, 165, 0), (0, 128, 0)]
    meta = PngImagePlugin.PngInfo()
    meta.add_text("prompt", "group identifier")
    rows = json.loads((out / "samples.json").read_text())
    for row in rows[:-1]:
        frame.save(out / f"{row['id']}.png", pnginfo=meta)
    with pytest.raises(ValueError, match="缺少结果"):
        anonymize(out)
    last = out / f"{rows[-1]['id']}.png"
    frame.resize((16, 9)).save(last)
    with pytest.raises(ValueError, match="1024"):
        anonymize(out)
    frame.save(last, pnginfo=meta)
    anonymize(out)
    ratings = json.loads((out / "review/ratings.json").read_text())
    assert len(ratings) == 27
    for rating in ratings:
        with Image.open(out / "review" / f"{rating['code']}.png") as image:
            assert not image.info


def test_shared_baseline_is_scored_once_per_contrast_without_pooling():
    key = {str(i): r["id"] for i, r in enumerate(samples())}
    ratings = [
        {"code": code, "identity": True, "blocking": name.endswith("-C"), "pose": True, "clean": True, "reason": "站位"}
        for code, name in key.items()
    ]
    original = copy.deepcopy(ratings)
    result = evaluate(ratings, key)
    assert result["B"]["decision"] == "hold"
    assert result["C"]["decision"] == "continue"
    assert ratings == original
    assert result["C"]["totals"] == {"A": 0, "C": 9}
    with pytest.raises(ValueError, match="27"):
        evaluate(ratings[:-1], key)
    with pytest.raises(ValueError, match="27"):
        evaluate([*ratings[:-1], ratings[0]], key)
    with pytest.raises(ValueError, match="27"):
        evaluate(ratings, {**key, "0": key["1"]})
