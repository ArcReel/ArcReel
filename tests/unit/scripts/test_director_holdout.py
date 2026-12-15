import json

import pytest
from PIL import Image, ImageDraw

from scripts.director_evaluation import CRITERIA
from scripts.director_holdout import evaluate, graphs, prepare, samples, verify
from scripts.director_screen import samples as prior_samples


def test_holdout_is_paired_across_stages_and_disjoint_from_development():
    rows = samples()
    assert len({row["id"] for row in rows}) == 18
    assert not {r["seed"] for r in rows} & {r["seed"] for r in prior_samples()}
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
        evaluate(ratings, {**key, "0": prior_samples()[0]["id"]})


def test_holdout_freeze_checks_materials_and_requires_every_input(tmp_path):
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
        ids.save(tmp_path / f"{name}-ids.png")
        ids.convert("L").save(tmp_path / f"{name}-z.png")
        frame.save(tmp_path / f"{name}.png")
    root = tmp_path / "screen"
    prepare(tmp_path, root)
    verify(root)
    manifest = root / "frozen.json"
    original = json.loads(manifest.read_text())
    manifest.write_text(json.dumps({k: v for k, v in original.items() if k != "jacket-z.png"}))
    with pytest.raises(ValueError, match="jacket-z"):
        verify(root)
    manifest.write_text(json.dumps(original))
    frame.save(root / "jacket-z.png")
    with pytest.raises(ValueError, match="jacket-z"):
        verify(root)
