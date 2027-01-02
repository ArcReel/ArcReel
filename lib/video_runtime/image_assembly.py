"""只消费图片装配规格，构造该次解析选定的通道。"""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, cast

from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.external_image_inputs import slot_uses_image_url
from lib.backends.image_backends.base import ImageBackend
from lib.capabilities.kernel import CapabilitySnapshot
from lib.custom_provider.backends import CustomImageBackend
from lib.custom_provider.declarative_image_inputs import definition_image_slot_uses_url
from lib.custom_provider.endpoints import BackendBuilder, ProviderConnectionSnapshot
from lib.custom_provider.path_overrides import PathOverrides
from lib.video_runtime.builtin import build_builtin_image
from lib.video_runtime.custom_models import custom_image_url_slots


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


@dataclass(frozen=True)
class AgentImageSpec:
    snapshot: CapabilitySnapshot
    agent_id: int
    engine_kind: str
    build_backend: Callable[[], ImageBackend] = field(compare=False, repr=False)
    prefer_image_url: bool = False
    cache_fingerprint: tuple[object, ...] = ()


type ImageAssemblySpec = BuiltinImageSpec | CustomImageSpec | AgentImageSpec


def build_image(spec: ImageAssemblySpec) -> ImageBackend:
    if isinstance(spec, AgentImageSpec):
        return spec.build_backend()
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
    if isinstance(spec, AgentImageSpec):
        return False
    if isinstance(spec, CustomImageSpec) and spec.definition is not None:
        return definition_image_slot_uses_url(spec.definition, slot, prefer_image_url=spec.prefer_image_url)
    if isinstance(spec, BuiltinImageSpec):
        from lib.backends.image_backends.registry import (
            channel_required_url_image_slots,
            channel_url_image_slots,
        )

        required_slots = channel_required_url_image_slots(spec.registry_backend)
        slots = channel_url_image_slots(spec.registry_backend)
    else:
        required_slots, slots = custom_image_url_slots(spec.endpoint)
    return slot_uses_image_url(
        slot, prefer_image_url=spec.prefer_image_url, url_slots=slots, required_url_slots=required_slots
    )
