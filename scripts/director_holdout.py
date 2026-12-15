"""Offline A/C retest on unseen seeds. The development and Tela samples are not scored here."""

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image

from scripts import director_screen as screen
from scripts.director_costume import dress, ensemble, portraits, smooth_dress_depth, turn_middle
from scripts.director_evaluation import score_pairs
from scripts.director_shoulder import jacket, shoulder_graph

SEEDS = (13681, 53849, 97213)
COSTUME_SEEDS = (18743, 62473, 85781)
GAZE_SEEDS = (24617, 70391, 91827)


def _revision(*, costume: bool, gaze: bool) -> str:
    if costume and gaze:
        raise ValueError("一次复评只能选择一个版本")
    if gaze:
        return "gaze"
    return "costume" if costume else "base"


def samples(*, costume: bool = False, gaze: bool = False) -> list[dict]:
    revision = _revision(costume=costume, gaze=gaze)
    seeds = {"base": SEEDS, "costume": COSTUME_SEEDS, "gaze": GAZE_SEEDS}[revision]
    rows = screen.samples(seeds=seeds, arms="AC")
    if revision != "base":
        for row in rows:
            row["revision"] = revision
    return rows


def graphs(row: dict) -> list[dict]:
    if row["arm"] == "A":
        return [screen.comparison(row)]
    if row["case"] == "shoulder":
        return [shoulder_graph(row["seed"], gaze=True)]
    if row["case"] == "depth" and row.get("revision") == "gaze":
        return [turn_middle(row["seed"]), portraits(row["seed"])]
    if row["case"] == "depth" and row.get("revision") == "costume":
        return [ensemble(row["seed"], detail=True), portraits(row["seed"])]
    return screen.dedicated(row)


def evaluate(ratings: list[dict], key: dict[str, str], *, costume: bool = False, gaze: bool = False) -> dict:
    return score_pairs(ratings, key, samples(costume=costume, gaze=gaze), candidate="C")


def prepare(source: Path, root: Path, *, costume: bool = False, gaze: bool = False) -> None:
    screen.prepare_assets(source, root)
    with Image.open(root / "shoulder-ids.png") as ids, Image.open(root / "shoulder-z.png") as z:
        regions, depth = jacket(ids, z)
    regions.save(root / "jacket-ids.png")
    depth.save(root / "jacket-z.png")
    revision = _revision(costume=costume, gaze=gaze)
    if revision in ("costume", "gaze"):
        with Image.open(root / "depth-grounded-ids.png") as ids, Image.open(root / "depth-grounded-z.png") as z:
            regions, depth = dress(ids, z)
        regions.save(root / "dress-ids.png")
        depth.save(root / "dress-z.png")
        if revision == "gaze":
            smooth_dress_depth(regions, depth).save(root / "dress-smooth-z.png")
    rows = samples(costume=costume, gaze=gaze)
    for row in rows:
        screen.write_json(root / f"{row['id']}-api.json", graphs(row))
    screen.write_json(root / "samples.json", rows)
    screen.write_json(
        root / "frozen.json", {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.iterdir())}
    )


def verify(root: Path, *, costume: bool = False, gaze: bool = False) -> None:
    rows = samples(costume=costume, gaze=gaze)
    if json.loads((root / "samples.json").read_text(encoding="utf-8")) != rows:
        raise ValueError("复评版本或种子不匹配")
    frozen = json.loads((root / "frozen.json").read_text(encoding="utf-8"))
    required = {"samples.json", *(f"{row['id']}-api.json" for row in rows)}
    for row in rows:
        for graph in graphs(row):
            for node in graph.values():
                if node["class_type"] == "LoadImage":
                    name = node["inputs"]["image"].removeprefix(screen.PREFIX)
                    # Intermediate frames are created after the trial has been frozen.
                    if not name.endswith("-base.png"):
                        required.add(name)
    if missing := required.difference(frozen):
        raise ValueError(f"冻结清单缺少：{sorted(missing)}")
    for name, expected in frozen.items():
        if Path(name).name != name or hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"冻结后文件发生变化：{name}")
    for row in rows:
        if json.loads((root / f"{row['id']}-api.json").read_text(encoding="utf-8")) != graphs(row):
            raise ValueError(f"当前工作流与冻结版本不一致：{row['id']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "blind", "score"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--source", type=Path)
    trial = parser.add_mutually_exclusive_group()
    trial.add_argument("--costume", action="store_true", help="Use the separate dress and dual-portrait trial")
    trial.add_argument("--gaze", action="store_true", help="Use smoothed depth and the middle actor's facing prompt")
    args = parser.parse_args()
    folder = args.directory
    selected = {"costume": args.costume, "gaze": args.gaze}
    if args.action == "prepare":
        if not args.source:
            parser.error("prepare requires --source (director_probe output)")
        prepare(args.source, folder, **selected)
    else:
        verify(folder, **selected)
        if args.action == "blind":
            screen.anonymize(folder, rows=samples(**selected))
        else:
            entries = json.loads((folder / "review/ratings.json").read_text(encoding="utf-8"))
            mapping = json.loads((folder / "private-key.json").read_text(encoding="utf-8"))
            print(json.dumps(evaluate(entries, mapping, **selected), ensure_ascii=False, indent=2))
