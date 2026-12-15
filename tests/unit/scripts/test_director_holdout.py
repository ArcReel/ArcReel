import json

import pytest
from PIL import Image, ImageDraw

from scripts.director_evaluation import CRITERIA
from scripts.director_holdout import evaluate, graphs, prepare, samples, verify
from scripts.director_screen import samples as prior_samples


@pytest.mark.parametrize("costume", [False, True])
def test_holdout_is_paired_across_stages_and_disjoint_from_development(costume):
    rows = samples(costume=costume)
    assert len({row["id"] for row in rows}) == 18
    assert not {r["seed"] for r in rows} & {r["seed"] for r in prior_samples()}
    assert not {r["seed"] for r in rows} & {r["seed"] for r in samples(costume=not costume)}
    for a, c in zip(rows[::2], rows[1::2], strict=True):
        assert a["arm"] == "A"
        assert c["arm"] == "C"
        assert a["seed"] == c["seed"]
        assert a["expected"] == c["expected"]
        (baseline,) = graphs(a)
        stages = graphs(c)
        assert len(stages) == (2 if c["case"] == "depth" else 1)
        for graph in stages:
            assert graph["1"] == baseline["1"]
            assert {v["inputs"]["seed"] for v in graph.values() if v["class_type"] == "KSampler"} == {a["seed"]}
        if c["case"] == "shoulder":
            assert "jacket" in stages[0]["9"]["inputs"]["image"]
            assert "画面左" in stages[0]["35"]["inputs"]["prompt"]
        if c["case"] == "depth":
            assert stages[1]["21"]["inputs"]["image"].endswith(f"-{a['seed']}-base.png")
            assert ("dress" in stages[0]["9"]["inputs"]["image"]) == costume
            assert sum(v["class_type"] == "KSampler" for v in stages[1].values()) == (2 if costume else 1)


def test_holdout_rejects_previous_ids_and_requires_two_shoulders():
    key = {str(i): row["id"] for i, row in enumerate(samples())}
    ratings = [{"code": code, **dict.fromkeys(CRITERIA, True), "reason": "朝向"} for code in key]
    for row in ratings:
        row["pose"] = key[row["code"]].endswith("-C")
    shoulders = [r for r in ratings if key[r["code"]].startswith("shoulder-") and r["pose"]]
    shoulders[0]["pose"] = shoulders[1]["pose"] = False
    result = evaluate(ratings, key)
    assert result["decision"] == "hold"
    assert result["totals"] == {"A": 0, "C": 7}
    shoulders[0]["pose"] = True
    assert evaluate(ratings, key)["decision"] == "continue"
    with pytest.raises(ValueError, match="18"):
        evaluate(ratings, key, costume=True)
    with pytest.raises(ValueError, match="18"):
        evaluate(ratings, {**key, "0": prior_samples()[0]["id"]})


@pytest.mark.parametrize(("costume", "control"), [(False, "jacket-z.png"), (True, "dress-ids.png")])
def test_holdout_freeze_checks_materials_and_requires_every_input(tmp_path, costume, control):
    for actor in ("lin", "gu", "su"):
        Image.new("RGB", (640, 800)).save(tmp_path / f"{actor}.png")
    frame = Image.new("RGB", (1024, 576))
    frame.save(tmp_path / "studio.png")
    for name, bounds, color in (
        ("dialogue", (20, 20, 70, 350), "red"),
        ("depth-grounded", (721, 203, 761, 250), "blue"),
        ("shoulder", (617, 130, 880, 575), "lime"),
    ):
        ids = frame.copy()
        ImageDraw.Draw(ids).rectangle(bounds, fill=color)
        if name == "depth-grounded":
            ImageDraw.Draw(ids).rectangle((692, 251, 777, 457), fill="blue")
        ids.save(tmp_path / f"{name}-ids.png")
        ids.convert("L").save(tmp_path / f"{name}-z.png")
        frame.save(tmp_path / f"{name}.png")
    root = tmp_path / "screen"
    prepare(tmp_path, root, costume=costume)
    verify(root, costume=costume)
    with pytest.raises(ValueError, match="复评版本"):
        verify(root, costume=not costume)
    manifest = root / "frozen.json"
    original = json.loads(manifest.read_text())
    manifest.write_text(json.dumps({k: v for k, v in original.items() if k != control}))
    with pytest.raises(ValueError, match="冻结清单缺少"):
        verify(root, costume=costume)
    manifest.write_text(json.dumps(original))
    frame.save(root / control)
    with pytest.raises(ValueError, match="冻结后文件发生变化"):
        verify(root, costume=costume)
