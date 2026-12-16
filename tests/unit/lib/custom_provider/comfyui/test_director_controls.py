"""专用工作流的控制图从端点定义到实发请求始终与外观参考图分开。"""

import hashlib
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx2
import pytest
from PIL import Image

from arcreel_market_core.endpoint_definition import validate_definition
from lib.backends.image_backends.base import ImageGenerationRequest, ReferenceImage
from lib.custom_provider.comfyui.capabilities import comfyui_description
from lib.custom_provider.comfyui.comfyui_image_backend import ComfyuiImageBackend
from lib.custom_provider.comfyui.director_controls import freeze_director_controls
from lib.custom_provider.comfyui.failures import ComfyuiError
from lib.custom_provider.comfyui.import_shapes import route_import_payload
from lib.custom_provider.comfyui.inference import BindingState, infer_bindings
from lib.custom_provider.comfyui.request_builder import MediaInputs, build_workflow, workflow_sha256
from tests.factories import comfyui_endpoint_definition, image_bytes
from tests.http_capture import capture_http, only_request, request_json

BASE_URL = "https://comfy.test"
CONTROLS = ("control_depth", "control_pose", "control_masks")


def _definition(*keys: str) -> dict[str, Any]:
    definition = comfyui_endpoint_definition(media_type="image")
    workflow = definition["workflow"]
    bindings = definition["bindings"]
    workflow["9"] = {"class_type": "SaveImage", "inputs": {"images": ["8", 0]}}
    bindings["output"] = [{"node": "9", "class_type": "SaveImage"}]
    previous = "6"
    for i, key in enumerate(keys):
        loader, apply = str(20 + i), str(30 + i)
        workflow[loader] = {"class_type": "LoadImage", "inputs": {"image": "draft.png"}}
        workflow[apply] = {
            "class_type": "ControlNetApply",
            "inputs": {"conditioning": [previous, 0], "image": [loader, 0]},
        }
        bindings[key] = [{"node": loader, "input": "image", "class_type": "LoadImage"}]
        previous = apply
    workflow["3"]["inputs"]["positive"] = [previous, 0]
    return definition


def _backend(definition: dict[str, Any]) -> ComfyuiImageBackend:
    return ComfyuiImageBackend(
        provider_id="comfy-1", model="director", base_url=BASE_URL, api_key="", definition=definition, job_label="job"
    )


def _png(mode: str, size: tuple[int, int] = (2, 2)) -> bytes:
    buf = BytesIO()
    Image.new(mode, size).save(buf, format="PNG")
    return buf.getvalue()


def test_definition_import_preserves_explicit_controls_but_does_not_infer_them():
    definition = _definition(*CONTROLS)
    definition["workflow"]["20"]["_meta"] = {"title": "ARCREEL:control_depth"}
    _, imported = route_import_payload(definition, media_type="image")
    assert validate_definition(imported).valid
    inferred = infer_bindings(imported)
    assert [inferred.keys[key].selected_targets[0]["node"] for key in CONTROLS] == ["20", "21", "22"]
    assert not inferred.keys["reference_images"].selected_targets
    _, raw = route_import_payload(definition["workflow"], media_type="image")
    inferred_raw = infer_bindings(raw)
    assert all(not inferred_raw.keys[key].candidates for key in CONTROLS)


def test_reimport_never_offers_a_control_as_a_reference_even_if_its_output_is_disconnected():
    definition = _definition("control_depth")
    workflow = definition["workflow"]
    workflow["30"]["inputs"]["image1"] = workflow["30"]["inputs"].pop("image")
    workflow["3"]["inputs"]["positive"] = ["6", 0]
    result = infer_bindings(definition)
    assert not result.savable
    assert not result.keys["reference_images"].candidates


def test_reimport_does_not_redirect_a_lost_control_to_a_different_loader():
    definition = _definition("control_depth")
    workflow = definition["workflow"]
    workflow["40"] = workflow.pop("20")
    workflow["30"]["inputs"]["image"] = ["40", 0]
    result = infer_bindings(definition)
    assert result.keys["control_depth"].state == BindingState.NEEDS_CONFIRMATION
    assert not result.savable


def test_only_bound_controls_are_advertised_and_do_not_count_as_references():
    definition = _definition("control_depth", "control_pose")
    definition["bindings"]["control_masks"] = []
    endpoint = comfyui_description(definition, "image")
    assert endpoint.slots == {"text_to_image", "control_depth", "control_pose"}
    assert endpoint.limits["max_reference_images"] == 0
    mixed = comfyui_description(_definition(*CONTROLS, "reference_images"), "image")
    assert mixed.slots == {"image_to_image", "reference_images", *CONTROLS}
    assert mixed.limits["max_reference_images"] == 1


def test_freeze_pins_content_and_summary_by_semantic_key(tmp_path: Path):
    depth, pose = _png("L"), image_bytes(1)
    request = ImageGenerationRequest("scene", tmp_path / "out.png", control_depth=depth, control_pose=pose)
    definition = _definition("control_depth", "control_pose")
    frozen = freeze_director_controls(definition, request)
    request.control_depth = image_bytes(2)
    assert frozen.summary() == {
        key: {"sha256": hashlib.sha256(data).hexdigest(), "width": 2, "height": 2, "bytes": len(data)}
        for key, data in (("control_depth", depth), ("control_pose", pose))
    }
    assert freeze_director_controls(definition, request).summary() != frozen.summary()
    assert (
        freeze_director_controls(_definition(), ImageGenerationRequest("scene", tmp_path / "out.png")).summary() == {}
    )


def test_builder_uses_uploaded_names_and_never_falls_back_to_draft_files():
    definition = _definition("control_masks")
    with pytest.raises(ComfyuiError):
        build_workflow(definition, prompt="scene", aspect_ratio="1:1")
    media = MediaInputs(control_masks="input/partition.png")
    result = build_workflow(definition, prompt="scene", aspect_ratio="1:1", media=media)
    assert result.workflow["20"]["inputs"]["image"] == "input/partition.png"
    assert definition["workflow"]["20"]["inputs"]["image"] == "draft.png"
    assert result.workflow_sha256 == workflow_sha256(result.workflow)
    with pytest.raises(ComfyuiError):
        build_workflow(_definition(), prompt="scene", aspect_ratio="1:1", media=media)


def test_builder_rejects_a_partition_upload_reused_as_a_reference():
    definition = _definition("control_masks", "reference_images")
    media = MediaInputs(control_masks="input/partition.png", reference_images=("input/partition.png",))
    with pytest.raises(ComfyuiError):
        build_workflow(definition, prompt="scene", aspect_ratio="1:1", media=media)


@pytest.mark.parametrize("case", ["missing", "unsupported", "lost", "collision", "video", "empty"])
async def test_incompatible_request_fails_before_any_upload(tmp_path: Path, case: str):
    definition = _definition("control_depth", "reference_images")
    ref = tmp_path / "ref.png"
    ref.write_bytes(image_bytes(3))
    request = ImageGenerationRequest(
        "scene", tmp_path / "out.png", reference_images=[ReferenceImage(str(ref))], control_depth=image_bytes(4)
    )
    if case == "missing":
        request.control_depth = None
    elif case == "unsupported":
        request.control_pose = image_bytes()
    elif case == "lost":
        del definition["workflow"]["20"]
    elif case == "collision":
        definition["bindings"]["reference_images"] = definition["bindings"]["control_depth"]
    elif case == "video":
        definition["media_type"] = "video"
    else:
        definition["bindings"]["control_depth"] = []
    with capture_http() as router, pytest.raises(ComfyuiError):
        await _backend(definition).generate(request)
    assert not router.calls


@pytest.mark.parametrize(
    "invalid",
    [b"", b"not png", image_bytes()[:-18], image_bytes(fmt="JPEG"), _png("L"), _png("RGB", (2, 3))],
    ids=["empty", "not-png", "truncated", "jpeg", "grayscale", "size-mismatch"],
)
async def test_masks_must_be_one_decodable_rgb_png_at_the_same_size(tmp_path: Path, invalid: bytes):
    request = ImageGenerationRequest("scene", tmp_path / "out.png", control_pose=image_bytes(), control_masks=invalid)
    with capture_http() as router, pytest.raises(ComfyuiError) as exc:
        await _backend(_definition("control_pose", "control_masks")).generate(request)
    assert "control_masks" in exc.value.params["detail"]
    assert not router.calls


def test_masks_from_canvas_may_have_an_opaque_alpha_channel(tmp_path: Path):
    from lib.custom_provider.comfyui.director_controls import freeze_director_controls

    stream = BytesIO()
    Image.new("RGBA", (2, 2), (255, 0, 0, 255)).save(stream, "PNG")
    request = ImageGenerationRequest("scene", tmp_path / "out.png", control_masks=stream.getvalue())
    definition = _definition("control_masks")
    assert freeze_director_controls(definition, request).images[0].content == stream.getvalue()
    request.control_masks = _png("RGBA")
    with pytest.raises(ComfyuiError):
        freeze_director_controls(definition, request)


async def test_upload_sends_frozen_png_bytes_and_uses_server_names_per_key(tmp_path: Path):
    definition = _definition(*CONTROLS, "reference_images")
    backend = _backend(definition)
    assert await backend.reference_image_limit() == 1
    ref = tmp_path / "plain.png"
    ref.write_bytes(image_bytes(8))
    controls = {key: image_bytes(i) for i, key in enumerate(CONTROLS)}
    request = ImageGenerationRequest(
        "scene", tmp_path / "out.png", reference_images=[ReferenceImage(str(ref))], **controls
    )
    with capture_http() as router:

        def upload(req: httpx2.Request) -> httpx2.Response:
            request.control_masks = image_bytes(99)
            key = next(k for k in (*CONTROLS, "reference_images") if f"job-{k}".encode() in req.content)
            assert b"image/png" in req.content
            assert (controls[key] if key in controls else image_bytes(8)) in req.content
            if key in controls:
                assert hashlib.sha256(controls[key]).hexdigest().encode() in req.content
            return httpx2.Response(200, json={"subfolder": "stored", "name": f"{key}-renamed.png"})

        uploads = router.post(f"{BASE_URL}/upload/image").mock(side_effect=upload)
        submit = router.post(f"{BASE_URL}/prompt").respond(json={"prompt_id": "p1"})
        router.get(f"{BASE_URL}/history/p1").respond(
            json={
                "status": {"completed": True},
                "outputs": {"9": {"images": [{"filename": "out.png", "type": "output"}]}},
            }
        )
        router.get(f"{BASE_URL}/view").respond(content=image_bytes())
        await backend.generate(request)

    assert uploads.call_count == 4
    workflow = request_json(only_request(submit))["prompt"]
    for index, key in enumerate((*CONTROLS, "reference_images")):
        assert workflow[str(20 + index)]["inputs"]["image"] == f"stored/{key}-renamed.png"
