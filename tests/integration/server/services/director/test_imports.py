"""导演台环境素材：解码预算、项目归属、离线重开。"""

import asyncio
import hashlib
import json
import struct
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image
from pydantic import ValidationError

from lib.director.environment import DirectorEnvironment
from lib.director.imports import MAX_BYTES, MAX_NODES, preflight
from lib.infra.api_errors import ApiError, ConflictError
from lib.material.project_media import get_unversioned_media_locator
from lib.project.file_view import move_file_to_trash
from lib.project.reference_index import FileRole, ReferenceIndex
from server.services.director import imports
from server.services.director.scenes import Shot, read_state
from server.services.project.project_archive import ProjectArchiveService
from tests.integration.server.routers.episodes.test_director import SCENE, URL, director_client, draft, make_project

pytestmark = pytest.mark.usefixtures("bound_db_factory")
SHOT = Shot("demo", 1, "E1S01")


def image(size=(16, 8), fmt="PNG"):
    out = BytesIO()
    Image.new("RGB", size, "navy").save(out, fmt)
    return out.getvalue()


def glb(*, texture=None, positions=None, indices=None, **fields):
    binary = struct.pack("<9f", *(positions or [0, 0, 0, 1, 0, 0, 0, 1, 0]))
    doc = {
        "asset": {"version": "2.0"},
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "bufferViews": [{"buffer": 0, "byteLength": 36}],
        "accessors": [
            {"componentType": 5126, "type": "VEC3", "count": 3, "bufferView": 0, "min": [0, 0, 0], "max": [1, 1, 0]}
        ],
    }
    if texture:
        doc["images"] = [{"bufferView": 1, "mimeType": "image/png"}]
        doc["bufferViews"].append({"buffer": 0, "byteOffset": 36, "byteLength": len(texture)})
        binary += texture
    if indices:
        doc["meshes"][0]["primitives"][0]["indices"] = 1
        doc["accessors"].append({"componentType": 5121, "type": "SCALAR", "count": len(indices), "bufferView": 1})
        doc["bufferViews"].append({"buffer": 0, "byteOffset": 36, "byteLength": len(indices)})
        binary += indices
    doc["buffers"] = [{"byteLength": len(binary)}]
    header = json.dumps(doc | fields).encode()
    header += b" " * (-len(header) % 4)
    binary += b"\x00" * (-len(binary) % 4)
    return (
        struct.pack("<4sIII4s", b"glTF", 2, 28 + len(header) + len(binary), len(header), b"JSON")
        + header
        + struct.pack("<I4s", len(binary), b"BIN\x00")
        + binary
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"buffers": [{"uri": "external.bin", "byteLength": 36}]},
        {"images": [{"uri": "https://example.invalid/img.png"}]},
        {"images": [{"uri": "data:image/png;base64,AAAA"}]},
        {"extensionsUsed": ["KHR_draco_mesh_compression"]},
        {"nodes": [{"mesh": 0, "children": [0]}]},
        {"nodes": [{"mesh": 0}] * (MAX_NODES + 1)},
        {"accessors": [{"componentType": 5126, "type": "VEC3", "count": 6, "bufferView": 0}]},
        {"bufferViews": [{"buffer": 0, "byteLength": 36, "byteOffset": -4}]},
        {"positions": [float("nan")] * 9},
        {"indices": b"\0\1\3"},
        {"accessors": [{"componentType": 5126, "type": "VEC3", "count": 3, "bufferView": 0, "min": [float("nan")]}]},
        {"nodes": [{"mesh": 0, "rotation": [0, 0, 0, 0]}]},
        {"meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 0}]}]},
        {"texture": image((4097, 1))},
        {"texture": image()[:38]},
    ],
)
def test_reject_external_or_malformed_glb(fields):
    with pytest.raises(ApiError) as error:
        preflight(glb(**fields))
    assert error.value.status_code in (413, 422)


def test_image_and_file_budgets():
    assert preflight(glb(texture=image())).endswith(".glb")
    assert preflight(image(fmt="JPEG")).endswith(".jpg")
    for payload in (image((20, 20)), image()[:-25], glb()[:-4], b"{}"):
        with pytest.raises(ApiError):
            preflight(payload)
    for payload in (b"x" * (MAX_BYTES + 1), image((8194, 4097))):
        with pytest.raises(ApiError) as error:
            preflight(payload)
        assert error.value.status_code == 413


def test_reused_mesh_counts_toward_render_budget():
    indices = b"\0\1\2" * 125_001
    assert preflight(glb(indices=indices)).endswith(".glb")
    with pytest.raises(ApiError) as error:
        preflight(glb(indices=indices, nodes=[{"mesh": 0}, {"mesh": 0}], scenes=[{"nodes": [0, 1]}]))
    assert error.value.status_code == 413


def test_archived_imports_require_valid_contents_and_local_ownership(tmp_path: Path):
    from lib.director.imports import iter_archived_imports, validate_environment_files

    directory = tmp_path / "director/imports"
    directory.mkdir(parents=True)
    model = preflight(glb())
    (directory / model).write_bytes(glb())
    (directory / preflight(image())).write_bytes(image((12, 6)))
    invalid = glb(images=[{"uri": "external.jpg"}])
    (directory / (hashlib.sha256(invalid).hexdigest() + ".glb")).write_bytes(invalid)
    assert list(iter_archived_imports(tmp_path)) == [(f"director/imports/{model}", directory / model)]
    validate_environment_files(tmp_path, DirectorEnvironment(model=model))
    for env in (DirectorEnvironment(panorama=preflight(image())), DirectorEnvironment(model="0" * 64 + ".glb")):
        with pytest.raises(ApiError):
            validate_environment_files(tmp_path, env)


@pytest.mark.parametrize(
    "value",
    [
        {"model": "https://example.invalid/mesh.glb"},
        {"panorama": "a" * 64 + ".glb"},
        {"scale": 0},
        {"light": float("nan")},
        {"crowd": {"rows": 2000}},
        {"crowd": {"columns": True}},
    ],
)
def test_environment_is_bounded_and_never_contains_paths(value):
    with pytest.raises(ValidationError):
        DirectorEnvironment.model_validate(value)


async def test_project_scope_and_scene_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, _):
        await asyncio.to_thread(make_project, pm, "other")
        root = pm.get_project_path("demo")
        (root / "scenes").mkdir(exist_ok=True)
        (root / "scenes/sky.png").write_bytes(image())
        await asyncio.to_thread(
            pm.update_project, "demo", lambda p: p.update(scenes={"天空": {"scene_sheet": "scenes/sky.png"}})
        )
        catalog = await asyncio.to_thread(imports.catalog, SHOT)
        assert catalog.scenes == ["天空"]
        with pytest.raises(ApiError):
            await imports.publish(SHOT, "stale", data=glb())
        with pytest.raises(ApiError):
            await imports.publish(SHOT, catalog.binding_token, scene="../scenes/sky.png")
        file = await imports.publish(SHOT, catalog.binding_token, scene="天空")
        assert file == hashlib.sha256(image()).hexdigest() + ".png"
        assert get_unversioned_media_locator(root, f"director/imports/{file}").digest == file[:64]
        assert (await asyncio.to_thread(imports.catalog, SHOT)).files == [file]
        other = Shot("other", 1, "E1S01")
        with pytest.raises(ApiError):
            await imports.read(other, file)
        (root / f"director/imports/{file}").write_bytes(image((24, 12)))
        with pytest.raises(ApiError):
            await imports.read(SHOT, file)
        monkeypatch.setenv("ARCREEL_DIRECTOR_ENABLED", "0")
        with pytest.raises(ApiError) as error:
            await imports.publish(SHOT, catalog.binding_token, data=glb())
        assert error.value.status_code == 403


async def test_shared_imports_survive_unreferenced_file_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, _):
        root = pm.get_project_path("demo")
        token = (await asyncio.to_thread(imports.catalog, SHOT)).binding_token
        for data in (glb(), image(), image(fmt="JPEG")):
            name = await imports.publish(SHOT, token, data=data)
            relative = f"director/imports/{name}"
            index = await asyncio.to_thread(ReferenceIndex.build, root)
            assert index.role_of(relative) == FileRole.REFERENCED
            with pytest.raises(ConflictError, match="file_view_delete_not_allowed"):
                await asyncio.to_thread(move_file_to_trash, root, relative)
            assert await imports.read(SHOT, name) == data

        stray = "director/imports/unused.png"
        (root / stray).write_bytes(image())
        await asyncio.to_thread(move_file_to_trash, root, stray)
        assert not (root / stray).exists()


async def test_draft_and_camera_recheck_local_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        state = (await client.get(URL)).json()
        file = preflight(glb())
        payload = draft(state, SCENE | {"environment": {"model": file}})
        assert (await client.put(URL + "/draft", json=payload)).status_code == 409
        await imports.publish(SHOT, state["binding_token"], data=glb())
        saved = await client.put(URL + "/draft", json=payload)
        assert saved.status_code == 200
        (pm.get_project_path("demo") / "director/imports" / file).unlink()
        request = {
            "expected_revision": saved.json()["revision"],
            "binding_token": state["binding_token"],
            "camera_id": SCENE["active_camera_id"],
        }
        assert (await client.post(URL + "/preview", json=request)).status_code == 409
        assert (await client.get(URL)).json() == saved.json()


@pytest.mark.parametrize("scope", ["full", "current"])
async def test_upload_archive_offline_reopen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str):
    async with director_client(tmp_path, monkeypatch) as (pm, client):
        # 共用分镜夹具声明了已有分镜图。真实归档会核对该文件。
        existing = pm.get_project_path("demo") / "storyboards/scene_E1S01.png"
        existing.parent.mkdir(exist_ok=True)
        existing.write_bytes(image((16, 9)))
        endpoint = URL + "/imports"
        catalog = await client.get(endpoint)
        assert catalog.status_code == 200, catalog.text
        token = catalog.json()["binding_token"]
        files = {}
        for name, data in (("sky.png", image()), ("set.glb", glb())):
            response = await client.post(endpoint, data={"binding_token": token}, files={"file": (name, data)})
            assert response.status_code == 200, response.text
            file = response.json()["file"]
            files[file] = data
            fetched = await client.get(f"{endpoint}/{file}")
            assert fetched.content == data
            assert fetched.headers["cache-control"] == "private, no-store"
        panorama, model = files
        env = {"model": model, "panorama": panorama, "scale": 2.5, "light": 1.2, "rotation": 90, "brightness": 0.8}
        state = (await client.get(URL)).json()
        saved = await client.put(URL + "/draft", json=draft(state, SCENE | {"environment": env}))
        assert saved.status_code == 200, saved.text
        service = ProjectArchiveService(pm)
        archive, _ = await asyncio.to_thread(service.export_project, "demo", scope=scope)
        try:
            result = await asyncio.to_thread(
                service.import_project_archive, archive, conflict_policy="rename", confirm_report=True
            )
        finally:
            archive.unlink()
        target = Shot(result.project_name, 1, "E1S01")
        restored = await asyncio.to_thread(read_state, target)
        assert restored.scene.environment == DirectorEnvironment.model_validate(env)
        assert restored.scene_digest == saved.json()["scene_digest"]
        assert (await asyncio.to_thread(imports.catalog, target)).files == sorted(files)
        for file, payload in files.items():
            assert await imports.read(target, file) == payload
            locator = get_unversioned_media_locator(
                pm.get_project_path(result.project_name), f"director/imports/{file}"
            )
            assert locator
            assert locator.digest == hashlib.sha256(payload).hexdigest()
