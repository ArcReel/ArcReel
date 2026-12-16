"""Offline A/C retest on unseen seeds. The development and Tela samples are not scored here."""

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image

from scripts import director_screen as screen
from scripts.director_costume import dress, ensemble, portraits, smooth_dress_depth, turn_middle
from scripts.director_evaluation import score_pairs
from scripts.director_head import turn_gu_face
from scripts.director_shoulder import jacket, shoulder_graph

SEEDS = (13681, 53849, 97213)
COSTUME_SEEDS = (18743, 62473, 85781)
GAZE_SEEDS = (24617, 70391, 91827)
LOOK_SEEDS = (31429, 58207, 76043)
FACE_SEEDS = (40817, 66521, 89347)
BODY_SEEDS = (15401, 48313, 83719)
TRIALS = {
    "base": SEEDS,
    "costume": COSTUME_SEEDS,
    "gaze": GAZE_SEEDS,
    "look": LOOK_SEEDS,
    "face": FACE_SEEDS,
    "body": BODY_SEEDS,
}


def _revision(**options: bool) -> str:
    if unknown := options.keys() - TRIALS.keys():
        raise ValueError(f"未知复评版本：{sorted(unknown)}")
    selected = [name for name, flag in options.items() if flag]
    if len(selected) > 1:
        raise ValueError("一次复评只能选择一个版本")
    return selected[0] if selected else "base"


def samples(**options: bool) -> list[dict]:
    revision = _revision(**options)
    rows = screen.samples(seeds=TRIALS[revision], arms="AC")
    if revision != "base":
        for row in rows:
            row["revision"] = revision
    return rows


def graphs(row: dict) -> list[dict]:
    if row["arm"] == "A":
        return [screen.comparison(row)]
    revision = row.get("revision", "base")
    frontal = revision in ("base", "costume", "gaze")
    if row["case"] == "shoulder":
        return [shoulder_graph(row["seed"], gaze=True, frontal=frontal)]
    if row["case"] != "depth" or revision == "base":
        return screen.dedicated(row)
    seed = row["seed"]
    body = ensemble(seed, detail=True) if revision == "costume" else turn_middle(seed, frontal=frontal)
    if revision in ("face", "body"):
        body["9"]["inputs"]["image"] = f"{screen.PREFIX}gu-{revision}-z.png"
    if revision == "body":
        body["19"]["inputs"]["image"] = f"{screen.PREFIX}gu-body-ids.png"
    return [body, portraits(seed)]


def evaluate(ratings: list[dict], key: dict[str, str], **options: bool) -> dict:
    return score_pairs(ratings, key, samples(**options), candidate="C")


def prepare(source: Path, root: Path, **options: bool) -> None:
    revision = _revision(**options)
    screen.prepare_assets(source, root)
    with Image.open(root / "shoulder-ids.png") as ids, Image.open(root / "shoulder-z.png") as z:
        regions, depth = jacket(ids, z)
    regions.save(root / "jacket-ids.png")
    depth.save(root / "jacket-z.png")
    if revision != "base":
        shot = source / "depth-body" if revision == "body" else root / "depth-grounded"
        with Image.open(f"{shot}-ids.png") as ids, Image.open(f"{shot}-z.png") as z:
            regions, depth = dress(ids, z)
        if revision == "body":
            if regions.getchannel("G").getbbox() != (457, 204, 554, 502):
                raise ValueError("顾辰全身朝向与复评机位不符")
            regions.save(root / "gu-body-ids.png")
        else:
            regions.save(root / "dress-ids.png")
            depth.save(root / "dress-z.png")
        if revision != "costume":
            smoothed = smooth_dress_depth(regions, depth)
            if revision != "body":
                smoothed.save(root / "dress-smooth-z.png")
            if revision in ("face", "body"):
                turn_gu_face(regions, smoothed).save(root / f"gu-{revision}-z.png")
    rows = samples(**options)
    for row in rows:
        screen.write_json(root / f"{row['id']}-api.json", graphs(row))
    screen.write_json(root / "samples.json", rows)
    screen.write_json(
        root / "frozen.json", {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.iterdir())}
    )


def verify(root: Path, **options: bool) -> None:
    rows = samples(**options)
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
    trial.add_argument("--look", action="store_true", help="Drop the frontal-stance instruction from the gaze prompt")
    trial.add_argument("--face", action="store_true", help="Turn the middle actor's depth toward screen-left")
    trial.add_argument("--body", action="store_true", help="Aim the middle actor's full body at the foreground actor")
    args = parser.parse_args()
    folder = args.directory
    selected = {name: getattr(args, name) for name in TRIALS if name != "base"}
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
