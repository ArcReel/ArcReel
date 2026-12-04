"""只消费图片装配规格，构造该次解析选定的通道。"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.image_backends.base import ImageBackend
from lib.capabilities.kernel import CapabilitySnapshot
from lib.custom_provider.backends import CustomImageBackend
from lib.custom_provider.declarative_image_inputs import definition_image_slot_uses_url
from lib.custom_provider.endpoints import ENDPOINT_REGISTRY, BackendBuilder, ProviderConnectionSnapshot
from lib.custom_provider.path_overrides import PathOverrides
from lib.video_runtime.builtin import build_builtin_image


@dataclass(frozen=True)
class BuiltinImageSpec:
    snapshot: CapabilitySnapshot
    endpoint: str
    registry_backend: str
    config: LoadedConfig = field(repr=False)
    api_model_name: str | None = None
    prefer_image_url: bool = False


@dataclass(frozen=True)
class CustomImageSpec:
    snapshot: CapabilitySnapshot
    endpoint: str
    definition: Mapping[str, Any] | None
    build_backend: BackendBuilder = field(compare=False, repr=False)
    connection: ProviderConnectionSnapshot
    paths: PathOverrides
    prefer_image_url: bool = False


type ImageAssemblySpec = BuiltinImageSpec | CustomImageSpec


def build_image(spec: ImageAssemblySpec) -> ImageBackend:
    model = spec.snapshot.model_id
    if isinstance(spec, CustomImageSpec):
        backend = spec.build_backend(spec.connection, model, spec.paths)
        if not isinstance(backend, CustomImageBackend):
            raise ValueError(f"expected image endpoint: {spec.endpoint}")
        assembled = backend.with_snapshot(spec.snapshot)
        return assembled.with_prefer_image_url(spec.prefer_image_url) if spec.prefer_image_url else assembled
    builtin_backend = build_builtin_image(
        spec.config,
        model,
        spec.snapshot.provider_id,
        spec.registry_backend,
        api_model_name=spec.api_model_name,
    )
    if spec.prefer_image_url:
        rebind = getattr(builtin_backend, "with_prefer_image_url", None)
        if callable(rebind):
            builtin_backend = cast(ImageBackend, rebind(True))
    return builtin_backend


async def assemble_image(spec: ImageAssemblySpec) -> ImageBackend:
    return await asyncio.to_thread(build_image, spec)


def image_spec_uses_image_url(spec: ImageAssemblySpec, slot: str) -> bool:
    """不构造完整客户端，直接按装配规格判定指定图片槽位是否走外部图片 URL。"""
    if isinstance(spec, CustomImageSpec) and spec.definition is not None:
        return definition_image_slot_uses_url(spec.definition, slot, prefer_image_url=spec.prefer_image_url)
    if isinstance(spec, BuiltinImageSpec):
        import importlib

        importlib.import_module("lib.backends.image_backends")
        from lib.backends.image_backends.registry import (
            channel_required_url_image_slots,
            channel_url_image_slots,
        )

        if slot in channel_required_url_image_slots(spec.registry_backend):
            return True
        return spec.prefer_image_url and slot in channel_url_image_slots(spec.registry_backend)
    ep = ENDPOINT_REGISTRY.get(spec.endpoint)
    backend = ep.metering_backend if ep else None
    required_slots = getattr(backend, "REQUIRED_URL_IMAGE_SLOTS", frozenset()) if backend else frozenset()
    if slot in required_slots:
        return True
    if not spec.prefer_image_url:
        return False
    slots = getattr(backend, "URL_IMAGE_SLOTS", frozenset()) if backend else frozenset()
    return slot in slots
