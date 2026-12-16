"""Export the fixed 1024×576 Qwen Edit dialogue probe. No network or provider configuration."""

import argparse
from pathlib import Path

from arcreel_market_core.endpoint_definition import validate_definition
from scripts.director_screen import dedicated, write_json


def dialogue_endpoint() -> dict:
    """The foreground branch keeps its own prompt. Only the speaker takes the supplied text."""
    (graph,) = dedicated({"arm": "C", "case": "dialogue", "seed": 15401})

    def target(node: str, field: str) -> dict:
        return {"node": node, "input": field, "class_type": graph[node]["class_type"]}

    return {
        "kind": "comfyui",
        "schema_version": "1.0.0",
        "meta": {"name": "Director Qwen Edit 2509 · fixed dialogue probe", "author": "ArcReel", "version": "0.1.0"},
        "media_type": "image",
        "workflow": graph,
        "bindings": {
            "prompt": [target("35", "prompt")],
            "reference_images": [target(node, "image") for node in ("15", "16", "17")],
            "control_depth": [target("9", "image")],
            "control_masks": [target("19", "image")],
            "seed": [{**target(node, "seed"), "policy": "random"} for node in ("38", "58")],
            "output": [{"node": "14", "class_type": "SaveImage"}],
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    definition = dialogue_endpoint()
    diagnostics = validate_definition(definition)
    if not diagnostics.valid:
        parser.error(str(diagnostics.errors))
    write_json(args.output, definition)
