"""音频语音合成目标的身份解析与通道装配（ADR 0015）。

音频无能力覆盖维度，不构造空壳能力快照；完整保留既有音色枚举与 AudioBackend.capabilities 契约。
"""

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from lib.backends.audio_backends.base import AudioBackend, AudioCapabilities, VoiceOption
from lib.backends.backend_assembly.assembler import load_builtin_config
from lib.backends.backend_assembly.loaded_config import LoadedConfig
from lib.backends.backend_assembly.specs import get_provider_spec
from lib.catalog import query as catalog
from lib.catalog.errors import ModelDiscontinuedError
from lib.config.resolver import ConfigResolver, ProviderModel
from lib.custom_provider import is_custom_provider, parse_provider_id
from lib.custom_provider.backends import CustomAudioBackend
from lib.custom_provider.endpoints import BackendBuilder, ProviderConnectionSnapshot
from lib.custom_provider.path_overrides import PathOverrides, effective_path_overrides
from lib.db.models.custom_provider import CustomProviderModel
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.video_runtime.builtin import build_builtin_audio
from lib.video_runtime.custom_models import automatic_model_spec, resolve_model_row


@dataclass(frozen=True)
class BuiltinAudioSpec:
    provider_id: str
    model_id: str
    endpoint: str
    registry_backend: str
    config: LoadedConfig = field(repr=False)


@dataclass(frozen=True)
class CustomAudioSpec:
    provider_id: str
    model_id: str
    endpoint: str
    definition: Mapping[str, Any] | None
    build_backend: BackendBuilder = field(compare=False, repr=False)
    connection: ProviderConnectionSnapshot
    paths: PathOverrides


type AudioAssemblySpec = BuiltinAudioSpec | CustomAudioSpec


@dataclass(frozen=True)
class AudioTarget:
    generation: int
    provider_id: str
    model_id: str
    spec: AudioAssemblySpec = field(repr=False)


class AudioRuntime:
    def __init__(self, resolver: ConfigResolver, *, capture_generation: Callable[[], int] = lambda: 0):
        self.resolver = resolver
        self.capture_generation = capture_generation

    async def read_identity(self, project: dict | None, payload: dict | None = None) -> ProviderModel:
        async with self.resolver.session() as resolver:
            selected = await resolver.configured_audio_identity(project, payload)
            if selected is None:
                async with resolver._open_session() as (session, _):
                    spec = await automatic_model_spec(session, "audio", _row_audio_spec)
                return ProviderModel(spec.provider_id, spec.model_id)
            if not is_custom_provider(selected.provider_id):
                return selected
            try:
                async with resolver._open_session() as (session, _):
                    spec = await _custom_audio_spec(session, selected)
            except ModelDiscontinuedError:
                raise
            except ValueError:
                return selected
            return ProviderModel(spec.provider_id, spec.model_id)

    async def resolve(self, project: dict | None, payload: dict | None = None) -> AudioTarget:
        generation = self.capture_generation()
        async with self.resolver.session() as resolver:
            selected = await resolver.configured_audio_identity(project, payload)
            if selected is None:
                async with resolver._open_session() as (session, _):
                    spec: AudioAssemblySpec = await automatic_model_spec(session, "audio", _row_audio_spec)
            elif is_custom_provider(selected.provider_id):
                async with resolver._open_session() as (session, _):
                    spec = await _custom_audio_spec(session, selected)
            else:
                spec = await _builtin_audio_spec(resolver, selected)
        return AudioTarget(generation, spec.provider_id, spec.model_id, spec)


async def resolve_audio_spec_for_model(
    resolver: ConfigResolver,
    selected: ProviderModel,
    *,
    allow_default_fallback: bool = False,
) -> AudioAssemblySpec:
    """按选定 ``provider/model`` 解析音频装配规格（正式合成与模型连接测试共用）。"""
    async with resolver.session() as bound:
        if is_custom_provider(selected.provider_id):
            async with bound._open_session() as (session, _):
                return await _custom_audio_spec(session, selected, allow_default_fallback=allow_default_fallback)
        return await _builtin_audio_spec(bound, selected)


async def _builtin_audio_spec(resolver: ConfigResolver, selected: ProviderModel) -> BuiltinAudioSpec:
    provider, model = selected.provider_id, selected.model_id
    _, endpoint = catalog.callable_model_view(provider, model, "audio", submitted=False)
    builtin = get_provider_spec(provider, "audio", endpoint)
    config = await load_builtin_config(resolver, provider, None)
    return BuiltinAudioSpec(provider, model, builtin.endpoint, builtin.registry_backend, config)


async def _row_audio_spec(session: AsyncSession, provider_id: str, row: CustomProviderModel) -> CustomAudioSpec | None:
    resolved = await resolve_model_row(session, provider_id, row, "audio")
    if resolved is None:
        return None
    provider, endpoint, _entry = resolved
    connection = ProviderConnectionSnapshot(provider.id, provider_id, provider.base_url, provider.api_key)
    return CustomAudioSpec(
        provider_id,
        row.model_id,
        endpoint.key,
        endpoint.definition,
        endpoint.build_backend,
        connection,
        effective_path_overrides(row.path_overrides, endpoint.requests),
    )


async def _custom_audio_spec(
    session: AsyncSession, selected: ProviderModel, *, allow_default_fallback: bool = True
) -> CustomAudioSpec:
    provider_id = selected.provider_id
    db_id = parse_provider_id(provider_id)
    repo = CustomProviderRepository(session)
    row = await repo.get_model_by_ids(db_id, selected.model_id, media_type="audio")
    spec = await _row_audio_spec(session, provider_id, row) if row is not None and row.is_enabled else None
    if spec is not None:
        return spec
    if not allow_default_fallback:
        raise ValueError(f"custom audio model not found or disabled: {provider_id}/{selected.model_id}")
    candidates: list[CustomAudioSpec] = []
    for default_row in await repo.list_default_models(db_id, "audio"):
        try:
            candidate = await _row_audio_spec(session, provider_id, default_row)
        except ModelDiscontinuedError:
            continue
        if candidate is not None:
            candidates.append(candidate)
    if len(candidates) == 1:
        return candidates[0]
    raise ValueError(f"custom model not found: {provider_id}/{selected.model_id}")


def _build_audio(spec: AudioAssemblySpec) -> AudioBackend:
    if isinstance(spec, CustomAudioSpec):
        backend = spec.build_backend(spec.connection, spec.model_id, spec.paths)
        if not isinstance(backend, CustomAudioBackend):
            raise ValueError(f"expected audio endpoint: {spec.endpoint}")
        return backend
    return build_builtin_audio(spec.config, spec.model_id, spec.provider_id, spec.registry_backend)


async def assemble_audio(spec: AudioAssemblySpec) -> AudioBackend:
    return await asyncio.to_thread(_build_audio, spec)


async def voice_options(backend: AudioBackend, profile: AudioCapabilities) -> tuple[tuple[VoiceOption, ...], bool]:
    """动态目录暂不可用时保留静态能力，仍可手填音色、设计或克隆。"""
    if profile.supports_dynamic_voices:
        try:
            return tuple(await asyncio.wait_for(backend.list_voices(), timeout=10)), False
        except Exception:
            return profile.voices, True
    return profile.voices, False


async def default_narration_tts(resolver: ConfigResolver) -> tuple[ProviderModel, str, float | None, str | None]:
    """读取当前全局旁白配音组。"""
    async with resolver.session(snapshot_settings=True) as r:
        identity = await AudioRuntime(r).read_identity(None)
        voice, speed, direction = await r.narration_defaults()
        return identity, voice, speed, direction
