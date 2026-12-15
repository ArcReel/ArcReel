"""Contracts for the optional high-resolution portrait pass of the calibrated shot."""

import json

import pytest

from scripts.director_closeup import closeup, prepare


@pytest.mark.parametrize("reverse", [False, True])
def test_portrait_is_generated_in_isolation_and_pasted_at_original_scale(reverse):
    graph = closeup(seed=41959, reverse=reverse)
    sources = {key: n["inputs"]["image"] for key, n in graph.items() if n["class_type"] == "LoadImage"}
    suffix = "-reverse" if reverse else ""
    assert set(sources.values()) == {
        "ArcReel-Director-P0-su.png",
        f"ArcReel-Director-P0-depth-41959-base{suffix}.png",
        f"ArcReel-Director-P0-head-both{suffix}.png",
    }
    output = {
        n["inputs"]["filename_prefix"].split("/")[-1]: n["inputs"]["images"][0]
        for n in graph.values()
        if n["class_type"] == "SaveImage"
    }

    def upstream(key):
        yield key
        for edge in graph[key]["inputs"].values():
            if isinstance(edge, list):
                yield from upstream(edge[0])

    portrait = set(upstream(output["Portrait"]))
    assert not any("-base" in sources.get(k, "") for k in portrait)
    assert {sources[k] for k in portrait if k in sources} == {p for p in sources.values() if "-base" not in p}
    frame = output["Closeup"]
    assert output["Portrait"] in set(upstream(frame))
    paste = graph[frame]["inputs"]
    assert "-base" in sources[paste["destination"][0]]
    assert paste["x"] == (243 if reverse else 701)
    assert not paste["resize_source"]
    for key in ("source", "mask"):
        crops = [
            graph[k]["inputs"]
            for k in set(upstream(paste[key][0]))
            if graph[k]["class_type"] in ("CropMask", "ImageCrop")
        ]
        assert any(c["width"] == 80 and c["height"] + paste["y"] == 251 for c in crops)


def test_export_only_changes_control_strength_within_each_case(tmp_path):
    target = tmp_path / "shots"
    prepare(target)
    for case in ("41959", "27183", "80933", "41959-reverse"):
        samples = []
        for mode, strength in (("off", 0), ("soft", 0.35), ("on", 0.65)):
            path = target / f"closeup-{case}-{mode}-api.json"
            graph = json.loads(path.read_text(encoding="utf-8"))
            control = next(n for n in graph.values() if n["class_type"] == "ControlNetApplyAdvanced")
            assert control["inputs"].pop("strength") == strength
            sampler = next(n for n in graph.values() if n["class_type"] == "KSampler")
            assert sampler["inputs"]["seed"] == int(case.split("-")[0])
            samples.append(graph)
        assert samples[0] == samples[1] == samples[2]
    with pytest.raises(FileExistsError):
        prepare(target)
