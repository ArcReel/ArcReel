"""
System configuration APIs.

Handles non-provider global settings: default backends, audio, anthropic config.
Provider-specific configuration (API keys, rate limits, credentials, connection test)
is managed by the providers router.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from typing import Annotated, Any, Literal, TypedDict
from urllib.parse import urlsplit

import httpx2
from fastapi import APIRouter, Depends, HTTPException
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from lib.app_version import PYPROJECT_PATH, load_app_version
from lib.backends.generation_type_buckets import (
    BUCKETS_BY_MEDIA_TYPE,
    BucketDimension,
    BucketFit,
    GenerationTypeBucket,
    builtin_model_bucket_fit,
    custom_model_bucket_fit,
)
from lib.backends.http_status_errors import raise_for_status_redacted
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.catalog import query as catalog
from lib.catalog.errors import ModelNotInCatalogError
from lib.catalog.lifecycle import Lifecycle, entry_lifecycle
from lib.config import recommended_models
from lib.config.model_setting_keys import GLOBAL_MODEL_SETTING_KEYS, MODEL_SETTING_MEDIA_TYPES
from lib.config.registry import PROVIDER_REGISTRY
from lib.config.repository import mask_secret
from lib.config.resolver import (
    ConfigResolver,
    ProviderModel,
    normalize_global_text_reasoning_effort,
)
from lib.config.service import DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS, ConfigService
from lib.config.tts import model_profile, patch_global_tts
from lib.db import async_session_factory, get_async_session
from lib.i18n import DEFAULT_LOCALE, translate_or
from lib.infra.api_errors import ConflictError, UnprocessableError
from lib.infra.httpx_shared import get_http_client
from lib.infra.logging_utils import redact_diagnostic_text
from lib.market.sources import PROXY_PREFIX_SETTING
from lib.speech.narration_config import parse_tts_backend
from lib.video_runtime.audio import default_narration_tts
from lib.video_runtime.text import inspect_text_model_capabilities, run_text_model_test
from server.dependencies import get_config_service
from server.i18n import Locale, Translator
from server.routers._validators import validate_backend_value, validate_text_tier_reasoning_efforts
from server.services.project.model_references import project_model_references

logger = logging.getLogger(__name__)

router = APIRouter()
_GITHUB_RELEASE_LATEST_URL = "https://api.github.com/repos/ArcReel/ArcReel/releases/latest"
_GITHUB_USER_AGENT = "ArcReel"
_VERSION_CACHE_TTL_SECONDS = 300
_latest_release_cache: dict[str, datetime | dict[str, str] | None] = {
    "expires_at": None,
    "payload": None,
    "fetched_at": None,
}


class _OptionsDict(TypedDict):
    video_backends: list[str]
    image_backends: list[str]
    text_backends: list[str]
    audio_backends: list[str]
    provider_names: dict[str, str]
    model_names: dict[str, str]


_MEDIA_TO_OPTION_LIST = {
    "video": "video_backends",
    "image": "image_backends",
    "text": "text_backends",
    "audio": "audio_backends",
}


@lru_cache(maxsize=1)
def _read_app_version() -> str:
    return load_app_version(PYPROJECT_PATH)


def get_app_version_reader() -> Callable[[], str]:
    """版本读取器的路由依赖；读失败的处置归路由，故注入可调用对象而非版本值。"""
    return _read_app_version


def _parse_version(raw: str) -> Version | None:
    text = raw.strip().removeprefix("v")
    if not text:
        return None
    try:
        return Version(text)
    except InvalidVersion:
        return None


def _build_latest_release_payload(data: dict[str, Any]) -> dict[str, str]:
    raw_version = str(data.get("name") or data.get("tag_name") or "").strip()
    return {
        "version": raw_version.removeprefix("v"),
        "tag_name": str(data.get("tag_name") or ""),
        "name": str(data.get("name") or ""),
        "body": str(data.get("body") or ""),
        "html_url": str(data.get("html_url") or ""),
        "published_at": str(data.get("published_at") or ""),
    }


async def _get_latest_release(
    *,
    http_client: httpx2.AsyncClient | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, str], datetime]:
    """Fetch latest GitHub release with a 5-minute cache.

    Returns (payload, fetched_at) where fetched_at is the timestamp of the
    actual successful HTTP fetch (not the current request time). This makes
    the value safe to surface as `checked_at` to clients without misleading
    them about cache freshness.
    """
    now = now or datetime.now(UTC)
    expires_at = _latest_release_cache.get("expires_at")
    payload = _latest_release_cache.get("payload")
    fetched_at = _latest_release_cache.get("fetched_at")
    if (
        isinstance(expires_at, datetime)
        and expires_at > now
        and isinstance(payload, dict)
        and isinstance(fetched_at, datetime)
    ):
        return payload, fetched_at

    client = http_client or get_http_client()
    response = await client.get(
        _GITHUB_RELEASE_LATEST_URL,
        headers={"Accept": "application/vnd.github+json", "User-Agent": _GITHUB_USER_AGENT},
        timeout=5.0,
    )
    raise_for_status_redacted(response)
    payload = _build_latest_release_payload(response.json())

    _latest_release_cache["payload"] = payload
    _latest_release_cache["fetched_at"] = now
    _latest_release_cache["expires_at"] = now + timedelta(seconds=_VERSION_CACHE_TTL_SECONDS)
    return payload, now


@dataclass(frozen=True)
class _ModelCandidate:
    """一个可选模型及其任务类型桶归属，供不过滤的默认层与按桶过滤的细分层共用。"""

    option: str
    media_type: str
    fit: BucketFit
    display_name: str
    entry: str | None = None

    @property
    def provider(self) -> str:
        return self.option.split("/", 1)[0]

    @property
    def buckets(self) -> frozenset[GenerationTypeBucket]:
        return self.fit.buckets


@dataclass(frozen=True)
class _RetiringModel:
    """一个即将下线或已下线的供应商模型，不论启用与否、在不在候选里：引用处的下线提示据此给出。"""

    option: str
    media_type: str
    lifecycle: Lifecycle


async def _enumerate_candidates(
    svc: ConfigService, session: AsyncSession, locale: str = DEFAULT_LOCALE
) -> tuple[list[_ModelCandidate], dict[str, str]]:
    """列出所有可选模型（内置 ready 供应商与自定义供应商下已启用的供应商模型），并附任务类型桶归属。

    候选只来自已启用、未下线的供应商模型，默认层与任务类型桶层同受此约束（能力过滤只加在桶层）。内置供应商的这两项
    取自供应商状态的 ``disabled_models``（见 :func:`lib.catalog.builtin_models.disabled_builtin_models`）；自定义供应商
    看模型行的启用状态与所对应条目的生命周期（:func:`lib.custom_provider.default_models.model_lifecycle`）。

    供应商名与模型名走 ``translate_or``，与 ``/providers`` 目录同一条路径：有译名表的按请求
    语言成文，没有的（纯品牌名、自定义供应商用户自填的名字）原样返回 registry / DB 里的原名。
    """
    statuses = await svc.get_all_providers_status()
    ready_providers = {s.name: s for s in statuses if s.status == "ready"}

    candidates: list[_ModelCandidate] = []
    provider_names: dict[str, str] = {}

    for provider_id, meta in PROVIDER_REGISTRY.items():
        if provider_id not in ready_providers:
            continue
        provider_names[provider_id] = translate_or(f"provider_name_{provider_id}", meta.display_name, locale)
        for model_id, model_info in catalog.list_models(provider_id).items():
            if model_id in ready_providers[provider_id].disabled_models:
                continue
            entry = catalog.provider_model_entry(provider_id, model_id, model_info.media_type)
            candidates.append(
                _ModelCandidate(
                    option=f"{provider_id}/{model_id}",
                    media_type=model_info.media_type,
                    fit=builtin_model_bucket_fit(provider_id, model_id, model_info),
                    display_name=model_info.display_name,
                    entry=entry.key.ref if entry is not None else None,
                )
            )

    from lib.custom_provider import make_provider_id
    from lib.custom_provider.default_models import model_lifecycle
    from lib.custom_provider.endpoint_resolution import resolve_endpoint_spec
    from lib.custom_provider.model_facts import model_entry
    from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
    from lib.db.repositories.custom_provider_repo import CustomProviderRepository

    try:
        repo = CustomProviderRepository(session)
        providers = await repo.list_providers()
        provider_name_map = {p.id: p.display_name for p in providers}
        enabled_models = await repo.list_all_enabled_models()
        endpoint_repo = CustomEndpointRepository(session)
        for model in enabled_models:
            try:
                endpoint_spec = await resolve_endpoint_spec(model.endpoint, endpoint_repo.get)
            except ValueError as exc:
                logger.warning(
                    "Skipping custom model %s/%s with unresolvable endpoint %r: %s",
                    model.provider_id,
                    model.model_id,
                    model.endpoint,
                    exc,
                )
                continue
            if model_lifecycle(model, endpoint_spec.media_type).discontinued:
                continue
            pid = make_provider_id(model.provider_id)
            entry = model_entry(model.model_id, endpoint_spec.media_type, model.entry_binding)
            candidates.append(
                _ModelCandidate(
                    option=f"{pid}/{model.model_id}",
                    media_type=endpoint_spec.media_type,
                    fit=custom_model_bucket_fit(
                        endpoint=model.endpoint,
                        model_id=model.model_id,
                        capability_overrides=model.capability_overrides,
                        endpoint_spec=endpoint_spec,
                        entry_binding=model.entry_binding,
                    ),
                    display_name=model.display_name,
                    entry=entry.key.ref if entry is not None else None,
                )
            )
            if pid not in provider_names and model.provider_id in provider_name_map:
                provider_names[pid] = provider_name_map[model.provider_id]
    except Exception:
        logger.warning("Failed to enumerate custom provider candidates", exc_info=True)

    return candidates, provider_names


async def _enumerate_retiring_models(session: AsyncSession) -> list[_RetiringModel]:
    """列出即将下线或已下线的供应商模型：全部内置供应商与自定义供应商，启用与否都算。

    设置与项目里的引用可能指向停用的、已下线的或所在供应商尚未配置的模型，它们不在候选里，提示仍要给出。
    官方数据删除、只剩本地保留条目的模型不在清单里，这里列不出，由 :func:`_unlisted_references` 按被引用的值补上。
    """
    retiring = [
        _RetiringModel(f"{provider_id}/{view.model_id}", view.model.media_type, view.lifecycle)
        for provider_id in PROVIDER_REGISTRY
        for view in catalog.provider_models(provider_id)
        if view.lifecycle.status != "available"
    ]

    from lib.custom_provider import make_provider_id
    from lib.custom_provider.default_models import model_lifecycle
    from lib.custom_provider.endpoint_resolution import resolve_endpoint_spec
    from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
    from lib.db.repositories.custom_provider_repo import CustomProviderRepository

    endpoint_repo = CustomEndpointRepository(session)
    for provider, models in await CustomProviderRepository(session).list_providers_with_models():
        for model in models:
            try:
                media_type = (await resolve_endpoint_spec(model.endpoint, endpoint_repo.get)).media_type
            except ValueError:
                continue
            state = model_lifecycle(model, media_type)
            if state.status != "available":
                retiring.append(_RetiringModel(f"{make_provider_id(provider.id)}/{model.model_id}", media_type, state))
    return retiring


async def _referenced_models(svc: ConfigService) -> dict[str, str]:
    """全局设置与各项目的模型设置字段引用的 ``provider/model`` → 所引模型的媒体类型（取自字段）。

    逐个读项目的 ``project.json``，耗时与项目数成正比。
    """
    settings = await svc.get_all_settings()
    pairs: list[tuple[str, object]] = [(key, settings.get(key)) for key in GLOBAL_MODEL_SETTING_KEYS]
    for project in await asyncio.to_thread(project_model_references):
        pairs.extend(project.references.items())
    return {value: MODEL_SETTING_MEDIA_TYPES[key] for key, value in pairs if isinstance(value, str) and value}


def _unlisted_references(references: Mapping[str, str]) -> tuple[list[_RetiringModel], dict[str, str]]:
    """被引用、却不在内置供应商清单里的模型：按名字对应到本地已下线条目的，按条目给下线提示；其余提示不可用。

    返回（按条目提示的模型, 不可用的 ``provider/model`` → 媒体类型）。不在清单里的模型无法调用，对应到的条目
    即将下线或仍可用时同样算不可用。自定义供应商的引用不在这里判定：它们按模型行判定（:func:`_enumerate_retiring_models`）。
    """
    discontinued: list[_RetiringModel] = []
    unavailable: dict[str, str] = {}
    for option, media_type in references.items():
        provider_id, sep, model_id = option.partition("/")
        if not sep or provider_id not in PROVIDER_REGISTRY or catalog.get_model(provider_id, model_id) is not None:
            continue
        state = entry_lifecycle(catalog.referenced_entry(provider_id, model_id, media_type))
        if state.discontinued:
            discontinued.append(_RetiringModel(option, media_type, state))
        else:
            unavailable[option] = media_type
    return discontinued, unavailable


NoticeStatus = Literal["retiring", "discontinued", "unavailable"]


class LifecycleNotice(BaseModel):
    """引用处的下线提示：状态、关停日期、推荐替代模型，以及每个引用位置可一键切换的目标。"""

    status: NoticeStatus
    shutdown_date: date | None
    successor: str | None
    successor_name: str | None
    switch_targets: dict[str, str | None]


def _reference_layers(media_type: str) -> tuple[str, ...]:
    """一种媒体类型的引用位置：默认层加该媒体类型的任务类型桶。"""
    return ("default", *BUCKETS_BY_MEDIA_TYPE.get(media_type, ()))


def _lifecycle_notices(
    retiring: list[_RetiringModel], candidates: list[_ModelCandidate], unavailable: Mapping[str, str] | None = None
) -> dict[str, LifecycleNotice]:
    """``provider/model`` → 下线提示。切换目标只从候选里挑，与该位置的下拉同一份资格（启用、未下线、媒体类型、
    端点、最低应用版本由候选枚举把关，任务类型桶看候选的桶归属）。``unavailable``（``provider/model`` → 媒体类型）
    的模型没有生命周期信息，提示不可用，不给后继与切换目标。"""
    notices: dict[str, LifecycleNotice] = {
        option: LifecycleNotice(
            status="unavailable",
            shutdown_date=None,
            successor=None,
            successor_name=None,
            switch_targets=dict.fromkeys(_reference_layers(media_type)),
        )
        for option, media_type in (unavailable or {}).items()
    }
    for model in retiring:
        state = model.lifecycle
        provider = model.option.split("/", 1)[0]
        successors = [
            c
            for c in candidates
            if state.successor is not None
            and c.entry == state.successor
            and c.provider == provider
            and c.media_type == model.media_type
        ]
        layers = _reference_layers(model.media_type)
        successor_key = catalog.binding_key(state.successor, model.media_type)
        successor_entry = catalog.get_entry(successor_key) if successor_key is not None else None
        notices[model.option] = LifecycleNotice(
            status="discontinued" if state.discontinued else "retiring",
            shutdown_date=state.shutdown_date,
            successor=state.successor,
            successor_name=successor_entry.display_name if successor_entry is not None else None,
            switch_targets={
                layer: next((c.option for c in successors if layer == "default" or layer in c.buckets), None)
                for layer in layers
            },
        )
    return notices


def _model_names(candidates: list[_ModelCandidate]) -> dict[str, str]:
    """``"provider_id/model_id"`` → 已成文的模型名，两个端点共用的那张表。

    不按媒体类型收窄：同屏的文本档位与旁白配音下拉取自 ``/system/config`` 的候选，共用这一份
    译名表，缺键会让它们退回 model id。
    """
    return {c.option: c.display_name for c in candidates}


async def _build_options(svc: ConfigService, session: AsyncSession, locale: str = DEFAULT_LOCALE) -> _OptionsDict:
    """Compute available backends from ready providers."""
    candidates, provider_names = await _enumerate_candidates(svc, session, locale)

    by_media: dict[str, list[str]] = {
        "video_backends": [],
        "image_backends": [],
        "text_backends": [],
        "audio_backends": [],
    }
    for candidate in candidates:
        key = _MEDIA_TO_OPTION_LIST.get(candidate.media_type)
        if key:
            by_media[key].append(candidate.option)

    return _OptionsDict(
        video_backends=by_media["video_backends"],
        image_backends=by_media["image_backends"],
        text_backends=by_media["text_backends"],
        audio_backends=by_media["audio_backends"],
        provider_names=provider_names,
        model_names=_model_names(candidates),
    )


class FilteredCandidate(BaseModel):
    """默认层里有、某个任务类型桶因能力不满足而没有列出的模型。"""

    option: str
    unmet: list[BucketDimension]


class MediaCandidates(BaseModel):
    """单一 media_type 的候选：默认层全量 + 各任务类型桶过滤后的子集，以及各桶滤掉的模型与原因。"""

    default: list[str]
    buckets: dict[GenerationTypeBucket, list[str]]
    filtered: dict[GenerationTypeBucket, list[FilteredCandidate]]


class ModelCandidatesResponse(BaseModel):
    image: MediaCandidates
    video: MediaCandidates
    provider_names: dict[str, str]
    model_names: dict[str, str]
    lifecycle: dict[str, LifecycleNotice]


class SystemConfigPatchRequest(BaseModel):
    default_video_backend: str | None = None
    default_video_backend_i2v: str | None = None
    default_video_backend_r2v: str | None = None
    default_image_backend: str | None = None
    default_image_backend_t2i: str | None = None
    default_image_backend_i2i: str | None = None
    default_text_backend: str | None = None
    default_audio_backend: str | None = None
    narration_voice: str | None = None
    narration_speed: float | None = None
    market_github_proxy_prefix: str | None = None
    video_generate_audio: bool | None = None
    video_poll_timeout_seconds: int | None = None
    anthropic_api_key: str | None = None
    anthropic_base_url: str | None = None
    anthropic_model: str | None = None
    anthropic_default_haiku_model: str | None = None
    anthropic_default_opus_model: str | None = None
    anthropic_default_sonnet_model: str | None = None
    claude_code_subagent_model: str | None = None
    agent_session_cleanup_delay_seconds: int | None = None
    agent_max_concurrent_sessions: int | None = None
    text_backend_simple: str | None = None
    text_backend_complex: str | None = None
    text_reasoning_effort_simple: str | None = None
    text_reasoning_effort_complex: str | None = None


_STRING_SETTINGS = (
    "anthropic_base_url",
    "anthropic_model",
    "anthropic_default_haiku_model",
    "anthropic_default_opus_model",
    "anthropic_default_sonnet_model",
    "claude_code_subagent_model",
)


@router.get("/system/config")
async def get_system_config(
    svc: Annotated[ConfigService, Depends(get_config_service)],
    locale: Locale,
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    all_s = await svc.get_all_settings()
    video_generate_audio_raw = all_s.get("video_generate_audio", "")
    video_generate_audio = (
        video_generate_audio_raw.lower() in ("true", "1", "yes")
        if video_generate_audio_raw
        else ConfigResolver._DEFAULT_VIDEO_GENERATE_AUDIO
    )
    anthropic_key = all_s.get("anthropic_api_key", "")
    active_conn = None
    if not anthropic_key:
        from lib.db.repositories.agent_connection_repo import AgentConnectionRepository

        active_conn = await AgentConnectionRepository(session).get_active()
        if active_conn is not None and active_conn.api_key:
            anthropic_key = active_conn.api_key
    agent_configured = bool(anthropic_key) or (active_conn is not None and active_conn.auth_mode == "subscription")

    narration_speed = ConfigService.parse_narration_speed(all_s.get("narration_speed", ""))

    settings: dict[str, Any] = {
        "default_video_backend": all_s.get("default_video_backend", ""),
        "default_video_backend_i2v": all_s.get("default_video_backend_i2v", ""),
        "default_video_backend_r2v": all_s.get("default_video_backend_r2v", ""),
        "default_image_backend": all_s.get("default_image_backend", ""),
        "default_image_backend_t2i": all_s.get("default_image_backend_t2i", ""),
        "default_image_backend_i2i": all_s.get("default_image_backend_i2i", ""),
        "default_text_backend": all_s.get("default_text_backend", ""),
        "default_audio_backend": all_s.get("default_audio_backend", ""),
        "narration_voice": all_s.get("narration_voice", "") if all_s.get("default_audio_backend") else "",
        "narration_speed": narration_speed if all_s.get("default_audio_backend") else None,
        "video_generate_audio": video_generate_audio,
        "video_poll_timeout_seconds": ConfigService.parse_video_poll_timeout_seconds(
            all_s.get("video_poll_timeout_seconds") or str(DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS)
        ),
        "anthropic_api_key": {
            "is_set": agent_configured,
            "masked": mask_secret(anthropic_key) if anthropic_key else None,
        },
        "anthropic_base_url": all_s.get("anthropic_base_url") or None,
        "anthropic_model": all_s.get("anthropic_model") or None,
        "anthropic_default_haiku_model": all_s.get("anthropic_default_haiku_model") or None,
        "anthropic_default_opus_model": all_s.get("anthropic_default_opus_model") or None,
        "anthropic_default_sonnet_model": all_s.get("anthropic_default_sonnet_model") or None,
        "claude_code_subagent_model": all_s.get("claude_code_subagent_model") or None,
        "agent_session_cleanup_delay_seconds": int(all_s.get("agent_session_cleanup_delay_seconds") or "300"),
        "agent_max_concurrent_sessions": int(all_s.get("agent_max_concurrent_sessions") or "5"),
        "text_backend_simple": all_s.get("text_backend_simple") or "",
        "text_backend_complex": all_s.get("text_backend_complex") or "",
        "text_reasoning_effort_simple": all_s.get("text_reasoning_effort_simple") or "",
        "text_reasoning_effort_complex": all_s.get("text_reasoning_effort_complex") or "",
        "market_github_proxy_prefix": all_s.get(PROXY_PREFIX_SETTING) or "",
    }

    options = await _build_options(svc, session, locale)

    return {"settings": settings, "options": options}


@router.get("/system/config/model-candidates", response_model=ModelCandidatesResponse)
async def get_model_candidates(
    svc: Annotated[ConfigService, Depends(get_config_service)],
    locale: Locale,
    session: AsyncSession = Depends(get_async_session),
) -> ModelCandidatesResponse:
    """任务类型桶下拉的候选数据源：默认层全量 + 每个任务类型桶按能力过滤后的模型列表。

    默认层不过滤 —— 默认层不承诺能力，能力不满足由解析闸报错兜底；只有桶层承诺「配进去的
    组合执行得了」，故按桶过滤。被某个桶滤掉的默认层模型连同不满足的能力维度列在 ``filtered``，原因与进桶判定
    同一个求值结果（:class:`BucketFit`）。

    另带引用处的下线提示（``lifecycle``），一键切换的目标从同一份候选里挑。设置与项目里引用了清单之外的模型时，
    按被引用的值对应本地保留的条目补上提示（:func:`_unlisted_references`）。
    """
    candidates, provider_names = await _enumerate_candidates(svc, session, locale)
    discontinued, unavailable = _unlisted_references(await _referenced_models(svc))

    media: dict[str, MediaCandidates] = {}
    for media_type, buckets in BUCKETS_BY_MEDIA_TYPE.items():
        same_media = [c for c in candidates if c.media_type == media_type]
        media[media_type] = MediaCandidates(
            default=[c.option for c in same_media],
            buckets={bucket: [c.option for c in same_media if bucket in c.buckets] for bucket in buckets},
            filtered={
                bucket: [
                    FilteredCandidate(option=c.option, unmet=list(c.fit.unmet[bucket]))
                    for c in same_media
                    if bucket in c.fit.unmet
                ]
                for bucket in buckets
            },
        )

    return ModelCandidatesResponse(
        image=media["image"],
        video=media["video"],
        provider_names=provider_names,
        model_names=_model_names(candidates),
        lifecycle=_lifecycle_notices(
            [*await _enumerate_retiring_models(session), *discontinued], candidates, unavailable
        ),
    )


class AutoBackendsResponse(BaseModel):
    """各用途在项目与全局各层都留空时自动选中的模型（``provider/model``）；没有可用供应商时为 None。"""

    t2i: str | None
    i2i: str | None
    i2v: str | None
    r2v: str | None
    text: str | None
    audio: str | None = None


@router.get("/system/config/auto-backends", response_model=AutoBackendsResponse)
async def get_auto_backends() -> AutoBackendsResponse:
    """「自动选择」的实际模型：与执行期解析同口径，设置界面据此显示当前模型并按它查询能力。"""
    from lib.video_runtime.auto_backends import auto_resolved_backends

    resolved = await auto_resolved_backends(ConfigResolver(async_session_factory))
    return AutoBackendsResponse(
        **{purpose: f"{pair[0]}/{pair[1]}" if pair else None for purpose, pair in resolved.items()}
    )


class RecommendationChangeItem(BaseModel):
    """一处推荐变化：内置供应商在这个媒体类型下现在推荐 ``recommended``（``provider/model``）。

    ``current`` 是这个媒体类型的全局默认模型，没有设置时为 None。
    """

    media_type: str
    provider_id: str
    recommended: str
    current: str | None


class RecommendationChangesResponse(BaseModel):
    changes: list[RecommendationChangeItem]


@router.get("/system/config/recommendation-changes", response_model=RecommendationChangesResponse)
async def get_recommendation_changes(
    session: AsyncSession = Depends(get_async_session),
) -> RecommendationChangesResponse:
    """内置供应商的推荐模型与已知推荐不同的地方：只提示，改不改由用户决定（docs/adr/0103）。"""
    changes = await recommended_models.recommendation_changes(session)
    return RecommendationChangesResponse(
        changes=[
            RecommendationChangeItem(
                media_type=change.media_type,
                provider_id=change.provider_id,
                recommended=f"{change.provider_id}/{change.recommended_model}",
                current=change.current,
            )
            for change in changes
        ]
    )


class AcknowledgeRecommendationRequest(BaseModel):
    """处理一条推荐变化：``apply`` 为真时改用推荐模型作为这个媒体类型的全局默认模型，否则保留当前设置。"""

    media_type: Literal["text", "image", "video", "audio"]
    recommended: str
    apply: bool


@router.post("/system/config/recommendation-changes/acknowledge", status_code=204)
async def acknowledge_recommendation_change(
    body: AcknowledgeRecommendationRequest,
    session: AsyncSession = Depends(get_async_session),
) -> None:
    """记下这条推荐，之后不再提示；推荐在提示之后又变了时返回 409，界面重新读取提示。"""
    provider_id, _, model = body.recommended.partition("/")
    try:
        await recommended_models.acknowledge_recommendation(
            session, provider_id, body.media_type, model, apply=body.apply
        )
    except recommended_models.StaleRecommendationError as exc:
        raise ConflictError("recommendation_changed_again") from exc
    await session.commit()


class NarrationDefaultsResponse(BaseModel):
    """项目继承的全局配音设置；未配置任何音频供应商时 ``audio_backend`` 为 None。"""

    audio_backend: str | None
    narration_voice: str
    narration_speed: float | None


@router.get("/system/global-narration-settings", response_model=NarrationDefaultsResponse)
async def get_narration_defaults() -> NarrationDefaultsResponse:
    """读取全局配音模型、音色与语速，供项目展示继承值。"""
    try:
        backend, voice, speed = await default_narration_tts(ConfigResolver(async_session_factory))
        audio_backend: str | None = f"{backend.provider_id}/{backend.model_id}"
    except ValueError:
        audio_backend, voice, speed = None, "", None
    return NarrationDefaultsResponse(audio_backend=audio_backend, narration_voice=voice, narration_speed=speed)


class TtsVoiceOption(BaseModel):
    id: str
    label: str


class TtsModelCapabilitiesResponse(BaseModel):
    supports_speed: bool
    voices: list[TtsVoiceOption]


@router.get("/system/tts-model-capabilities", response_model=TtsModelCapabilitiesResponse)
async def get_tts_model_capabilities(
    backend: str, _t: Translator, session: AsyncSession = Depends(get_async_session)
) -> TtsModelCapabilitiesResponse:
    """所选 TTS 模型（``provider/model``）是否把配音语速传给供应商，以及它可选的音色。

    语速不支持时设置页置灰语速输入。音色的 label 对部分供应商是 lib/i18n 翻译 key，按请求 locale 渲染；
    label 本就是展示名的供应商 _t() 找不到 key 时原样返回。
    """
    pair = parse_tts_backend(backend)
    if pair is None:
        raise UnprocessableError("narration_tts_model_required")
    try:
        profile = await model_profile(session, *pair)
    except ModelNotInCatalogError:
        raise
    except ValueError as exc:
        raise UnprocessableError("narration_tts_model_invalid") from exc
    return TtsModelCapabilitiesResponse(
        supports_speed=profile.supports_speed,
        voices=[TtsVoiceOption(id=v.id, label=_t(v.label)) for v in profile.voices],
    )


class TextModelCapabilitiesResponse(BaseModel):
    provider_id: str
    model_id: str
    endpoint: str
    expressible_efforts: list[str]
    reasoning_efforts_known: bool
    allowed_reasoning_efforts: list[str]


@router.get("/system/text-model-capabilities", response_model=TextModelCapabilitiesResponse)
async def get_text_model_capabilities(
    backend: str,
    session: AsyncSession = Depends(get_async_session),
) -> TextModelCapabilitiesResponse:
    """所选文本模型（``provider/model``）的调用端点协议边界与生效推理强度能力快照。"""
    cleaned = backend.strip()
    validate_backend_value(cleaned, "default_text_backend")
    provider_id, model_id = cleaned.split("/", 1)
    resolver = ConfigResolver(async_session_factory, _bound_session=session)
    try:
        caps = await inspect_text_model_capabilities(resolver, ProviderModel(provider_id, model_id))
    except ModelNotInCatalogError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return TextModelCapabilitiesResponse(
        provider_id=caps.provider_id,
        model_id=caps.model_id,
        endpoint=caps.endpoint,
        expressible_efforts=list(caps.expressible_efforts),
        reasoning_efforts_known=caps.reasoning_efforts_known,
        allowed_reasoning_efforts=list(caps.allowed_reasoning_efforts),
    )


class TextModelTestRequest(BaseModel):
    backend: str
    reasoning_effort: str | None = None


class TextModelTestResponse(BaseModel):
    success: bool
    message: str
    endpoint: str | None = None
    reasoning_effort: str | None = None
    latency_ms: int | None = None
    error_detail: str | None = None


_TEXT_MODEL_TEST_TIMEOUT_SECONDS = 30.0


@router.post("/system/text-model-test", response_model=TextModelTestResponse)
async def run_text_model_connection_test(
    body: TextModelTestRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> TextModelTestResponse:
    """以所选文本模型、调用端点与推理强度发起一次真实短文本试跑（绝不修改已保存配置）。"""
    cleaned = body.backend.strip()
    validate_backend_value(cleaned, "default_text_backend")
    provider_id, model_id = cleaned.split("/", 1)
    try:
        normalized = normalize_global_text_reasoning_effort(body.reasoning_effort)
    except ValueError as exc:
        raise UnprocessableError("reasoning_effort_invalid", value=body.reasoning_effort) from exc
    effort = normalized or None
    resolver = ConfigResolver(async_session_factory, _bound_session=session)
    try:
        outcome = await asyncio.wait_for(
            run_text_model_test(resolver, ProviderModel(provider_id, model_id), reasoning_effort=effort),
            timeout=_TEXT_MODEL_TEST_TIMEOUT_SECONDS,
        )
    except UnsupportedReasoningEffortError as exc:
        return TextModelTestResponse(
            success=False,
            message=_t(exc.code, **exc.params),
            endpoint=exc.endpoint,
            reasoning_effort=effort,
        )
    except ModelNotInCatalogError:
        raise
    except TimeoutError:
        return TextModelTestResponse(
            success=False,
            message=_t("text_model_test_timeout"),
            reasoning_effort=effort,
        )
    except Exception as exc:
        detail = redact_diagnostic_text(str(exc)).strip()
        if len(detail) > 300:
            detail = detail[:300] + "..."
        logger.warning("文本模型试跑失败 [%s/%s effort=%s]: %s", provider_id, model_id, effort, detail)
        return TextModelTestResponse(
            success=False,
            message=_t("text_model_test_failed"),
            reasoning_effort=effort,
            error_detail=detail or type(exc).__name__,
        )
    return TextModelTestResponse(
        success=True,
        message=_t("text_model_test_accepted"),
        endpoint=outcome.endpoint,
        reasoning_effort=outcome.reasoning_effort,
        latency_ms=outcome.latency_ms,
    )


@router.get("/system/version")
async def get_system_version(
    _t: Translator,
    read_app_version: Annotated[Callable[[], str], Depends(get_app_version_reader)],
) -> dict[str, Any]:
    try:
        current_version = read_app_version()
    except Exception as exc:
        logger.exception("Failed to read app version")
        raise HTTPException(status_code=500, detail=_t("about_version_read_failed")) from exc

    latest: dict[str, str] | None = None
    has_update = False
    update_check_error: str | None = None
    checked_at: datetime = datetime.now(UTC)
    try:
        latest, checked_at = await _get_latest_release()
        latest_v = _parse_version(latest["version"])
        current_v = _parse_version(current_version)
        if latest_v is not None and current_v is not None:
            has_update = latest_v > current_v
    except Exception as exc:
        logger.warning("Failed to fetch latest release: %s", exc)
        update_check_error = _t("about_update_check_failed")

    return {
        "current": {"version": current_version},
        "latest": latest,
        "has_update": has_update,
        "checked_at": checked_at.isoformat(),
        "update_check_error": update_check_error,
    }


def _is_valid_proxy_prefix(prefix: str) -> bool:
    if not prefix.isprintable() or any(char.isspace() for char in prefix):
        return False
    try:
        parts = urlsplit(prefix)
        parts.port  # noqa: B018 -- 访问即校验端口，非法端口抛 ValueError
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
        and "?" not in prefix
        and "#" not in prefix
    )


@router.patch("/system/config")
async def patch_system_config(
    req: SystemConfigPatchRequest,
    svc: Annotated[ConfigService, Depends(get_config_service)],
    _t: Translator,
    locale: Locale,
    session: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    for field_name in req.model_fields_set:
        patch[field_name] = getattr(req, field_name)

    if patch.get("default_audio_backend"):
        validate_backend_value(patch["default_audio_backend"].strip(), "default_audio_backend")
    await patch_global_tts(svc, session, patch)

    for backend_key in (
        "default_video_backend",
        "default_video_backend_i2v",
        "default_video_backend_r2v",
        "default_image_backend",
        "default_image_backend_t2i",
        "default_image_backend_i2i",
        "default_text_backend",
        "text_backend_simple",
        "text_backend_complex",
    ):
        if backend_key in patch:
            value = str(patch[backend_key] or "").strip()
            if value:
                validate_backend_value(value, backend_key)
            await svc.set_setting(backend_key, value)

    for effort_key in ("text_reasoning_effort_simple", "text_reasoning_effort_complex"):
        if effort_key in patch:
            try:
                normalized_effort = normalize_global_text_reasoning_effort(patch[effort_key])
            except ValueError as exc:
                raise UnprocessableError("reasoning_effort_invalid", value=patch[effort_key]) from exc
            await svc.set_setting(effort_key, normalized_effort)

    if any(
        key in patch
        for key in (
            "default_text_backend",
            "text_backend_simple",
            "text_backend_complex",
            "text_reasoning_effort_simple",
            "text_reasoning_effort_complex",
        )
    ):
        merged_settings = await svc.get_all_settings()
        await validate_text_tier_reasoning_efforts(session, settings=merged_settings)

    if "market_github_proxy_prefix" in patch:
        prefix = str(patch["market_github_proxy_prefix"] or "").strip()
        if prefix and not _is_valid_proxy_prefix(prefix):
            raise UnprocessableError("market_github_proxy_prefix_invalid")
        await svc.set_setting(PROXY_PREFIX_SETTING, prefix)

    if "video_generate_audio" in patch and patch["video_generate_audio"] is not None:
        await svc.set_setting("video_generate_audio", "true" if patch["video_generate_audio"] else "false")

    if "video_poll_timeout_seconds" in patch and patch["video_poll_timeout_seconds"] is not None:
        try:
            await svc.set_video_poll_timeout_seconds(patch["video_poll_timeout_seconds"])
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=_t("video_poll_timeout_minimum")) from exc

    if "anthropic_api_key" in patch:
        value = patch["anthropic_api_key"]
        if value:
            await svc.set_setting("anthropic_api_key", str(value).strip())
        else:
            await svc.set_setting("anthropic_api_key", "")

    _INT_SETTINGS_RANGES = {
        "agent_session_cleanup_delay_seconds": (10, 3600),
        "agent_max_concurrent_sessions": (1, 20),
    }
    for key, (min_val, max_val) in _INT_SETTINGS_RANGES.items():
        if key in patch and patch[key] is not None:
            value = int(patch[key])
            if not (min_val <= value <= max_val):
                raise HTTPException(
                    status_code=422,
                    detail=f"{key} 应在 {min_val}-{max_val} 之间",
                )
            await svc.set_setting(key, str(value))

    for key in _STRING_SETTINGS:
        if key in patch:
            value = patch[key]
            await svc.set_setting(key, str(value).strip() if value else "")

    await session.commit()

    return await get_system_config(svc=svc, locale=locale, session=session)
