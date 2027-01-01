"""All generation channels validate local images before any provider write."""

import ast
from pathlib import Path

import pytest
from PIL import Image

from arcreel_market_core.video_backend_contract import VideoCapabilityError
from lib.backends.backend_runtime import read_reference_images, read_video_image_slots
from lib.backends.image_errors import ImageCapabilityError


def test_reads_real_image_bytes_and_reports_every_unreadable_slot(tmp_path):
    good = tmp_path / "valid.png"
    Image.new("RGB", (2, 2)).save(good)
    bad = tmp_path / "corrupt.png"
    bad.write_bytes(good.read_bytes()[:24])
    assert read_reference_images([good], "m")[0].multipart() == (good.name, good.read_bytes(), "image/png")
    with pytest.raises(ImageCapabilityError) as error:
        read_reference_images([good, bad, "", tmp_path / "gone", tmp_path], "m")
    assert error.value.code == "image_reference_images_unreadable"
    assert error.value.params["names"] == f"corrupt.png, #3, gone, {tmp_path.name}"


@pytest.mark.parametrize(
    ("start", "end", "code"),
    [
        (True, True, "video_start_image_unreadable"),
        (False, True, "video_end_image_unreadable"),
        (False, False, "video_reference_images_unreadable"),
    ],
)
def test_frame_slots_preserve_the_first_failure_code_and_list_all_names(tmp_path, start, end, code):
    first = tmp_path / "start.png" if start else None
    last = tmp_path / "end.png" if end else None
    with pytest.raises(VideoCapabilityError) as error:
        read_video_image_slots(first, last, [tmp_path / "ref.png"], "m")
    assert error.value.code == code
    names = ", ".join(path.name for path in [first, last, tmp_path / "ref.png"] if path)
    assert error.value.params.get("name", error.value.params.get("names")) == names


def _direct_reads(tree: ast.AST) -> set[str]:
    """Explicitly audit raw file access and legacy encoders, including imported aliases."""
    aliases = {
        alias.asname or alias.name: alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    reads = set()
    for function in ast.walk(tree):
        if not isinstance(function, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        for call in ast.walk(function):
            if not isinstance(call, ast.Call):
                continue
            target = ast.unparse(call.func)
            name = target.rsplit(".", 1)[-1]
            name = aliases.get(name, name)
            if name in {
                "open",
                "read_bytes",
                "file_to_data_uri",
                "image_to_base64",
                "image_to_base64_data_uri",
                "image_to_data_uri",
            }:
                reads.add(f"{function.name}: {ast.unparse(call)}")
    return reads


@pytest.mark.parametrize(
    "body",
    [
        "open(path)",
        "path.open('rb')",
        "path.read_bytes()",
        "Image.open(path)",
        "image_to_base64_data_uri(path)",
        "legacy(path)",
    ],
)
def test_direct_read_guard_catches_file_and_legacy_encoder_forms(body):
    tree = ast.parse(
        f"from lib.backends.data_uri import image_to_data_uri as legacy\ndef assemble(path):\n    return {body}"
    )
    assert _direct_reads(tree)


def test_generation_channels_read_reference_images_through_the_shared_boundary():
    root = Path(__file__).resolve().parents[4] / "lib"
    paths = [*root.glob("backends/image_backends/*.py"), *root.glob("backends/video_backends/*.py")]
    required = {}
    for path in paths:
        tree = ast.parse(path.read_text())
        if path.name != "base.py" and any(
            isinstance(node, ast.AsyncFunctionDef) and node.name == "generate" for node in ast.walk(tree)
        ):
            readers = (
                {"read_reference_images", "reference_values", "image_url_parts"}
                if path.parent.name == "image_backends"
                else {"read_video_images", "read_video_image_slots"}
            )
            required[path] = {
                alias.asname or alias.name
                for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom)
                and node.module in {"lib.backends.backend_runtime", "lib.backends.image_backends.references"}
                for alias in node.names
                if alias.name in readers
            }
    required[root / "backends/image_backends/references.py"] = {"read_reference_images", "reference_values"}
    required[root / "custom_provider/declarative_backend.py"] = {"prepare_declarative_inputs"}
    required[root / "custom_provider/declarative_image_inputs.py"] = {"read_reference_images", "read_video_image_slots"}
    required[root / "custom_provider/comfyui/comfyui_backend.py"] = {"read_video_images"}
    required[root / "custom_provider/comfyui/comfyui_image_backend.py"] = {"read_reference_images"}
    # Files below also read credentials, outputs or audio. An additional path to the filesystem must be reviewed.
    non_reference_reads = {
        "backends/video_backends/gemini.py": {
            "_download_video: open(target, 'wb')",
            "write: open(target, 'wb')",
            "_fetch_uri: open(target, 'wb')",
        },
        "backends/video_backends/openai.py": {
            "_download_content: partial.open('xb')",
            "open_partial: partial.open('xb')",
        },
        "backends/image_backends/openrouter.py": {"_ensure_png: output_path.read_bytes()"},
        "backends/video_backends/dashscope.py": {"_read_reference_audio_or_none: file_to_data_uri(path, mime)"},
        "custom_provider/declarative_image_inputs.py": {"_audio_assets: path.read_bytes()"},
    }
    for path, readers in required.items():
        tree = ast.parse(path.read_text())
        calls = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                target = node.args[0] if ast.unparse(node.func) == "asyncio.to_thread" and node.args else node.func
                if isinstance(target, ast.Name):
                    calls.add(target.id)
        assert readers, f"{path} must import a shared reference image reader"
        assert readers <= calls, f"{path} must call the shared reference image reader: {readers - calls}"
        assert _direct_reads(tree) == non_reference_reads.get(str(path.relative_to(root)), set()), path
