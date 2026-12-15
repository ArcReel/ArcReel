"""P0 离线实验。只生成输入清单和盲评材料，不加载供应商配置、不调用模型。"""

import argparse
import hashlib
import json
import secrets
from collections import Counter
from pathlib import Path

from PIL import Image

from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestEntry, InMemoryArtifactManifestAdapter
from lib.artifacts.generation_input import ManifestInputObservation, storyboard_image_input
from lib.artifacts.visual_artifact_provenance import VisualReference
from lib.prompts.reference_image_numbering import (
    PREVIOUS_STORYBOARD_REFERENCE_DESCRIPTION,
    reference_image_label,
    require_reference_image_limit,
)

FIXTURE = Path(__file__).resolve().parents[1] / "tests/fixtures/director/cases.json"
CRITERIA = ("identity", "blocking", "pose", "clean")


def _baseline(spec, case, previous, limit, expected):
    actors = {k: spec["cast"][k] for k in case["actors"]}
    location = spec["location"]
    sheets = {a["name"]: {"character_sheet": f"{key}.png"} for key, a in actors.items()}
    project = {
        "content_mode": "drama",
        "style": spec["style"],
        "aspect_ratio": spec["aspect_ratio"],
        "characters": sheets,
        "scenes": {location: {"scene_sheet": "studio.png"}},
    }
    cast = "，".join(f"@[{a['name']}]是{a['look']}" for a in actors.values())
    for name in sheets:
        expected = expected.replace(name, f"@[{name}]")
    shot = {
        "scene_id": "E1S02",
        "characters_in_scene": list(sheets),
        "scenes": [location],
        "image_prompt": f"在@[{location}]内，{cast}。{case['scene']}{expected}",
    }
    registered = {ArtifactKey.asset_sheet("character", n): v["character_sheet"] for n, v in sheets.items()}
    registered[ArtifactKey.asset_sheet("scene", location)] = "studio.png"
    scenes = [shot]
    if previous:
        registered[ArtifactKey.episode_storyboard(1, "E1S01")] = "previous.png"
        scenes.insert(0, {"scene_id": "E1S01", "generated_assets": {"storyboard_image": "previous.png"}})
    manifest = InMemoryArtifactManifestAdapter(artifacts=set(registered.values()))
    for key, path in registered.items():
        manifest.put_entry(key, ArtifactManifestEntry(artifact_path=path, basis_digest="0" * 64))
    assembled = storyboard_image_input(
        project,
        {"content_mode": "drama", "scenes": scenes},
        episode=1,
        resource_id="E1S02",
        observation=ManifestInputObservation(FIXTURE.parent, manifest),
    )
    prompt = assembled.render(max_reference_images=limit, model=spec["model"]).prompt
    return prompt.rstrip(), [r.visual for r in assembled.references]


def build_requests(*, previous=False, limit=9, mirrored=False):
    """反转单独取每例的第一对中 B 组种子；上一镜仅供契约测试。"""
    spec = json.loads(FIXTURE.read_text())
    rows = []
    for case in spec["cases"]:
        expected = case["reverse" if mirrored else "expected"]
        prompt, refs = _baseline(spec, case, previous, limit, expected)
        names = {a["name"]: a["proxy"] for a in spec["cast"].values()}
        mapping = "，".join(
            f"{names[r.logical_id]}人偶对应{reference_image_label(i)}"
            for i, r in enumerate(refs)
            if r.logical_type == "character"
        )
        guided, avoid = prompt.rsplit("\nAvoid:", 1)
        if previous:
            guided = guided.replace(PREVIOUS_STORYBOARD_REFERENCE_DESCRIPTION, "只参考色调与连续性")
            guided += f"\n{reference_image_label(len(refs) - 1)}仅参考色调与连续性。"
        guided += (
            f"\n{reference_image_label(len(refs))}仅控制站位、姿势、视角和遮挡，{mapping}。忽略人偶颜色和几何材质。"
        )
        guided += "\n\nAvoid:" + avoid
        image = case["id"] + ("-reverse" if mirrored else "") + ".png"
        full = [*refs, VisualReference(path=Path(image), role="composition")]
        require_reference_image_limit(full, limit, model=spec["model"])
        for seed in spec["seeds"][:1] if mirrored else spec["seeds"]:
            rows.extend(
                {
                    "id": f"{case['id']}-{seed}-{arm}",
                    "case": case["id"],
                    "arm": arm,
                    "model": spec["model"],
                    "resolution": spec["resolution"],
                    "aspect_ratio": spec["aspect_ratio"],
                    "seed": seed,
                    "prompt": prompt if arm == "A" else guided,
                    "refs": [ref.path.name for ref in (refs if arm == "A" else full)],
                    "expected": expected,
                }
                for arm in (["R"] if mirrored else ["A", "B"])
            )
    return rows


def blind(rows, directory):
    """每个请求仅接受一张原始结果。去掉文件名和元数据后再分发。"""
    order = list(rows)
    secrets.SystemRandom().shuffle(order)
    ratings, key = [], {}
    output = directory / "review"
    if not all((directory / f"{row['id']}.png").is_file() for row in rows):
        raise ValueError("缺少结果，不能缩小分母；请保留失败记录并等待复核")
    output.mkdir()
    for row in order:
        code = secrets.token_hex(8)
        with Image.open(directory / f"{row['id']}.png") as source:
            clean = source.convert("RGB")
            clean.info.clear()
            clean.save(output / f"{code}.png")
        ratings.append({"code": code, "expected": row["expected"], **dict.fromkeys(CRITERIA), "reason": ""})
        key[code] = row["id"]
    return ratings, key


def score(ratings, key):
    return score_pairs(ratings, key, build_requests(), candidate="B")


def score_pairs(ratings, key, rows, *, candidate):
    """Use the same gate for each frozen three-shot, three-seed contrast."""
    requests = {r["id"]: r for r in rows}
    cases = {r["case"] for r in rows}
    seeds = {r["seed"] for r in rows}
    if (
        len(requests) != 18
        or len(rows) != 18
        or len(cases) != 3
        or len(seeds) != 3
        or candidate == "A"
        or {(r["case"], r["seed"], r["arm"]) for r in rows}
        != {(case, seed, arm) for case in cases for seed in seeds for arm in ("A", candidate)}
    ):
        raise ValueError("需要 18 张配对样本")
    if Counter(key.values()) != Counter(requests.keys()) or Counter(r["code"] for r in ratings) != Counter(key.keys()):
        raise ValueError("盲评编号须与全量 18 张一一对应")
    passed = {"A": Counter(), candidate: Counter()}
    identities = Counter({"A": 0, candidate: 0})
    for rating in ratings:
        if any(type(rating.get(field)) is not bool for field in CRITERIA):
            raise ValueError(f"{rating['code']} 缺少布尔评分")
        row = requests[key[rating["code"]]]
        ok = all(rating[field] for field in CRITERIA)
        if not ok and not rating.get("reason", "").strip():
            raise ValueError(f"{rating['code']} 需填写失败原因")
        identities[row["arm"]] += rating["identity"]
        passed[row["arm"]][row["case"]] += ok
    a, b = passed["A"].total(), passed[candidate].total()
    decision = "hold"
    if a >= 8:
        decision = "harder_cases"
    elif b >= 7 and min(passed[candidate].values()) >= 2 and b - a >= 2 and identities[candidate] >= identities["A"]:
        decision = "continue"
    return {"decision": decision, "passed": passed, "totals": {"A": a, candidate: b}, "identity": identities}


def _write(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "blind", "score"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    root = args.directory
    rows = build_requests()
    if args.action == "prepare":
        reverse = build_requests(mirrored=True)
        files = {}
        for name in sorted({ref for row in rows + reverse for ref in row["refs"]}):
            path = root / name
            with Image.open(path, formats=["PNG"]) as image:
                image.load()
                if name.startswith(("dialogue", "shoulder", "depth")) and image.size != (1024, 576):
                    raise ValueError(f"白模画幅错误: {name}")
            files[name] = {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size}
        _write(root / "requests.json", {"assets": files, "main": rows, "reverse": reverse})
        _write(
            root / "attempts.json",
            [
                {"id": row["id"], "attempt": 1, "status": "pending", "seconds": None, "cost": None, "error": None}
                for row in rows
            ],
        )
        print(f"{rows[0]['model']}：首轮 {len(rows)} 张；反转另计 {len(reverse)} 张。价格未知，未提交。")
    elif args.action == "blind":
        ratings, key = blind(rows, root)
        _write(root / "private-key.json", key)
        _write(root / "review/ratings.json", ratings)
    else:
        result = score(
            json.loads((root / "review/ratings.json").read_text()), json.loads((root / "private-key.json").read_text())
        )
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
