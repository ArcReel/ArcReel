from arcreel_market_core.endpoint_definition import validate_definition
from lib.custom_provider.comfyui.inference import infer_bindings
from lib.custom_provider.comfyui.request_builder import MediaInputs, build_workflow
from scripts.director_endpoint import dialogue_endpoint
from scripts.director_screen import dedicated


def test_bound_dialogue_reproduces_the_regional_graph_without_stealing_reference_slots():
    endpoint = dialogue_endpoint()
    assert validate_definition(endpoint).valid
    assert infer_bindings(endpoint).savable
    (original,) = dedicated({"arm": "C", "case": "dialogue", "seed": 15401})
    built = build_workflow(
        endpoint,
        prompt=original["35"]["inputs"]["prompt"],
        aspect_ratio="16:9",
        seed=15401,
        media=MediaInputs(
            reference_images=("foreground.png", "speaker.png", "studio.png"),
            control_depth="depth.png",
            control_masks="partition.png",
        ),
    )
    for node, file in zip(
        ("15", "16", "17", "9", "19"), ("foreground", "speaker", "studio", "depth", "partition"), strict=True
    ):
        original[node]["inputs"]["image"] = f"{file}.png"
    assert built.workflow == original
