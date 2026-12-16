import json

import pytest
from PIL import Image, ImageDraw

from scripts.director_costume import ensemble, turn_middle
from scripts.director_evaluation import CRITERIA
from scripts.director_holdout import evaluate, graphs, prepare, samples, verify
from scripts.director_screen import PREFIX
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


def test_gaze_revision_keeps_every_actor_and_excludes_prior_seeds():
    rows = samples(gaze=True)
    assert not {r["seed"] for r in rows} & {r["seed"] for r in (*samples(), *samples(costume=True), *prior_samples())}
    for left, right in zip(rows[1::2], samples(costume=True)[1::2], strict=True):
        assert left["case"] == right["case"]
        stages = graphs(left)
        if left["case"] != "depth":
            assert stages == graphs({**right, "seed": left["seed"], "id": left["id"]})
            continue
        body, heads = stages
        reference = ensemble(left["seed"], detail=True)
        assert {k for k in reference if reference[k] != body[k]} == {"9", "35"}
        assert body["9"]["inputs"]["image"].endswith("dress-smooth-z.png")
        assert "红领带" in body["35"]["inputs"]["prompt"]
        assert {"55", "75"} <= body.keys()
        assert heads["21"]["inputs"]["image"].endswith(f"-{left['seed']}-base.png")
        assert sum(v["class_type"] == "KSampler" for v in heads.values()) == 2


def test_look_revision_drops_frontal_stance_on_new_seeds():
    rows = samples(look=True)
    earlier = (samples(), samples(costume=True), samples(gaze=True), prior_samples())
    assert not {row["seed"] for row in rows} & {row["seed"] for group in earlier for row in group}
    for row in rows:
        if row["arm"] != "C" or row["case"] == "dialogue":
            continue
        stage = graphs(row)[0]
        assert "正面站立" not in stage["35"]["inputs"]["prompt"]
        assert "看向画面左边" in stage["35"]["inputs"]["prompt"]
        if row["case"] == "depth":
            assert stage == turn_middle(row["seed"], frontal=False)


def test_face_revision_replaces_only_the_middle_depth_on_new_seeds():
    rows = samples(face=True)
    earlier = (samples(), samples(costume=True), samples(gaze=True), samples(look=True), prior_samples())
    assert not {row["seed"] for row in rows} & {row["seed"] for group in earlier for row in group}
    for row in rows:
        if row["arm"] != "C" or row["case"] != "depth":
            continue
        body = graphs(row)[0]
        plain = turn_middle(row["seed"], frontal=False)
        assert body["9"]["inputs"]["image"] == f"{PREFIX}gu-face-z.png"
        body["9"]["inputs"]["image"] = plain["9"]["inputs"]["image"]
        assert body == plain


def test_body_trial_only_replaces_the_two_depth_controls():
    rows = samples(body=True)
    earlier = [
        prior_samples(),
        samples(),
        samples(costume=True),
        samples(gaze=True),
        samples(look=True),
        samples(face=True),
    ]
    assert not {row["seed"] for row in rows} & {row["seed"] for group in earlier for row in group}
    with pytest.raises(ValueError, match="一个版本"):
        samples(body=True, face=True)
    for row in rows:
        expected = graphs({**row, "revision": "face"})
        if row["case"] == "depth" and row["arm"] == "C":
            expected[0]["9"]["inputs"]["image"] = f"{PREFIX}gu-body-z.png"
            expected[0]["19"]["inputs"]["image"] = f"{PREFIX}gu-body-ids.png"
        assert graphs(row) == expected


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
        evaluate(ratings, key, gaze=True)
    with pytest.raises(ValueError, match="18"):
        evaluate(ratings, key, look=True)
    with pytest.raises(ValueError, match="18"):
        evaluate(ratings, key, face=True)
    with pytest.raises(ValueError, match="18"):
        evaluate(ratings, key, body=True)
    with pytest.raises(ValueError, match="18"):
        evaluate(ratings, {**key, "0": prior_samples()[0]["id"]})


@pytest.mark.parametrize(
    ("revision", "control"),
    [
        ("base", "jacket-z.png"),
        ("costume", "dress-ids.png"),
        ("gaze", "dress-smooth-z.png"),
        ("look", "dress-smooth-z.png"),
        ("face", "gu-face-z.png"),
        ("body", "gu-body-ids.png"),
        ("body", "gu-body-z.png"),
    ],
)
def test_holdout_freeze_checks_materials_and_requires_every_input(tmp_path, revision, control):
    options = {} if revision == "base" else {revision: True}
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
            if revision == "face":
                ImageDraw.Draw(ids).rectangle((456, 204, 562, 501), fill="lime")
            if revision == "body":
                turned = ids.copy()
                ImageDraw.Draw(turned).rectangle((457, 204, 553, 501), fill="lime")
                turned.save(tmp_path / "depth-body-ids.png")
                turned.convert("L").save(tmp_path / "depth-body-z.png")
        ids.save(tmp_path / f"{name}-ids.png")
        ids.convert("L").save(tmp_path / f"{name}-z.png")
        frame.save(tmp_path / f"{name}.png")
    root = tmp_path / "screen"
    prepare(tmp_path, root, **options)
    verify(root, **options)
    with pytest.raises(ValueError, match="复评版本"):
        verify(root, costume=revision != "costume")
    manifest = root / "frozen.json"
    original = json.loads(manifest.read_text())
    manifest.write_text(json.dumps({k: v for k, v in original.items() if k != control}))
    with pytest.raises(ValueError, match="冻结清单缺少"):
        verify(root, **options)
    manifest.write_text(json.dumps(original))
    frame.save(root / control)
    with pytest.raises(ValueError, match="冻结后文件发生变化"):
        verify(root, **options)
