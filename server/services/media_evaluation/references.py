"""Resolve only the image bytes named by the committed generation evidence."""

import io
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from PIL import Image

from lib.artifacts.version_manager import VERSION_CONTENT_DIGEST, VersionManager
from lib.infra.content_digest import digest_stream
from lib.infra.json_io import load_json_or_none
from lib.infra.path_safety import try_safe_join
from lib.material.materials import read_index
from lib.material.work_files import material_file_digest
from lib.project.asset_derivatives import (
    DERIVATIVE_SOURCE_ROLE,
    derivative_asset_type_for_task,
    derivative_resource_type,
)
from lib.project.asset_types import ASSET_SPECS
from lib.project.asset_views import AssetViewTarget
from lib.project.resource_paths import resource_relative_path
from lib.prompts.reference_image_numbering import reference_image_label
from lib.references.reference_catalog import ReferenceCatalog, build_reference_catalog

_PRIORITY = {"character": 0, "character_derivative": 0, "product": 1, "prop": 2, "scene": 3, "scene_derivative": 3}
_ROLES = {
    "edit_source": "edit_source",
    DERIVATIVE_SOURCE_ROLE: "base",
    "storyboard": "start_frame",
    "end_frame": "end_frame",
}


def jpeg(source: Path | io.BytesIO, size: int = 768) -> bytes:
    with Image.open(source) as image:
        image.thumbnail((size, size))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=82 if size == 320 else 85)
        return buffer.getvalue()


def _asset_paths(catalog: ReferenceCatalog, asset_type: str, name: str | None, role: str) -> Iterator[str]:
    asset_type = derivative_asset_type_for_task(asset_type) or asset_type
    if asset_type not in ASSET_SPECS:
        return
    for key in (name,) if name else catalog.reference_names(asset_type):
        entry = catalog.lookup(asset_type, key)
        if not entry or not isinstance(entry.asset, dict):
            continue
        fields = entry.spec.original_image_fields if role == "source" else (entry.spec.sheet_field,)
        for field in fields:
            value = entry.asset.get(field)
            if isinstance(value, str):
                yield value
            elif isinstance(value, list):
                yield from value


def _paths(
    vm: VersionManager, kind: str, resource_id: str, ref: dict[str, Any], catalog: ReferenceCatalog
) -> Iterator[str]:
    identity = ref.get("logical_identity") or {}
    asset_type, name = identity.get("type", ""), identity.get("id")
    role = ref["role"]
    if role == "storyboard":
        kind = "storyboards"
    elif role == "end_frame":
        kind = "end_frames"
    elif role != "edit_source":
        if asset_type == "material":
            yield from (item.relative_path for item in read_index(vm.project_path) if item.id == name)
            return
        spec = ASSET_SPECS.get(derivative_asset_type_for_task(asset_type) or asset_type)
        if not name or not spec or ("/" in name and not spec.supports_derivatives):
            return
        resource_id = name
        yield from _asset_paths(catalog, asset_type, name, "source" if ref.get("kind") == "original" else role)
        kind = spec.bucket_key if "/" not in name else derivative_resource_type(spec.asset_type)
    yield resource_relative_path(kind, resource_id)
    for row in reversed(vm.get_versions(kind, resource_id)["versions"]):
        if row.get(VERSION_CONTENT_DIGEST) in (None, ref["sha256"]):
            yield row["file"]


def _thumbnail(root: Path, paths: Iterator[str], expected: str, size: int) -> bytes | None:
    for relative in paths:
        path = try_safe_join(root, relative, require_file=True)
        if not path:
            continue
        try:
            if material_file_digest(path) != expected:
                continue
            # A current image can be replaced between lookup and decode. Verify the actual buffer too.
            with path.open("rb") as stream:
                digest, _, data = digest_stream(stream.read, collect_content=True)
            if digest == expected and data:
                return jpeg(io.BytesIO(data), size)
        except OSError, ValueError, Image.DecompressionBombError:
            continue
    return None


def reference_images(
    vm: VersionManager, kind: str, resource_id: str, refs: list[dict[str, Any]], limit: int
) -> tuple[tuple[str, str, bytes], ...]:
    if not refs or limit <= 0:
        return ()
    # Current storyboard/grid bases deliberately omit asset names. Index the requested digests once.
    project = try_safe_join(vm.project_path, "project.json", require_file=True)
    catalog = build_reference_catalog(load_json_or_none(project) if project else None)
    digests = {ref["sha256"] for ref in refs}
    snapshots: dict[str, list[str]] = {}
    result = []
    ordered = sorted(
        enumerate(refs), key=lambda pair: _PRIORITY.get(pair[1].get("logical_identity", {}).get("type"), 4)
    )
    for position, ref in ordered:
        slot = _ROLES.get(ref["role"], f"ref_{position + 1}")
        digest = ref["sha256"]
        size = 768 if slot == "edit_source" else 320
        identity = ref.get("logical_identity") or {}
        data = _thumbnail(vm.project_path, _paths(vm, kind, resource_id, ref, catalog), digest, size)
        if not data:
            if not snapshots:
                snapshots = {key: [] for key in digests}
                with vm.locked_rows() as rows:
                    for bucket, _, _, row in rows:
                        key = row.get(VERSION_CONTENT_DIGEST)
                        if key in snapshots and vm.is_managed_snapshot_path(bucket, row.get("file")):
                            snapshots[key].append(row["file"])
            data = _thumbnail(vm.project_path, iter(snapshots[digest]), digest, size)
        if not data and identity.get("type") and not identity.get("id"):
            paths = _asset_paths(catalog, identity["type"], None, ref["role"])
            data = _thumbnail(vm.project_path, paths, digest, size)
        if data:
            label = (
                slot
                if slot in _ROLES.values()
                else " ".join(filter(None, [reference_image_label(position), identity.get("type"), identity.get("id")]))
            )
            result.append((slot, label, data))
            if len(result) == limit:
                break
    return tuple(result)


def asset_view_anchor(
    vm: VersionManager, resource_id: str, expected_sha256: str | None, *, size: int = 512
) -> tuple[str, str, bytes] | None:
    """Resolve the byte-verified primary front anchor image for a character view."""
    if not expected_sha256:
        return None
    try:
        target = AssetViewTarget.from_resource("character_views", resource_id)
    except ValueError, KeyError:
        return None
    primary_kind, primary_id = target.primary_resource

    def candidates() -> Iterator[str]:
        yield resource_relative_path(primary_kind, primary_id)
        for row in reversed(vm.get_versions(primary_kind, primary_id)["versions"]):
            if row.get(VERSION_CONTENT_DIGEST) in (None, expected_sha256):
                yield row["file"]

    data = _thumbnail(vm.project_path, candidates(), expected_sha256, size)
    if not data:
        matched: list[str] = []
        with vm.locked_rows() as rows:
            for bucket, _, _, row in rows:
                if row.get(VERSION_CONTENT_DIGEST) == expected_sha256 and vm.is_managed_snapshot_path(
                    bucket, row.get("file")
                ):
                    matched.append(row["file"])
        data = _thumbnail(vm.project_path, iter(matched), expected_sha256, size)
    if not data:
        return None
    return ("anchor", f"primary front anchor ({target.subject_id})", data)
