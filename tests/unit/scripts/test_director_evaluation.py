"""离线 P0 筛选：先锁住配对、输入顺序和决策边界。"""

from collections import Counter

import pytest
from PIL import Image

from lib.backends.image_errors import ImageCapabilityError
from scripts.director_evaluation import CRITERIA, blind, build_requests, score


def test_one_extra_numbered_reference_per_pair():
    requests = build_requests()
    assert len(requests) == 18
    assert len({r["id"] for r in requests}) == 18
    assert set(Counter((r["case"], r["seed"]) for r in requests).values()) == {2}
    for a, b in zip(requests[::2], requests[1::2], strict=True):
        assert a["arm"] == "A"
        assert b["arm"] == "B"
        for fixed in ("case", "model", "resolution", "seed", "aspect_ratio"):
            assert a[fixed] == b[fixed]
        assert b["refs"] == [*a["refs"], b["case"] + ".png"]
        body, avoid = a["prompt"].rsplit("\nAvoid:", 1)
        assert b["prompt"].startswith(body)
        assert b["prompt"].endswith("\nAvoid:" + avoid)
        assert f"图{len(b['refs'])}仅控制" in b["prompt"]
        assert "蓝色人偶对应图1" in b["prompt"]
        assert "橙色人偶对应图2" in b["prompt"]
        assert "@[" not in b["prompt"]
    assert len(build_requests(mirrored=True)) == 3


def test_previous_frame_moves_composition_and_counts_towards_limit():
    row = build_requests(previous=True)[1]
    assert row["refs"] == ["lin.png", "gu.png", "studio.png", "previous.png", "dialogue.png"]
    assert "图5仅控制" in row["prompt"]
    assert "图4仅参考色调" in row["prompt"]
    with pytest.raises(ImageCapabilityError):
        build_requests(previous=True, limit=4)


def test_blind_review_excludes_identifiers_and_retains_the_full_denominator(tmp_path):
    rows = build_requests()
    for row in rows:
        Image.new("RGB", (16, 9), "tan").save(tmp_path / (row["id"] + ".png"))
    ratings, key = blind(rows, tmp_path)
    assert len(set(key.values())) == len(ratings) == 18
    assert not any({"arm", "seed", "id", "refs"} & r.keys() for r in ratings)
    with pytest.raises(ValueError, match="布尔评分"):
        score(ratings, key)
    for row in ratings:
        row.update(dict.fromkeys(CRITERIA, True))
    assert score(ratings, key)["decision"] == "harder_cases"
    with pytest.raises(ValueError, match="一一对应"):
        score(ratings[:-1], key)
    with pytest.raises(ValueError, match="一一对应"):
        score([*ratings[:-1], ratings[0]], key)


@pytest.mark.parametrize(
    ("a", "b", "identity_loss", "decision"),
    [
        ((1, 2, 2), (2, 2, 3), False, "continue"),
        ((1, 2, 2), (2, 2, 3), True, "hold"),
        ((1, 1, 1), (3, 3, 1), False, "hold"),
        ((2, 2, 2), (2, 2, 3), False, "hold"),
        ((0, 0, 0), (2, 2, 2), False, "hold"),
    ],
)
def test_decision_requires_every_condition(a, b, identity_loss, decision):
    rows = build_requests()
    ratings = []
    cases = list(dict.fromkeys(r["case"] for r in rows))
    for i, row in enumerate(rows):
        target = (a if row["arm"] == "A" else b)[cases.index(row["case"])]
        ratings.append(
            {
                "code": str(i),
                "identity": not (identity_loss and i == 5),
                "blocking": i // 2 % 3 < target,
                "pose": True,
                "clean": True,
                "reason": "站位或身份错误",
            }
        )
    assert score(ratings, {str(i): r["id"] for i, r in enumerate(rows)})["decision"] == decision
