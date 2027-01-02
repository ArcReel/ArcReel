"""声明式端点按输入槽位选择内联编码或外部图片 URL（ADR 0028）。

同一来源可以同时绑定到 URL 和内联槽位。签发与租约收尾由调用方传入的会话负责。
"""

import asyncio
import mimetypes
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from arcreel_market_core.endpoint_definition import (
    IMAGE_INPUT_SOURCES,
    AssetData,
    definition_media_type,
    effective_input_encoding,
    encode_inputs,
)
from arcreel_market_core.video_backend_contract import VideoCapabilityError
from lib.backends.backend_runtime import read_reference_images, read_video_image_slots
from lib.backends.external_image_inputs import ExternalImageUrlSession
from lib.backends.image_errors import ImageCapabilityError


def definition_image_slot_uses_url(
    definition: Mapping[str, Any],
    slot: str,
    *,
    prefer_image_url: bool = False,
) -> bool:
    """该声明式定义在指定图片槽位上是否存在需要外部图片 URL 的声明（供准入校验与能力展示）。"""
    if slot not in IMAGE_INPUT_SOURCES:
        return False
    declarations = definition.get("inputs") or {}
    return any(
        isinstance(decl, Mapping)
        and decl.get("source") == slot
        and effective_input_encoding(decl, prefer_url=prefer_image_url) == "url"
        for decl in declarations.values()
    )


def definition_image_slot_only_uses_url(
    definition: Mapping[str, Any],
    slot: str,
    *,
    prefer_image_url: bool = False,
) -> bool:
    """该声明式定义在指定图片槽位上的全部绑定是否均走外部图片 URL（仅此时可跳过 8 MiB 内联压缩）。"""
    if slot not in IMAGE_INPUT_SOURCES:
        return False
    declarations = definition.get("inputs") or {}
    matched = [decl for decl in declarations.values() if isinstance(decl, Mapping) and decl.get("source") == slot]
    return bool(matched) and all(
        effective_input_encoding(decl, prefer_url=prefer_image_url) == "url" for decl in matched
    )


def definition_supports_image_url(definition: Mapping[str, Any]) -> bool:
    """该声明式定义是否至少有一个图片槽位支持以 URL 方式传入（本身为 ``url`` 或可由偏好切为 ``url``）。"""
    return any(definition_image_slot_uses_url(definition, slot, prefer_image_url=True) for slot in IMAGE_INPUT_SOURCES)


def _audio_assets(paths: list[Path]) -> list[AssetData] | None:
    return [
        AssetData(mimetypes.guess_type(path.name)[0] or "application/octet-stream", path.read_bytes()) for path in paths
    ] or None


def _validate_declared_sources(
    definition: Mapping[str, Any],
    assets: Mapping[str, Path | list[Path] | None],
    *,
    provider: str,
    model: str,
) -> None:
    declarations = definition.get("inputs") or {}
    declared_sources = {declaration["source"] for declaration in declarations.values()}
    if assets.get("reference_images") and "reference_images" not in declared_sources:
        if definition_media_type(definition) == "image":
            raise ImageCapabilityError("image_capability_missing_i2i", provider=provider, model=model)
        raise VideoCapabilityError("video_reference_images_unsupported", model=model)
    if assets.get("start_image") is not None and "start_image" not in declared_sources:
        raise VideoCapabilityError("video_first_frame_unsupported", provider=provider, model=model)
    if assets.get("end_image") is not None and "end_image" not in declared_sources:
        raise VideoCapabilityError("video_last_frame_unsupported", provider=provider, model=model)


def _read_inline_images(
    definition: Mapping[str, Any],
    assets: Mapping[str, Path | list[Path] | None],
    *,
    inline_sources: set[str],
    remote_ref_indices: frozenset[int],
    model: str,
) -> dict[Path, Any]:
    if not (inline_sources & IMAGE_INPUT_SOURCES):
        return {}
    references = assets.get("reference_images")
    ref_paths = references if isinstance(references, list) else []
    if definition_media_type(definition) == "image":
        needed_refs = [path for idx, path in enumerate(ref_paths, 1) if idx not in remote_ref_indices]
        return {image.path: image for image in read_reference_images(needed_refs, model)}
    start = assets.get("start_image") if "start_image" in inline_sources else None
    end = assets.get("end_image") if "end_image" in inline_sources else None
    needed_ref_paths = ref_paths if "reference_images" in inline_sources else []
    return read_video_image_slots(
        Path(start) if isinstance(start, (str, Path)) else None,
        Path(end) if isinstance(end, (str, Path)) else None,
        needed_ref_paths,
        model,
        remote_indices=remote_ref_indices,
    )


async def prepare_declarative_inputs(
    definition: Mapping[str, Any],
    assets: Mapping[str, Path | list[Path] | None],
    *,
    provider: str,
    model: str,
    prefer_image_url: bool = False,
    reference_image_asset_uris: Sequence[str | None] | None = None,
    url_session: ExternalImageUrlSession,
) -> dict[str, str | list[str] | None]:
    """判定各槽位实际传输方式，按需签发外部图片 URL 或读取内联字节，并交给 ``encode_inputs`` 渲染。"""
    declarations: Mapping[str, Mapping[str, Any]] = definition.get("inputs") or {}
    _validate_declared_sources(definition, assets, provider=provider, model=model)

    eff_encodings = {
        name: effective_input_encoding(declaration, prefer_url=prefer_image_url)
        for name, declaration in declarations.items()
    }
    url_sources = {str(declarations[name]["source"]) for name, encoding in eff_encodings.items() if encoding == "url"}
    inline_sources = {
        str(declarations[name]["source"]) for name, encoding in eff_encodings.items() if encoding != "url"
    }

    references = assets.get("reference_images")
    ref_paths = list(references) if isinstance(references, list) else []
    asset_uris: list[str | None] | None = None
    if reference_image_asset_uris is not None and any(reference_image_asset_uris):
        if len(reference_image_asset_uris) != len(ref_paths):
            raise ValueError("reference_image_asset_uris must align with reference_images")
        asset_uris = list(reference_image_asset_uris)

    provider_asset_ref_indices = frozenset(idx for idx, uri in enumerate(asset_uris or (), 1) if uri is not None)

    url_targets: list[tuple[str, int | None, Path]] = []
    start_val = assets.get("start_image")
    if "start_image" in url_sources and isinstance(start_val, (str, Path)):
        url_targets.append(("start_image", None, Path(start_val)))
    end_val = assets.get("end_image")
    if "end_image" in url_sources and isinstance(end_val, (str, Path)):
        url_targets.append(("end_image", None, Path(end_val)))
    if "reference_images" in url_sources:
        for index, path in enumerate(ref_paths):
            if asset_uris is not None and asset_uris[index] is not None:
                continue
            url_targets.append(("reference_images", index, Path(path)))

    issued_urls = await url_session.issue_urls([path for _source_name, _slot_index, path in url_targets])
    issued_urls_by_slot: dict[tuple[str, int | None], str] = {
        (source_name, slot_index): url
        for (source_name, slot_index, _path), url in zip(url_targets, issued_urls, strict=True)
    }

    inline_images = await asyncio.to_thread(
        _read_inline_images,
        definition,
        assets,
        inline_sources=inline_sources,
        remote_ref_indices=provider_asset_ref_indices,
        model=model,
    )
    raw_audio = assets.get("reference_audio_files")
    audio_paths = raw_audio if isinstance(raw_audio, list) else []
    audio_data = (
        await asyncio.to_thread(_audio_assets, audio_paths) if "reference_audio_files" in inline_sources else None
    )

    encoded: dict[str, str | list[str] | None] = {}
    for name, declaration in declarations.items():
        source = str(declaration["source"])
        eff = eff_encodings[name]
        raw_val = assets.get(source)
        prepared_asset: AssetData | str | Sequence[AssetData | str] | None
        if source == "reference_audio_files":
            prepared_asset = audio_data
        elif source == "reference_images":
            if not ref_paths:
                prepared_asset = None
            else:
                items: list[AssetData | str] = []
                for index, path in enumerate(ref_paths):
                    if asset_uris is not None and asset_uris[index] is not None:
                        items.append(asset_uris[index] or "")
                    elif eff == "url":
                        items.append(issued_urls_by_slot[("reference_images", index)])
                    else:
                        img = inline_images[Path(path)]
                        items.append(AssetData(img.mime, img.content))
                prepared_asset = items
        elif raw_val is None or isinstance(raw_val, list):
            prepared_asset = None
        elif eff == "url":
            prepared_asset = issued_urls_by_slot[(source, None)]
        else:
            img = inline_images[Path(raw_val)]
            prepared_asset = AssetData(img.mime, img.content)
        encoded.update(
            await asyncio.to_thread(
                encode_inputs, {name: declaration}, {source: prepared_asset}, prefer_url=prefer_image_url
            )
        )

    missing = [name for name, value in encoded.items() if declarations[name].get("required") and not value]
    if missing:
        raise ValueError(f"required inputs are missing: {', '.join(sorted(missing))}")
    return encoded
