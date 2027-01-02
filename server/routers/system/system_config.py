"""
System configuration APIs.

Handles non-provider global settings: default backends, audio, and agent runtime limits.
Provider-specific configuration (API keys, rate limits, credentials, connection test)
is managed by the providers router.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, TypedDict
from urllib.parse import urlsplit

import anyio
import httpx2
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from lib.app_version import PYPROJECT_PATH, load_app_version
from lib.backends.audio_backends.base import AudioBackend, AudioSynthesisRequest, VoiceSourceKind
from lib.backends.generation_type_buckets import (
    BUCKETS_BY_MEDIA_TYPE,
    BucketDimension,
    GenerationTypeBucket,
)
from lib.backends.http_status_errors import raise_for_status_redacted
from lib.backends.providers import CALL_TYPE_AUDIO, CallPurpose
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.billing.ledger import Ledger
from lib.catalog import query as catalog
from lib.catalog.builtin_models import disabled_builtin_models_from_rows
from lib.catalog.errors import ModelNotInCatalogError
from lib.catalog.lifecycle import Lifecycle, entry_lifecycle
from lib.config import recommended_models
from lib.config.model_setting_keys import GLOBAL_MODEL_SETTING_KEYS, MODEL_SETTING_MEDIA_TYPES
from lib.config.registry import PROVIDER_REGISTRY
from lib.config.resolver import (
    ConfigResolver,
    ProviderModel,
    normalize_probe_reasoning_effort,
)
from lib.config.service import DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS, ConfigService
from lib.config.tts import model_profile, patch_global_tts
from lib.db import async_session_factory, get_async_session
from lib.db.repositories.agent_repo import AgentRepository
from lib.db.repositories.builtin_provider_model_repo import BuiltinProviderModelRepository
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.i18n import DEFAULT_LOCALE
from lib.infra.api_errors import ApiError, BadGatewayError, ConflictError, UnprocessableError
from lib.infra.httpx_shared import get_http_client
from lib.infra.logging_utils import redact_diagnostic_text
from lib.market.sources import PROXY_PREFIX_SETTING
from lib.speech.narration_config import parse_tts_backend
from lib.video_runtime.audio import assemble_audio, default_narration_tts, resolve_audio_spec_for_model, voice_options
from lib.video_runtime.text import inspect_text_model_capabilities, run_text_model_test
from server.http.auth import reject_embedded_agent
from server.http.dependencies import get_config_service
from server.http.i18n import Locale, Translator
from server.routers._validators import validate_backend_value
from server.routers.projects.schemas import SpeechRateOverride
from server.services.auxiliary_text import TextTarget, auxiliary_targets
from server.services.decision_service import resolve_decision
from server.services.model_candidates import ModelCandidate, enumerate_candidates
from server.services.project.model_references import project_model_references

if TYPE_CHECKING:
    from lib.db.models.agent import Agent
    from lib.db.models.credential import ProviderCredential
    from lib.db.models.custom_provider import CustomProvider, CustomProviderModel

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
    auxiliary_text_models: list[TextTarget]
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
    tag = str(data.get("tag_name") or "")
    name = str(data.get("name") or "")
    raw_version = tag if _parse_version(tag) is not None else name.strip() or tag
    return {
        "version": raw_version.strip().removeprefix("v"),
        "tag_name": tag,
        "name": name,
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
class _RetiringModel:
    """一个即将下线或已下线的供应商模型，不论启用与否、在不在候选里：引用处的下线提示据此给出。"""

    option: str
    media_type: str
    lifecycle: Lifecycle


async def _enumerate_retiring_models(
    session: AsyncSession,
    *,
    custom_providers_with_models: Sequence[tuple[CustomProvider, list[CustomProviderModel]]] | None = None,
) -> list[_RetiringModel]:
    """列出即将下线或已下线的供应商模型：全部内置供应商与自定义供应商，启用与否都算。

    设置与项目里的引用可能指向停用的、已下线的或所在供应商尚未配置的模型，它们不在候选里，提示仍要给出。
    官方数据删除、只剩本地保留条目的模型不在清单里，这里列不出，由 :func:`_unlisted_references` 按被引用的值补上。
    """
    retiring = [
        _RetiringModel(f"{provider_id}/{model_id}", media_type, state)
        for provider_id in PROVIDER_REGISTRY
        for model_id, media_type, state in catalog.provider_model_lifecycles(provider_id)
        if state.status != "available"
    ]

    from lib.custom_provider import make_provider_id
    from lib.custom_provider.default_models import model_lifecycle
    from lib.custom_provider.endpoint_resolution import resolve_endpoint_media_types_bulk

    pairs = (
        custom_providers_with_models
        if custom_providers_with_models is not None
        else await CustomProviderRepository(session).list_providers_with_models()
    )
    media_types = await resolve_endpoint_media_types_bulk(
        session, (model.endpoint for _, models in pairs for model in models)
    )
    for provider, models in pairs:
        pid = make_provider_id(provider.id)
        for model in models:
            media_type = media_types.get(model.endpoint)
            if media_type is None:
                continue
            state = model_lifecycle(model, media_type)
            if state.status != "available":
                retiring.append(_RetiringModel(f"{pid}/{model.model_id}", media_type, state))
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
    retiring: list[_RetiringModel], candidates: list[ModelCandidate], unavailable: Mapping[str, str] | None = None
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


def _model_names(candidates: list[ModelCandidate]) -> dict[str, str]:
    return {c.option: c.display_name for c in candidates}


async def _build_options(
    svc: ConfigService,
    session: AsyncSession,
    locale: str = DEFAULT_LOCALE,
    *,
    selection: str,
    active_credentials: Mapping[str, ProviderCredential] | None = None,
    disabled_builtin: Mapping[str, frozenset[str]] | None = None,
    custom_providers_with_models: Sequence[tuple[CustomProvider, list[CustomProviderModel]]] | None = None,
    agents: Sequence[Agent] | None = None,
) -> _OptionsDict:
    """Compute available backends from ready providers."""
    candidates, provider_names = await enumerate_candidates(
        svc,
        session,
        locale,
        active_credentials=active_credentials,
        disabled_builtin=disabled_builtin,
        custom_providers_with_models=custom_providers_with_models,
        agents=agents,
    )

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
        auxiliary_text_models=await auxiliary_targets(
            session,
            candidates,
            provider_names,
            _enabled_agent_drivers(),
            selection=selection,
            prioritize_selection=False,
            active_credentials=active_credentials,
            disabled_builtin=disabled_builtin,
            custom_providers_with_models=custom_providers_with_models,
            agents=agents,
        ),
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
    text_generation_model: str | None = Field(
        default=None, pattern=r"^(?:http:[^/\s]+/\S+(?: +\S+)*|agent:[1-9]\d*(?::\S+)?)?$"
    )
    default_video_backend: str | None = None
    default_video_backend_i2v: str | None = None
    default_video_backend_r2v: str | None = None
    default_image_backend: str | None = None
    default_image_backend_t2i: str | None = None
    default_image_backend_i2i: str | None = None
    default_audio_backend: str | None = None
    default_decision_backend: str | None = None
    narration_voice: str | None = None
    narration_direction: str | None = None
    narration_speed: SpeechRateOverride = None
    market_github_proxy_prefix: str | None = None
    video_generate_audio: bool | None = None
    video_poll_timeout_seconds: int | None = None


def _enabled_agent_drivers() -> frozenset[str] | None:
    try:
        from server.routers.agent.assistant import get_assistant_service

        return get_assistant_service().session_manager.drivers.engine_kinds
    except (RuntimeError, AttributeError) as exc:
        logger.debug("agent driver registry unavailable while building system config: %s", exc)
        return None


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
    selection = all_s.get("text_generation_model", "")
    active_creds = await CredentialRepository(session).get_active_credentials_bulk()
    builtin_rows = await BuiltinProviderModelRepository(session).list_all()
    disabled_builtin = disabled_builtin_models_from_rows(builtin_rows)
    custom_pairs = await CustomProviderRepository(session).list_providers_with_models()
    agents = await AgentRepository(session).list_for_user()
    options = await _build_options(
        svc,
        session,
        locale,
        selection=selection,
        active_credentials=active_creds,
        disabled_builtin=disabled_builtin,
        custom_providers_with_models=custom_pairs,
        agents=agents,
    )

    narration_speed = ConfigService.parse_narration_speed(all_s.get("narration_speed", ""))

    settings: dict[str, Any] = {
        **{key: all_s.get(key, "") for key in GLOBAL_MODEL_SETTING_KEYS},
        "narration_voice": all_s.get("narration_voice", "") if all_s.get("default_audio_backend") else "",
        "narration_direction": (all_s.get("narration_direction") or None)
        if all_s.get("default_audio_backend")
        else None,
        "narration_speed": narration_speed if all_s.get("default_audio_backend") else None,
        "video_generate_audio": video_generate_audio,
        "video_poll_timeout_seconds": ConfigService.parse_video_poll_timeout_seconds(
            all_s.get("video_poll_timeout_seconds") or str(DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS)
        ),
        "agent_configured": any(t.kind == "agent" for t in options["auxiliary_text_models"]),
        "text_generation_model": selection,
        "market_github_proxy_prefix": all_s.get(PROXY_PREFIX_SETTING) or "",
    }

    decision, _ = await resolve_decision(
        session,
        settings["default_decision_backend"],
        active_credentials=active_creds,
        builtin_model_rows=builtin_rows,
        custom_providers_with_models=custom_pairs,
    )
    return {"settings": settings, "options": {**options, "decision": decision}}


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
    custom_pairs = await CustomProviderRepository(session).list_providers_with_models()
    candidates, provider_names = await enumerate_candidates(
        svc,
        session,
        locale,
        custom_providers_with_models=custom_pairs,
    )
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
            [*await _enumerate_retiring_models(session, custom_providers_with_models=custom_pairs), *discontinued],
            candidates,
            unavailable,
        ),
    )


class AutoBackendsResponse(BaseModel):
    """各用途在项目与全局各层都留空时自动选中的模型（``provider/model``）；没有可用供应商时为 None。"""

    t2i: str | None
    i2i: str | None
    i2v: str | None
    r2v: str | None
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
    """内置供应商的推荐模型与已知推荐不同的地方：只提示，改不改由用户决定（ADR 0013）。"""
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

    media_type: Literal["image", "video", "audio"]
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
    narration_direction: str | None = None
    narration_speed: float | None


@router.get("/system/global-narration-settings", response_model=NarrationDefaultsResponse)
async def get_narration_defaults() -> NarrationDefaultsResponse:
    """读取全局配音设置，供项目展示继承值。"""
    try:
        backend, voice, speed, direction = await default_narration_tts(ConfigResolver(async_session_factory))
        audio_backend: str | None = f"{backend.provider_id}/{backend.model_id}"
    except ValueError:
        audio_backend, voice, speed, direction = None, "", None, None
    return NarrationDefaultsResponse(
        audio_backend=audio_backend, narration_voice=voice, narration_speed=speed, narration_direction=direction
    )


class TtsVoiceOption(BaseModel):
    id: str
    label: str


class TtsModelCapabilitiesResponse(BaseModel):
    supported_voice_sources: list[VoiceSourceKind]
    closed_voices: bool
    supports_dynamic_voices: bool
    voices_unavailable: bool
    supports_speed: bool
    speed_bounds: tuple[float, float] | None
    supports_direction: bool
    supports_paralinguistic_tags: bool
    max_reference_audio_count: int
    reference_transcript_required: bool
    supports_narration_tts: bool
    voices: list[TtsVoiceOption]


@router.get("/system/tts-model-capabilities", response_model=TtsModelCapabilitiesResponse)
async def get_tts_model_capabilities(
    backend: str, _t: Translator, session: AsyncSession = Depends(get_async_session)
) -> TtsModelCapabilitiesResponse:
    """读取所选 TTS 模型的能力，只有动态音色目录需要访问供应商。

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
    voices = profile.voices
    voices_unavailable = False
    if profile.supports_dynamic_voices:
        try:
            audio = await _resolve_settings_audio(*pair)
            voices, voices_unavailable = await voice_options(audio, profile)
        except Exception:
            # 保留静态能力，让用户能重试或手填已有音色。
            voices_unavailable = True
    return TtsModelCapabilitiesResponse(
        supported_voice_sources=sorted(profile.supported_voice_sources),
        closed_voices=profile.closed_voices,
        supports_dynamic_voices=profile.supports_dynamic_voices,
        voices_unavailable=voices_unavailable,
        supports_speed=profile.supports_speed,
        speed_bounds=profile.speed_bounds,
        supports_direction=profile.supports_direction,
        supports_paralinguistic_tags=profile.supports_paralinguistic_tags,
        max_reference_audio_count=profile.max_reference_audio_count,
        reference_transcript_required=profile.reference_transcript_required,
        supports_narration_tts=profile.supports_narration_tts,
        voices=[
            TtsVoiceOption(
                id=v.id,
                label=_t(v.label) if (not profile.supports_dynamic_voices or voices_unavailable) else v.label,
            )
            for v in voices
        ],
    )


async def _resolve_settings_audio(provider: str, model: str) -> AudioBackend:
    try:
        spec = await resolve_audio_spec_for_model(ConfigResolver(async_session_factory), ProviderModel(provider, model))
        return await assemble_audio(spec)
    except ModelNotInCatalogError:
        raise
    except ValueError as exc:
        raise UnprocessableError("narration_tts_model_invalid") from exc


class TtsAuditionRequest(BaseModel):
    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    voice: str | None = None
    speed: float | None = Field(default=None, gt=0, allow_inf_nan=False, strict=True)
    direction: str | None = Field(default=None, max_length=1000)
    text: str | None = Field(default=None, max_length=200)
    language_type: str = Field(default="Chinese", min_length=1, max_length=50)


@router.post("/system/tts-audition", dependencies=[Depends(reject_embedded_agent)], response_class=Response)
async def audition_tts(body: TtsAuditionRequest) -> Response:
    """直接试听草稿，按端点试跑记账。短音频在返回前读完并移除临时目录。"""
    provider, model = body.provider.strip(), body.model.strip()
    if not provider or not model or "/" in provider:
        raise UnprocessableError("narration_tts_model_invalid")
    backend = await _resolve_settings_audio(provider, model)
    profile = backend.audio_capabilities()
    direction = (body.direction or "").strip() or None
    source = profile.validate(body.voice, body.speed, direction)
    english = body.language_type.lower().startswith("en")
    text = (body.text or "").strip() or (
        "A gentle breeze swept through the trees." if english else "微风吹过树梢，远处传来了清脆的鸟鸣。"
    )
    async with anyio.TemporaryDirectory(prefix="arcreel-audition-") as directory:
        request = AudioSynthesisRequest(
            text=text,
            output_path=Path(directory) / "preview.wav",
            voice_source=source,
            language_type=body.language_type,
            speed=body.speed if profile.supports_speed else None,
            direction=direction,
        )
        async with Ledger(session_factory=async_session_factory).record(
            project_name=None,
            scope_kind="endpoint_trial",
            call_type=CALL_TYPE_AUDIO,
            model=model,
            provider=provider,
            prompt=text,
            purpose=CallPurpose.ENDPOINT_TRIAL,
            inputs={"voice": request.voice, "parameters": {"speed": request.speed, "direction": direction}},
        ) as call:
            try:
                result = await asyncio.wait_for(backend.synthesize(request), timeout=30)
                data = await asyncio.to_thread(request.output_path.read_bytes)
                if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
                    media_type = "audio/wav"
                elif data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
                    media_type = "audio/mpeg"
                else:
                    raise BadGatewayError("tts_audition_failed")
            except ApiError:
                raise
            except Exception as exc:
                raise BadGatewayError("tts_audition_failed") from exc
            call.success(result)
    return Response(data, media_type=media_type, headers={"Cache-Control": "no-store"})


def _parse_text_backend(backend: str) -> tuple[str, str]:
    cleaned = backend.strip()
    validate_backend_value(cleaned, "text_model")
    provider_id, model_id = cleaned.split("/", 1)
    return provider_id, model_id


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
    provider_id, model_id = _parse_text_backend(backend)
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


@router.post(
    "/system/text-model-test",
    response_model=TextModelTestResponse,
    dependencies=[Depends(reject_embedded_agent)],
)
async def run_text_model_connection_test(
    body: TextModelTestRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> TextModelTestResponse:
    """以所选文本模型、调用端点与推理强度发起一次真实短文本试跑（绝不修改已保存配置）。"""
    provider_id, model_id = _parse_text_backend(body.backend)
    try:
        normalized = normalize_probe_reasoning_effort(body.reasoning_effort)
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


@router.put("/system/config")
@router.patch("/system/config")
async def patch_system_config(
    req: SystemConfigPatchRequest,
    request: Request,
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
    if "default_decision_backend" in patch:
        value = str(patch["default_decision_backend"] or "").strip()
        if value not in ("", "off"):
            validate_backend_value(value, "default_decision_backend")
            if not value.partition("/")[2].strip():
                raise UnprocessableError("invalid_backend_format")
        await svc.set_setting("default_decision_backend", value)

    for backend_key in (
        "default_video_backend",
        "default_video_backend_i2v",
        "default_video_backend_r2v",
        "default_image_backend",
        "default_image_backend_t2i",
        "default_image_backend_i2i",
    ):
        if backend_key in patch:
            value = str(patch[backend_key] or "").strip()
            if value:
                validate_backend_value(value, backend_key)
            await svc.set_setting(backend_key, value)

    if "text_generation_model" in patch:
        await svc.set_setting("text_generation_model", patch["text_generation_model"] or "")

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

    await session.commit()
    if service := getattr(request.app.state, "decision_service", None):
        service.invalidate()

    return await get_system_config(svc=svc, locale=locale, session=session)
