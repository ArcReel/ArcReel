"""Offline three-arm Qwen screen. No network calls or provider configuration."""

import argparse
import json
import shutil
from collections import Counter
from pathlib import Path

from PIL import Image

from scripts.director_closeup import closeup
from scripts.director_evaluation import FIXTURE, blind, score_pairs
from scripts.director_head import head_guide

PREFIX = "ArcReel-Director-P0-"
_SPEC = json.loads(FIXTURE.read_text(encoding="utf-8"))
_CASES = {case["id"]: case for case in _SPEC["cases"]}


def samples(*, seeds: tuple[int, ...] = tuple(_SPEC["seeds"]), arms: str = "ABC") -> list[dict]:
    return [
        {"id": f"{name}-{seed}-{arm}", "case": name, "expected": case["expected"], "seed": seed, "arm": arm}
        for name, case in _CASES.items()
        for seed in seeds
        for arm in arms
    ]


def _template(name: str) -> dict:
    return json.loads(FIXTURE.with_name(f"qwen-edit-{name}-api.json").read_text(encoding="utf-8"))


def comparison(row: dict) -> dict:
    """A and B share the first two image slots, positive text, checkpoint and sampler."""
    if row["arm"] not in ("A", "B"):
        raise ValueError("Use the dedicated workflow for C")
    template = _template("shoulder")
    graph = {str(i): template[str(i)] for i in (1, 2, 3, 4, 5, 6, 7, 11, 12, 14, 15, 17)}
    case = _CASES[row["case"]]
    actors = [_SPEC["cast"][name] for name in case["actors"]]
    cast = "；".join(f"{a['name']}：{a['look']}" for a in actors)
    prompt = (
        f"图1从左到右是{cast}。在图2的拱窗画室里画一幅电影分镜，仅有这{len(actors)}人，每人只出现一次。"
        f"{case['scene']}{case['expected']}保持人物原有外貌、服饰与画室场景，扁平矢量插画，单幅画面，无文字、无拼贴。"
    )
    graph["15"]["inputs"]["image"] = f"{PREFIX}cast-{len(actors)}.png"
    graph["15"]["_meta"]["title"] = "1 · Cast"
    graph["17"]["_meta"]["title"] = "2 · Studio"
    inputs = {"clip": ["4", 0], "vae": ["5", 0], "image1": ["15", 0], "image2": ["17", 0]}
    if row["arm"] == "B":
        layout = "depth-grounded" if row["case"] == "depth" else row["case"]
        graph["16"] = {"class_type": "LoadImage", "inputs": {"image": f"{PREFIX}{layout}.png"}}
        inputs["image3"] = ["16", 0]
        mapping = "，".join(f"{a['proxy']}人偶对应{a['name']}" for a in actors)
        prompt += f"\n图3白模仅控制站位、姿势、视角和遮挡，{mapping}。忽略人偶颜色和几何材质。"
    graph["6"]["inputs"] = {**inputs, "prompt": prompt}
    graph["7"]["inputs"]["conditioning"] = ["6", 0]
    graph["12"]["inputs"].update(seed=row["seed"], positive=["6", 0], negative=["7", 0])
    graph["13"] = {"class_type": "VAEDecode", "inputs": {"samples": ["12", 0], "vae": ["5", 0]}}
    graph["14"]["inputs"]["filename_prefix"] = "ArcReel/Director-P0/Screen"
    return graph


def dedicated(row: dict) -> list[dict]:
    """Reproduce the frozen regional workflows; only the three-actor shot needs a second pass."""
    if row["arm"] != "C":
        raise ValueError("Use comparison for A and B")
    case, seed = row["case"], row["seed"]
    graph = _template("grounded" if case == "depth" else "regions")
    if case == "dialogue":
        grounded = _template("grounded")
        for node in ("35", "55"):
            graph[node]["inputs"]["prompt"] = grounded[node]["inputs"]["prompt"]
        for node, suffix in (("9", "z"), ("19", "ids")):
            graph[node]["inputs"]["image"] = f"{PREFIX}dialogue-{suffix}.png"
    for node in graph.values():
        if node["class_type"] == "KSampler":
            node["inputs"]["seed"] = seed
    return [graph, closeup(seed=seed, reverse=False)] if case == "depth" else [graph]


def evaluate(ratings: list[dict], key: dict[str, str]) -> dict:
    """Compare B and C separately against the same A. Never combine the two denominators."""
    expected = [r["id"] for r in samples()]
    if Counter(key.values()) != Counter(expected) or Counter(r["code"] for r in ratings) != Counter(key.keys()):
        raise ValueError("盲评必须覆盖全部 27 个唯一编号")
    results = {}
    for arm in ("B", "C"):
        subset = {k: v for k, v in key.items() if v[-1] in ("A", arm)}
        results[arm] = score_pairs(
            [r for r in ratings if r["code"] in subset], subset, samples(arms="A" + arm), candidate=arm
        )
    return results


def write_json(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)


def anonymize(root: Path, *, rows: list[dict] | None = None) -> None:
    if rows is None:
        rows = samples()
    if json.loads((root / "samples.json").read_text(encoding="utf-8")) != rows:
        raise ValueError("试验清单与当前镜头或种子不一致")
    if (root / "private-key.json").exists():
        raise FileExistsError("已有盲评编号，不能再次抽签")
    for row in rows:
        path = root / f"{row['id']}.png"
        if not path.is_file():
            raise ValueError(f"缺少结果：{path.name}")
        with Image.open(path, formats=["PNG"]) as image:
            if image.size != (1024, 576):
                raise ValueError(f"{path.name} 须为 1024×576")
            image.verify()
    forms, private = blind(rows, root)
    write_json(root / "private-key.json", private)
    write_json(root / "review/ratings.json", forms)


def prepare_assets(source: Path, root: Path) -> None:
    root.mkdir(parents=True, exist_ok=False)
    for name in ("lin", "gu", "su", "studio", "dialogue", "shoulder", "depth-grounded"):
        shutil.copyfile(source / f"{name}.png", root / f"{name}.png")
    for case in ("dialogue", "shoulder", "depth-grounded"):
        for suffix in ("z", "ids"):
            file = f"{case}-{suffix}.png"
            shutil.copyfile(source / file, root / file)
    with Image.open(root / "depth-grounded-ids.png") as ids, Image.open(root / "depth-grounded-z.png") as depth:
        head_guide(ids, depth, facing=True, bun=True).save(root / "head-both.png")
    for name in ("dialogue", "depth"):
        actors = _CASES[name]["actors"]
        n = len(actors)
        sheet = Image.new("RGB", (640 * n, 800))
        for i, actor_id in enumerate(actors):
            with Image.open(root / f"{actor_id}.png") as actor:
                if actor.size != (640, 800):
                    raise ValueError("Unexpected cast portrait dimensions")
                sheet.paste(actor, (i * 640, 0))
        sheet.save(root / f"cast-{n}.png")


def prepare(source: Path, root: Path) -> None:
    prepare_assets(source, root)
    for row in samples():
        graphs = dedicated(row) if row["arm"] == "C" else [comparison(row)]
        write_json(root / f"{row['id']}-api.json", graphs)
    write_json(root / "samples.json", samples())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "blind", "score"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--source", type=Path)
    args = parser.parse_args()
    folder = args.directory
    if args.action == "prepare":
        if not args.source:
            parser.error("prepare requires --source (director_probe output)")
        prepare(args.source, folder)
    elif args.action == "blind":
        anonymize(folder)
    else:
        entries = json.loads((folder / "review/ratings.json").read_text(encoding="utf-8"))
        mapping = json.loads((folder / "private-key.json").read_text(encoding="utf-8"))
        print(json.dumps(evaluate(entries, mapping), ensure_ascii=False, indent=2))
