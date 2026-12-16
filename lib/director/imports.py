"""导演台首版导入子集：静态三角网格 GLB 2.0，或 2:1 单帧 JPEG/PNG。"""

import hashlib
import json
import math
import re
import struct
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from lib.director.environment import MODEL_PATTERN, PANORAMA_PATTERN, DirectorEnvironment
from lib.infra.api_errors import ApiError, ConflictError, UnprocessableError
from lib.infra.content_digest import sha256_file

PREFIX = "director/imports/"
MAX_BYTES = 32 * 1024 * 1024
MAX_JSON = 2 * 1024 * 1024
MAX_PIXELS = 8192 * 4096
MAX_TEXTURE_EDGE = 4096
MAX_NODES = 256
MAX_TRIANGLES = 250_000
MAX_VERTICES = MAX_TRIANGLES * 3


def is_import(file: str) -> bool:
    return bool(re.fullmatch(MODEL_PATTERN, file) or re.fullmatch(PANORAMA_PATTERN, file))


def iter_archived_imports(root: Path) -> Iterator[tuple[str, Path]]:
    """在隔离归档暂存区重建受管定位；未经预检的归档内容不能直接登记到对象存储。"""
    directory = root / PREFIX
    if directory.is_symlink() or directory.parent.is_symlink():
        return
    for path in sorted(directory.glob("*")):
        if not is_import(path.name) or path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_BYTES:
            continue
        try:
            if preflight(path.read_bytes()) == path.name:
                yield PREFIX + path.name, path
        except ApiError:
            continue


def validate_environment_files(root: Path, environment: DirectorEnvironment | None) -> None:
    """保存或应用时在项目锁内核对归属；已清理缓存的远端项目只读定位，不发网络请求。"""
    if environment is None:
        return
    from lib.director.store import managed_path
    from lib.material.project_media import get_unversioned_media_locator

    for file in (environment.model, environment.panorama):
        if file is None:
            continue
        relative = PREFIX + file
        path = managed_path(root, relative)
        locator = get_unversioned_media_locator(root, relative)
        if locator is not None and locator.digest != file[:64]:
            raise ConflictError("director_snapshot_invalid")
        if path.is_file():
            if path.stat().st_size <= MAX_BYTES and sha256_file(path) == file[:64]:
                continue
        elif locator and locator.stored:
            continue
        raise ConflictError("director_snapshot_invalid")


def _check(valid: bool) -> None:
    if not valid:
        raise UnprocessableError("request_invalid")


def _budget(valid: bool) -> None:
    if not valid:
        raise ApiError("request_invalid", status_code=413)


def _image(data: bytes, *, panorama: bool, remaining: int) -> tuple[str, int]:
    with Image.open(BytesIO(data), formats=["JPEG", "PNG"]) as image:
        width, height = image.size
        _budget(max(width, height) <= (8192 if panorama else MAX_TEXTURE_EDGE) and width * height <= remaining)
        _check(not panorama or width == height * 2)
        _check(not getattr(image, "is_animated", False))
        ext = "png" if image.format == "PNG" else "jpg"
        _check(data.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82" if ext == "png" else b"\xff\xd9"))
        image.verify()
    with Image.open(BytesIO(data), formats=["JPEG", "PNG"]) as image:
        image.load()
        _check(image.getexif().get(274, 1) == 1)
    return ext, width * height


def _object(items: list[tuple[str, Any]]) -> dict:
    # 禁止间接下载、扩展解码器、稀疏展开、变形目标，以及重复键造成的解析歧义。
    obj = dict(items)
    _check(len(items) == len(obj))
    _check(not {"uri", "extensions", "sparse", "targets", "skin", "__proto__"}.intersection(obj))
    return obj


def _finite(value: str) -> float:
    number = float(value)
    _check(math.isfinite(number))
    return number


def _uint(value: Any) -> int:
    _check(type(value) is int and value >= 0)
    return value


def _array(value: Any, limit: int) -> list:
    _check(isinstance(value, list))
    _budget(len(value) <= limit)
    return value


def _records(doc: dict, name: str, limit: int = MAX_NODES) -> list[dict]:
    items = _array(doc.get(name, []), limit)
    _check(all(isinstance(item, dict) for item in items))
    return items


def _chunks(data: bytes) -> tuple[dict, memoryview]:
    magic, version, total, length, tag = struct.unpack_from("<4sIII4s", data)
    _check((magic, version, total, tag) == (b"glTF", 2, len(data), b"JSON"))
    _budget(length <= MAX_JSON)
    _check(length % 4 == 0)
    size, tag = struct.unpack_from("<I4s", data, 20 + length)
    _check(tag == b"BIN\x00" and size % 4 == 0 and total == length + size + 28)
    doc = json.loads(
        data[20 : 20 + length].decode("utf-8"),
        object_pairs_hook=_object,
        parse_float=_finite,
        parse_constant=_finite,
    )
    _check(isinstance(doc, dict) and doc["asset"]["version"] == "2.0")
    _check(not any(doc.get(key) for key in ("extensionsUsed", "extensionsRequired", "skins", "animations", "cameras")))
    (buffer,) = _records(doc, "buffers", 1)
    used = _uint(buffer["byteLength"])
    _check(0 <= size - used < 4)
    return doc, memoryview(data)[28 + length : 28 + length + used]


def _views(doc: dict, binary: memoryview) -> list[tuple[memoryview, int | None]]:
    result = []
    total = 0
    for view in _records(doc, "bufferViews", 2048):
        start = _uint(view.get("byteOffset", 0))
        size = _uint(view["byteLength"])
        _check(_uint(view["buffer"]) == 0 and size > 0 and start + size <= len(binary))
        stride = _uint(view["byteStride"]) if "byteStride" in view else None
        _check(stride is None or (4 <= stride <= 252 and stride % 4 == 0))
        total += size
        _budget(total <= MAX_BYTES * 2)
        result.append((binary[start : start + size], stride))
    return result


def _accessors(doc: dict, views: list[tuple[memoryview, int | None]]) -> list[np.ndarray]:
    result = []
    decoded = 0
    for accessor in _records(doc, "accessors", 2048):
        view, stride = views[_uint(accessor["bufferView"])]
        dtype = np.dtype({5121: "u1", 5123: "<u2", 5125: "<u4", 5126: "<f4"}[_uint(accessor["componentType"])])
        components = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[accessor["type"]]
        width = dtype.itemsize * components
        count = _uint(accessor["count"])
        offset = _uint(accessor.get("byteOffset", 0))
        step = stride or width
        _check(count > 0 and step >= width and offset % dtype.itemsize == 0)
        _check(offset + step * (count - 1) + width <= len(view))
        for key in ("min", "max"):
            if key in accessor:
                bounds = _array(accessor[key], components)
                _check(len(bounds) == components and all(type(n) in (int, float) for n in bounds))
        if "min" in accessor and "max" in accessor:
            _check(all(a <= b for a, b in zip(accessor["min"], accessor["max"], strict=True)))
        decoded += count * width
        _budget(count <= MAX_VERTICES and decoded <= MAX_BYTES * 2)
        array = np.ndarray((count, components), dtype, buffer=view, offset=offset, strides=(step, dtype.itemsize))
        if dtype.kind == "f":
            _check(bool(np.isfinite(array).all()))
        result.append(array)
    return result


def _textures(doc: dict, views: list[tuple[memoryview, int | None]]) -> None:
    remaining = MAX_PIXELS
    pixels = []
    for image in _records(doc, "images", 32):
        view, stride = views[_uint(image["bufferView"])]
        _check(stride is None)
        ext, count = _image(bytes(view), panorama=False, remaining=remaining)
        _check(image["mimeType"] == ("image/png" if ext == "png" else "image/jpeg"))
        remaining -= count
        pixels.append(count)
    textures = _records(doc, "textures", 32)
    samplers = _records(doc, "samplers", 32)
    _budget(sum(pixels[_uint(t["source"])] for t in textures) <= MAX_PIXELS)
    for texture in textures:
        if "sampler" in texture:
            _check(_uint(texture["sampler"]) < len(samplers))
    for material in _records(doc, "materials"):
        for block in (material, material.get("pbrMetallicRoughness", {})):
            for name, slot in block.items():
                if name.endswith("Texture"):
                    _check(_uint(slot["index"]) < len(textures))


def _mesh_sizes(doc: dict, arrays: list[np.ndarray]) -> list[tuple[int, int, int]]:
    sizes = []
    channels = {
        "POSITION": (3,),
        "NORMAL": (3,),
        "TANGENT": (4,),
        "TEXCOORD_0": (2,),
        "TEXCOORD_1": (2,),
        "COLOR_0": (3, 4),
    }
    vertices = faces = parts = 0
    for mesh in _records(doc, "meshes"):
        before = vertices, faces, parts
        primitives = _records(mesh, "primitives")
        _check(bool(primitives))
        for primitive in primitives:
            _check(_uint(primitive.get("mode", 4)) == 4)
            if "material" in primitive:
                _check(_uint(primitive["material"]) < len(doc["materials"]))
            attrs = primitive["attributes"]
            positions = arrays[_uint(attrs["POSITION"])]
            count = len(positions)
            _check(positions.dtype.kind == "f")
            for name, index in attrs.items():
                array = arrays[_uint(index)]
                _check(len(array) == count and array.shape[1] in channels[name])
            index = arrays[_uint(primitive["indices"])] if "indices" in primitive else None
            length = count if index is None else len(index)
            _check(length % 3 == 0)
            vertices += count
            faces += length // 3
            parts += 1
            _budget(vertices <= MAX_VERTICES and faces <= MAX_TRIANGLES and parts <= MAX_NODES)
            if index is not None:
                _check(index.shape[1] == 1 and index.dtype.kind == "u" and int(index.max()) < count)
        sizes.append((vertices - before[0], faces - before[1], parts - before[2]))
    return sizes


def _graph(doc: dict, sizes: list[tuple[int, int, int]]) -> None:
    nodes = _records(doc, "nodes")
    (scene,) = _records(doc, "scenes", 1)
    _check(_uint(doc.get("scene", 0)) == 0)
    pending = [(_uint(i), 1) for i in _array(scene["nodes"], MAX_NODES)]
    seen = set()
    vertices = faces = parts = 0
    while pending:
        index, depth = pending.pop()
        _check(index not in seen and depth <= 32)
        seen.add(index)
        node = nodes[index]
        _check("matrix" not in node or not {"rotation", "scale", "translation"}.intersection(node))
        for prop, length in (("rotation", 4), ("scale", 3), ("translation", 3), ("matrix", 16)):
            if prop in node:
                values = _array(node[prop], length)
                _check(len(values) == length and all(type(x) in (float, int) and math.isfinite(x) for x in values))
                if prop == "rotation":
                    _check(math.isclose(math.hypot(*values), 1.0, abs_tol=1e-4))
        if "mesh" in node:
            v, f, n = sizes[_uint(node["mesh"])]
            vertices += v
            faces += f
            parts += n
            _budget(vertices <= MAX_VERTICES and faces <= MAX_TRIANGLES and parts <= MAX_NODES)
        pending.extend((_uint(i), depth + 1) for i in _array(node.get("children", []), MAX_NODES))
    _check(faces > 0 and len(seen) == len(nodes))


def preflight(data: bytes) -> str:
    """不信任文件扩展名。归档恢复的文件在交给客户端之前也须重新过检。"""
    if len(data) > MAX_BYTES:
        raise ApiError("upload_too_large", status_code=413, max_mb=MAX_BYTES // (1024 * 1024))
    try:
        if data.startswith(b"glTF"):
            doc, binary = _chunks(data)
            views = _views(doc, binary)
            _graph(doc, _mesh_sizes(doc, _accessors(doc, views)))
            _textures(doc, views)
            ext = "glb"
        else:
            ext, _ = _image(data, panorama=True, remaining=MAX_PIXELS)
    except Image.DecompressionBombError as exc:
        raise ApiError("request_invalid", status_code=413) from exc
    except (
        AttributeError,
        LookupError,
        OSError,
        ValueError,
        TypeError,
        SyntaxError,
        EOFError,
        struct.error,
        RecursionError,
        OverflowError,
    ) as exc:
        raise UnprocessableError("request_invalid") from exc
    return f"{hashlib.sha256(data).hexdigest()}.{ext}"
