"""只消费视频装配规格，构造该次解析选定的通道。"""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from arcreel_catalog_core import CatalogEntry
from arcreel_market_core.video_backend_contract import VideoBackend
from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.external_image_inputs import slot_uses_image_url
from lib.backends.video_backends.name_family import EntryBoundCapabilities
from lib.capabilities.kernel import CapabilitySnapshot
from lib.custom_provider.backends import CustomVideoBackend
from lib.custom_provider.declarative_image_inputs import definition_image_slot_uses_url
from lib.custom_provider.endpoints import ENDPOINT_REGISTRY, BackendBuilder, ProviderConnectionSnapshot
from lib.custom_provider.path_overrides import PathOverrides
from lib.video_runtime.builtin import build_builtin_video


@dataclass(frozen=True)
class BuiltinVideoSpec:
    snapshot: CapabilitySnapshot
    endpoint: str
    registry_backend: str
    config: LoadedConfig = field(repr=False)
    definition: Mapping[str, Any] | None
    entry: CatalogEntry | None
    prefer_image_url: bool = False


@dataclass(frozen=True)
class CustomVideoSpec:
    snapshot: CapabilitySnapshot
    endpoint: str
    definition: Mapping[str, Any] | None
    build_backend: BackendBuilder = field(compare=False, repr=False)
    connection: ProviderConnectionSnapshot
    paths: PathOverrides
    entry: CatalogEntry | None
    prefer_image_url: bool = False


type VideoAssemblySpec = BuiltinVideoSpec | CustomVideoSpec


def build_video(spec: VideoAssemblySpec) -> VideoBackend:
    model = spec.snapshot.model_id
    if isinstance(spec, CustomVideoSpec):
        backend = spec.build_backend(spec.connection, model, spec.paths)
        if not isinstance(backend, CustomVideoBackend):
            raise ValueError(f"expected video endpoint: {spec.endpoint}")
        assembled = (
            backend.with_endpoint(spec.endpoint, path_overrides=spec.paths)
            .with_snapshot(spec.snapshot)
            .with_catalog_entry(spec.entry)
        )
        return assembled.with_prefer_image_url(spec.prefer_image_url) if spec.prefer_image_url else assembled
    backend = build_builtin_video(spec.config, model, spec.snapshot.provider_id, spec.registry_backend, spec.definition)
    if isinstance(backend, EntryBoundCapabilities):
        backend = backend.with_catalog_entry(spec.entry)
    bind_snapshot = getattr(backend, "with_snapshot", None)
    if callable(bind_snapshot):
        backend = cast(VideoBackend, bind_snapshot(spec.snapshot))
    if spec.prefer_image_url:
        rebind = getattr(backend, "with_prefer_image_url", None)
        if callable(rebind):
            backend = cast(VideoBackend, rebind(True))
    return backend


async def assemble_video(spec: VideoAssemblySpec) -> VideoBackend:
    return await asyncio.to_thread(build_video, spec)


def video_spec_uses_image_url(spec: VideoAssemblySpec, slot: str) -> bool:
    """不构造完整客户端，直接按装配规格判定指定视频图片槽位是否走外部图片 URL。"""
    if spec.definition is not None:
        return definition_image_slot_uses_url(spec.definition, slot, prefer_image_url=spec.prefer_image_url)
    if isinstance(spec, BuiltinVideoSpec):
        import importlib

        importlib.import_module("lib.backends.video_backends")
        from lib.backends.video_backends.registry import (
            channel_required_url_image_slots,
            channel_url_image_slots,
        )

        required_slots = channel_required_url_image_slots(spec.registry_backend)
        slots = channel_url_image_slots(spec.registry_backend)
    else:
        ep = ENDPOINT_REGISTRY.get(spec.endpoint)
        backend = ep.metering_backend if ep else None
        required_slots = getattr(backend, "REQUIRED_URL_IMAGE_SLOTS", frozenset())
        slots = getattr(backend, "URL_IMAGE_SLOTS", frozenset())
    return slot_uses_image_url(
        slot, prefer_image_url=spec.prefer_image_url, url_slots=slots, required_url_slots=required_slots
    )
