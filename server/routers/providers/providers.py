"""
供应商配置管理 API。

提供供应商列表查询、单个供应商配置读写和连通性检查端点。
"""

import asyncio
import json
import logging
import os
from collections.abc import Callable, Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_market_core.video_backend_contract import VideoAudioMode
from lib.agent.session_config import seed_starter_agent
from lib.backends.backend_assembly.specs import builtin_video_capabilities_for_model
from lib.backends.connectivity import (
    builtin_probe_operation,
    run_builtin_connectivity_check,
)
from lib.backends.image_capabilities import builtin_image_quality_options
from lib.backends.video_capabilities import supports_reference_audio
from lib.billing.multipliers import (
    PROVIDER_MULTIPLIER_KEY,
    get_default_provider_multiplier,
    get_provider_multiplier,
    set_provider_multiplier,
)
from lib.catalog import query as catalog
from lib.catalog.builtin_models import endpoint_options
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.recommended_models import seed_provider_recommendations
from lib.config.registry import (
    PROVIDER_REGISTRY,
    VENDOR_REGISTRY,
    BillingMode,
    effective_builtin_agent_protocols,
)
from lib.config.repository import mask_secret
from lib.config.resolver import (
    ConfigResolver,
    VideoBucketCapabilityError,
    VoiceConsistency,
    derive_voice_consistency,
)
from lib.config.service import ConfigService, ProviderConfigValueError
from lib.config.sponsors import SponsorPreset, sponsor_presets
from lib.custom_provider import is_custom_provider, parse_provider_id
from lib.db import async_session_factory, get_async_session
from lib.db.base import dt_to_iso
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.generation.video_request_facts import ResolutionOverride, VideoRequestFactsError
from lib.i18n import _, render_message, translate_or
from lib.infra.api_errors import BadRequestError, UnprocessableError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.telemetry.client import telemetry
from server.http.auth import reject_embedded_agent
from server.http.i18n import Locale, Translator, load_display_names_or_builtin
from server.routers._validators import split_video_backend_query
from server.routers.providers._connectivity import ConnectivityCheckResponse, connectivity_response_from_result
from server.routers.providers._usage import configuration_changed, record_builtin_provider
from server.routers.providers.custom_providers import invalidate_provider_caches
from server.services.tasks.video_caps import resolve_project_video_capabilities

if TYPE_CHECKING:
    from lib.db.models.credential import ProviderCredential

logger = logging.getLogger(__name__)

MAX_VERTEX_CREDENTIALS_BYTES = 1024 * 1024

router = APIRouter(prefix="/providers", tags=["Providers"])

_CREDENTIAL_KEYS = frozenset({"api_key", "credentials_path", "base_url", "access_key", "secret_key"})


_FIELD_META: dict[str, dict[str, str]] = {
    "api_key": {"label": "API Key", "type": "secret"},
    "access_key": {"label": "Access Key", "type": "secret"},
    "secret_key": {"label": "Secret Key", "type": "secret"},
    "base_url": {"label": "Base URL", "type": "url", "placeholder": "Default"},
    "wan3_base_url": {
        "label": "Workspace Base URL (Wan 3.0 / PixVerse / Vidu)",
        "type": "url",
        "placeholder": "Default",
    },
    "credentials_path": {"label": "Vertex Credentials Path", "type": "text"},
    "gcs_bucket": {"label": "GCS Bucket", "type": "text"},
    "image_rpm": {"label": "Image RPM", "type": "number"},
    "video_rpm": {"label": "Video RPM", "type": "number"},
    "request_gap": {"label": "Request Gap (sec)", "type": "number"},
    "image_max_workers": {"label": "Image Max Workers", "type": "number"},
    "video_max_workers": {"label": "Video Max Workers", "type": "number"},
    "audio_max_workers": {"label": "Audio Max Workers", "type": "number"},
}


class SitePresetResponse(BaseModel):
    id: str
    label: str
    base_url: str


class ModelInfoResponse(BaseModel):
    display_name: str
    media_type: str
    capabilities: list[str]
    default: bool
    supported_durations: list[int] = []
    resolutions: list[str] = []
    qualities: list[str] = []
    audio_track: str = VideoAudioMode.ALWAYS_OFF.value
    reference_route_audio_track: str = VideoAudioMode.ALWAYS_OFF.value
    voice_consistency: VoiceConsistency = "none"
    agent_protocols: list[str] = []
    default_agent_protocol: str | None = None


class SponsorPresetResponse(BaseModel):
    """赞助商预设：新建自定义供应商时预填的名称、接口地址与模型发现协议，以及卡片展示的介绍与链接。

    设置页按 ``base_url`` 的主机名认出对应的自定义供应商。冻结以便作为供应商列表缓存的键。
    """

    model_config = ConfigDict(frozen=True)

    id: str
    display_name: str
    icon_key: str
    url: str
    base_url: str
    discovery_format: str
    tagline: str
    benefit: str
    order: int


class ProviderSummary(BaseModel):
    id: str
    display_name: str
    description: str
    status: str
    media_types: list[str]
    capabilities: list[str]
    credential_count: int
    models: dict[str, ModelInfoResponse]
    vendor_id: str
    vendor_name: str
    vendor_icon: str
    plan_label: str | None = None
    default_billing_mode: BillingMode = "metered"
    site_presets: list[SitePresetResponse] = []
    plan_risk_hint: bool = False
    agent_protocols: list[str] = []
    default_agent_protocol: str | None = None


class ProvidersListResponse(BaseModel):
    providers: list[ProviderSummary]
    sponsors: list[SponsorPresetResponse] = []


class FieldInfo(BaseModel):
    key: str
    label: str
    type: str
    required: bool
    is_set: bool
    value: str | None = None
    value_masked: str | None = None
    placeholder: str | None = None


class CredentialSecretField(BaseModel):
    """凭证表单需渲染的 secret 输入字段（按 provider 的 required ∩ secret ∩ 凭证键派生）。

    驱动设置页凭证表单渲染：单 secret provider 给 ``[api_key]``，可灵给
    ``[api_key, access_key, secret_key]``（二选一分组见 ``secret_field_groups``）。
    key 名全程同名，前端据此读写各字段。
    """

    key: str
    label: str


class ProviderConfigResponse(BaseModel):
    id: str
    display_name: str
    description: str
    status: str
    media_types: list[str]
    fields: list[FieldInfo]
    supports_base_url: bool
    secret_fields: list[CredentialSecretField]
    secret_field_groups: list[list[str]]
    vendor_id: str
    vendor_name: str
    vendor_icon: str
    plan_label: str | None = None
    default_billing_mode: BillingMode = "metered"
    default_base_url: str | None = None
    site_presets: list[SitePresetResponse] = []
    plan_risk_hint: bool = False
    agent_protocols: list[str] = []
    default_agent_protocol: str | None = None


class CredentialResponse(BaseModel):
    id: int
    provider: str
    name: str
    api_key_masked: str | None = None
    credentials_filename: str | None = None
    base_url: str | None = None
    access_key_masked: str | None = None
    secret_key_masked: str | None = None
    billing_mode: BillingMode = "metered"
    is_active: bool
    created_at: str


class CredentialListResponse(BaseModel):
    credentials: list[CredentialResponse]


def _stripped(v: str | None) -> str | None:
    """Trim surrounding whitespace from credential string inputs.

    Pasted keys often carry stray leading/trailing whitespace or newlines that
    silently break auth; normalizing at the API boundary covers the frontend and
    any direct/third-party caller. Unset fields keep their None default (the
    validator runs only on provided values), so PATCH preserve-semantics — an
    omitted secret leaves the stored value untouched — are unaffected.
    """
    return v.strip() if isinstance(v, str) else v


_StrippedStr = Annotated[str, AfterValidator(_stripped)]
_StrippedOptStr = Annotated[str | None, AfterValidator(_stripped)]


class ProviderMultiplierResponse(BaseModel):
    """供应商倍率：``multiplier`` 是生效值，``default`` 是没有设置时的值。"""

    multiplier: float
    default: float


class ProviderMultiplierUpdate(BaseModel):
    """设置供应商倍率；``null`` 表示恢复默认值。"""

    multiplier: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None


class CreateCredentialRequest(BaseModel):
    name: _StrippedStr
    api_key: _StrippedOptStr = None
    base_url: _StrippedOptStr = None
    access_key: _StrippedOptStr = None
    secret_key: _StrippedOptStr = None
    billing_mode: BillingMode | None = None


class UpdateCredentialRequest(BaseModel):
    name: _StrippedOptStr = None
    api_key: _StrippedOptStr = None
    base_url: _StrippedOptStr = None
    access_key: _StrippedOptStr = None
    secret_key: _StrippedOptStr = None
    billing_mode: BillingMode | None = None


def _validate_provider(provider_id: str, _t: Callable[..., str]) -> None:
    """验证供应商 ID 是否存在，不存在则抛 404。"""
    if provider_id not in PROVIDER_REGISTRY:
        raise HTTPException(status_code=404, detail=_t("unknown_provider", value=provider_id))


def _submitted_secret_values(
    provider_id: str, body: CreateCredentialRequest | UpdateCredentialRequest
) -> dict[str, str | None]:
    """从请求体取出参与凭证组切换判定的密钥字段，供 create/update 共用以保持字段集一致。

    按 provider 在 `PROVIDER_REGISTRY` 中声明的 `secret_keys` 动态过滤，而非硬编码排除列表，
    与 `credential_groups` 同源、同步声明驱动。注：新增凭证字段时，除在注册表登记 `secret_keys`
    外，仍需同步给 `CreateCredentialRequest`/`UpdateCredentialRequest` 加对应字段——未加字段的
    key 会被 `hasattr` 过滤静默忽略。
    """
    meta = PROVIDER_REGISTRY[provider_id]
    return {k: getattr(body, k, None) for k in meta.secret_keys if hasattr(body, k)}


def _resolve_credential_group_switch(
    provider_id: str,
    submitted: Mapping[str, str | None],
    current: Mapping[str, str | None] | None,
    _t: Callable[..., str],
) -> set[str]:
    """判定单次提交是否触发凭证切组，返回需清空的其它组字段集合。

    切组由 ``ProviderMeta.credential_groups`` 声明驱动：
    - 单次提交的非空字段横跨多个互斥组时无法判断意图，报错拒绝（避免静默丢弃用户填入的值）；
    - 完整覆盖某一组、且该组在库内原值中原本未完整存在时，视为「切入」该组，返回其它已声明组
      的全部字段供调用方清空——消除旧组残留导致的静默沿用旧模式；
    - 完整覆盖的组在库内原本就已完整存在（存量共存行上例行轮换该组），则不算切组、不清空另一组，
      避免清掉用户未触碰的休眠凭证；
    - 未完整覆盖任何组（含未声明 credential_groups 的绝大多数 provider）时返回空集合，维持部分
      更新的保留语义。

    ``current`` 传入库内原值用于上述「切入」判定；创建端点无原值传 None（新行无可清空项，仅复用
    本函数的横跨多组拒绝校验）。
    """
    meta = PROVIDER_REGISTRY[provider_id]
    groups = meta.credential_groups
    if not groups:
        return set()
    touched = [g for g in groups if any(submitted.get(k) for k in g)]
    if len(touched) > 1:
        raise HTTPException(status_code=422, detail=_t("credential_group_ambiguous"))
    covered = meta.fully_covered_credential_groups(submitted)
    if not covered:
        return set()
    target = covered[0]
    if current is not None:
        pre_covered = {frozenset(g) for g in meta.fully_covered_credential_groups(current)}
        if frozenset(target) in pre_covered:
            return set()
    target_keys = set(target)
    return {k for group in groups for k in group if k not in target_keys}


async def _get_credential_or_404(
    repo: CredentialRepository,
    provider_id: str,
    cred_id: int,
    _t: Callable[..., str],
) -> ProviderCredential:
    """获取凭证并校验归属，不存在则抛 404。"""
    cred = await repo.get_by_id(cred_id)
    if not cred or cred.provider != provider_id:
        raise HTTPException(status_code=404, detail=_t("credentials_not_found"))
    return cred


def _cred_to_response(cred: ProviderCredential) -> CredentialResponse:
    billing_mode: BillingMode = "subscription" if cred.billing_mode == "subscription" else "metered"
    return CredentialResponse(
        id=cred.id,
        provider=cred.provider,
        name=cred.name,
        api_key_masked=mask_secret(cred.api_key) if cred.api_key else None,
        credentials_filename=Path(credentials_file).name if (credentials_file := cred.credentials_file()) else None,
        base_url=cred.base_url,
        access_key_masked=mask_secret(cred.access_key) if cred.access_key else None,
        secret_key_masked=mask_secret(cred.secret_key) if cred.secret_key else None,
        billing_mode=billing_mode,
        is_active=cred.is_active,
        created_at=dt_to_iso(cred.created_at) or "",
    )


def _vendor_metadata(provider_id: str, locale: Locale, *, fallback_name: str | None = None) -> dict[str, Any]:
    meta = PROVIDER_REGISTRY.get(provider_id)
    if meta is None or not meta.vendor_id:
        return {
            "vendor_id": provider_id,
            "vendor_name": fallback_name or provider_id,
            "vendor_icon": provider_id,
            "plan_label": None,
            "default_billing_mode": "metered",
            "site_presets": [],
            "plan_risk_hint": False,
        }
    vendor = VENDOR_REGISTRY[meta.vendor_id]
    return {
        "vendor_id": vendor.id,
        "vendor_name": translate_or(f"provider_vendor_{vendor.id}", vendor.display_name, locale),
        "vendor_icon": vendor.icon_key,
        "plan_label": translate_or(meta.plan_label_key, meta.display_name, locale) if meta.plan_label_key else None,
        "default_billing_mode": meta.default_billing_mode,
        "site_presets": [
            SitePresetResponse(
                id=preset.id,
                label=translate_or(preset.label_key, preset.id, locale),
                base_url=preset.base_url,
            )
            for preset in meta.site_presets
        ],
        "plan_risk_hint": meta.plan_risk_hint,
    }


def _build_field(
    key: str,
    required: bool,
    db_entry: dict[str, Any] | None,
) -> FieldInfo:
    """根据 key、是否必填 and DB 取出的条目，构建 FieldInfo。"""
    meta = _FIELD_META.get(key, {"label": key, "type": "text"})
    is_set = db_entry is not None and db_entry.get("is_set", False)

    field: dict[str, Any] = {
        "key": key,
        "label": meta["label"],
        "type": meta["type"],
        "required": required,
        "is_set": is_set,
    }

    if "placeholder" in meta:
        field["placeholder"] = meta["placeholder"]

    if db_entry is not None and is_set:
        if meta["type"] == "secret":
            field["value_masked"] = db_entry.get("masked", "••••")
        else:
            field["value"] = db_entry.get("value", "")
    else:
        if meta["type"] == "secret":
            field["value_masked"] = None
        else:
            field["value"] = ""

    return FieldInfo(**field)


def _video_model_caps(provider_id: str, model_id: str):
    if catalog.get_model(provider_id, model_id, media_type="video") is None:
        return None
    try:
        return builtin_video_capabilities_for_model(provider_id, model_id)
    except ValueError:
        return None


def _image_quality_options(provider_id: str, model_id: str) -> list[str]:
    """内置供应商图片模型的有效画质可选值；查不到图片调用端点时为空。"""
    try:
        return list(builtin_image_quality_options(provider_id, model_id))
    except ValueError:
        return []


@router.get("", response_model=ProvidersListResponse)
async def list_providers(
    locale: Locale,
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    """Only readiness and credential counts vary with DB state in this projection."""
    repo = CredentialRepository(session)
    active = await repo.get_active_credentials_bulk()
    counts = await repo.count_by_provider_bulk()
    state = tuple(
        (name, catalog.provider_revision(name), name in active, counts.get(name, 0)) for name in PROVIDER_REGISTRY
    )
    sponsors = tuple(_sponsor_response(preset, locale) for preset in sponsor_presets())
    return Response(_providers_json(locale, state, sponsors), media_type="application/json")


def _sponsor_response(preset: SponsorPreset, locale: str) -> SponsorPresetResponse:
    return SponsorPresetResponse(
        id=preset.id,
        display_name=preset.display_name,
        icon_key=preset.icon_key,
        url=preset.url,
        base_url=preset.base_url,
        discovery_format=preset.discovery_format,
        tagline=translate_or(preset.tagline_key, "", locale),
        benefit=translate_or(preset.benefit_key, "", locale),
        order=preset.order,
    )


@lru_cache(maxsize=8)
def _providers_json(
    locale: str,
    state: tuple[tuple[str, object | None, bool, int], ...],
    sponsors: tuple[SponsorPresetResponse, ...],
) -> bytes:
    """Cache validated bytes only. No credential objects or request state are retained."""
    providers = []
    for name, _revision, ready, count in state:
        meta = PROVIDER_REGISTRY[name]
        models: dict[str, ModelInfoResponse] = {}
        for mid, model in catalog.list_models(name).items():
            silent = VideoAudioMode.ALWAYS_OFF.value
            media_type = model.media_type
            vcaps = _video_model_caps(name, mid) if media_type == "video" else None
            audio_track = vcaps.audio_track_for_route("i2v").value if vcaps is not None else silent
            reference_route_audio_track = vcaps.audio_track_for_route("r2v").value if vcaps is not None else silent
            routes, default_route = effective_builtin_agent_protocols(
                name,
                media_type=media_type,
                model_protocols=model.agent_protocols,
                model_default=model.default_agent_protocol,
            )
            models[mid] = ModelInfoResponse(
                display_name=model.display_name,
                media_type=media_type,
                capabilities=list(model.capabilities),
                default=model.default,
                supported_durations=model.supported_durations,
                resolutions=model.resolutions,
                qualities=_image_quality_options(name, mid) if media_type == "image" else [],
                audio_track=audio_track,
                reference_route_audio_track=reference_route_audio_track,
                voice_consistency=derive_voice_consistency(
                    supports_reference_audio=vcaps is not None
                    and supports_reference_audio(vcaps, frozenset({"first_frame"})),
                    has_audio=audio_track != silent,
                    character_voice_binding=None,
                ),
                agent_protocols=list(routes),
                default_agent_protocol=default_route,
            )
        providers.append(
            ProviderSummary(
                id=name,
                display_name=translate_or(f"provider_name_{name}", meta.display_name, locale),
                description=_(f"provider_desc_{name}", locale=locale),
                status="ready" if ready else "unconfigured",
                media_types=_provider_media_types(name, (m.media_type for m in models.values())),
                capabilities=sorted({c for m in models.values() for c in m.capabilities}),
                credential_count=count,
                models=models,
                agent_protocols=list(meta.agent_protocols),
                default_agent_protocol=meta.default_agent_protocol,
                **_vendor_metadata(name, locale, fallback_name=meta.display_name),
            )
        )
    return ProvidersListResponse(providers=providers, sponsors=list(sponsors)).model_dump_json().encode()


def _provider_media_types(provider_id: str, model_media_types: Iterable[str]) -> list[str]:
    media = set(model_media_types)
    endpoint_media = {mt for mt in catalog.MEDIA_TYPES if endpoint_options(provider_id, mt)}
    if not media:
        media |= endpoint_media
    elif "decision" in endpoint_media:
        media.add("decision")
    return sorted(media)


@router.get("/video-capabilities")
async def get_model_video_capabilities(
    _t: Translator,
    video_backend: Annotated[str, Query()],
    resolution: Annotated[str | None, Query()] = None,
    uses_reference_images: Annotated[bool, Query()] = False,
):
    """无项目上下文的视频模型能力：创建向导里项目尚不存在，按候选模型直接解析。

    与 `/projects/{name}/video-capabilities` 同一条桶能力闸和模型能力解析链路，
    只是没有项目可读：`default_duration` / `generation_mode` 等项目偏好为 None。
    `duration_constraints` 由候选模型所在桶（`uses_reference_images` 为真即 r2v，否则 i2v）的视频请求
    事实给出，`resolution` 作为「覆盖分辨率」参与求值（缺省即「自动」：自定义供应商取模型默认档，其余不带分辨率）。
    裸 provider 的补全与格式校验同项目端点。
    """
    provider_id, model_id = split_video_backend_query(video_backend)
    resolver = ConfigResolver(async_session_factory)
    generation_type = "r2v" if uses_reference_images else "i2v"
    candidate_project = {f"video_provider_{generation_type}": f"{provider_id}/{model_id}"}
    try:
        return await resolve_project_video_capabilities(
            candidate_project,
            generation_type=generation_type,
            config_resolver=resolver,
            resolution_override=ResolutionOverride(resolution or None),
        )
    except VideoBucketCapabilityError as exc:
        raise BadRequestError(exc.code, **exc.params) from exc
    except VideoRequestFactsError as exc:
        raise UnprocessableError(exc.code, **exc.params) from exc
    except ModelNotInCatalogError:
        raise
    except ValueError as exc:
        logger.warning("视频模型 '%s' 能力解析失败: %s", video_backend, exc)
        raise HTTPException(
            status_code=422, detail=_t("video_model_capabilities_unresolved", value=video_backend)
        ) from exc


@router.get("/{provider_id}/config", response_model=ProviderConfigResponse)
async def get_provider_config(
    provider_id: str,
    _t: Translator,
    locale: Locale,
    session: AsyncSession = Depends(get_async_session),
) -> ProviderConfigResponse:
    """返回单个供应商的配置字段（registry 元数据与 DB 值合并）。"""
    _validate_provider(provider_id, _t)

    meta = PROVIDER_REGISTRY[provider_id]
    svc = ConfigService(session)
    db_values = await svc.get_provider_config_masked(provider_id)

    cred_repo = CredentialRepository(session)
    has_active = await cred_repo.has_active_credential(provider_id)
    status = "ready" if has_active else "unconfigured"

    fields: list[FieldInfo] = []
    fields.extend(
        _build_field(key, required=True, db_entry=db_values.get(key))
        for key in meta.required_keys
        if key not in _CREDENTIAL_KEYS
    )
    provider_media = _provider_media_types(provider_id, catalog.provider_media_types(provider_id))
    supported_workers = {f"{lane}_max_workers" for lane in provider_media}
    fields.extend(
        _build_field(key, required=False, db_entry=db_values.get(key))
        for key in meta.optional_keys
        if key not in _CREDENTIAL_KEYS and (not key.endswith("_max_workers") or key in supported_workers)
    )

    secret_keys = set(meta.secret_keys)
    secret_fields = [
        CredentialSecretField(key=key, label=_FIELD_META.get(key, {"label": key})["label"])
        for key in meta.required_keys
        if key in _CREDENTIAL_KEYS and key in secret_keys
    ]
    secret_field_groups = meta.credential_groups or ([[f.key for f in secret_fields]] if secret_fields else [])

    return ProviderConfigResponse(
        id=provider_id,
        display_name=translate_or(f"provider_name_{provider_id}", meta.display_name, locale),
        description=_t(f"provider_desc_{provider_id}"),
        status=status,
        media_types=provider_media,
        fields=fields,
        supports_base_url="base_url" in meta.optional_keys,
        secret_fields=secret_fields,
        secret_field_groups=secret_field_groups,
        default_base_url=meta.default_base_url,
        agent_protocols=list(meta.agent_protocols),
        default_agent_protocol=meta.default_agent_protocol,
        **_vendor_metadata(provider_id, locale),
    )


@router.patch("/{provider_id}/config", status_code=204, dependencies=[Depends(reject_embedded_agent)])
async def patch_provider_config(
    provider_id: str,
    body: dict[str, str | None],
    request: Request,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    """更新供应商配置。值为 null 表示删除该键。供应商倍率只经 ``PUT /{provider_id}/multiplier`` 修改。"""
    _validate_provider(provider_id, _t)
    if PROVIDER_MULTIPLIER_KEY in body:
        raise HTTPException(status_code=422, detail=_t("provider_multiplier_not_in_config"))

    svc = ConfigService(session)
    for key, value in body.items():
        if value is None:
            await svc.delete_provider_config(provider_id, key, flush=False)
        else:
            try:
                await svc.set_provider_config(provider_id, key, value, flush=False)
            except ProviderConfigValueError as exc:
                params = dict(exc.params)
                meta = _FIELD_META.get(exc.key)
                if meta is not None:
                    params["field"] = meta["label"]
                raise HTTPException(status_code=422, detail=_t(exc.code, **params)) from exc

    await seed_starter_agent(session, provider_id)
    await session.commit()

    await invalidate_provider_caches(request)

    return Response(status_code=204)


async def _validate_priced_provider(provider_id: str, session: AsyncSession, _t: Callable[..., str]) -> None:
    """倍率对内置供应商与已存在的自定义供应商开放，其余抛 404。"""
    if is_custom_provider(provider_id):
        try:
            db_id = parse_provider_id(provider_id)
        except ValueError:
            db_id = None
        if db_id is None or await CustomProviderRepository(session).get_provider(db_id) is None:
            raise HTTPException(status_code=404, detail=_t("provider_not_found"))
        return
    _validate_provider(provider_id, _t)


@router.get("/{provider_id}/multiplier", response_model=ProviderMultiplierResponse)
async def get_provider_multiplier_setting(
    provider_id: str,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> ProviderMultiplierResponse:
    """供应商倍率：乘在这个供应商全部调用的参考费用上。"""
    await _validate_priced_provider(provider_id, session, _t)
    return ProviderMultiplierResponse(
        multiplier=await get_provider_multiplier(session, provider_id),
        default=await get_default_provider_multiplier(session, provider_id),
    )


@router.put(
    "/{provider_id}/multiplier",
    response_model=ProviderMultiplierResponse,
    dependencies=[Depends(reject_embedded_agent)],
)
async def put_provider_multiplier_setting(
    provider_id: str,
    body: ProviderMultiplierUpdate,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> ProviderMultiplierResponse:
    """设置供应商倍率，只影响之后结算的调用；已记下的费用不重算。"""
    await _validate_priced_provider(provider_id, session, _t)
    await set_provider_multiplier(session, provider_id, body.multiplier)
    await session.commit()
    return ProviderMultiplierResponse(
        multiplier=await get_provider_multiplier(session, provider_id),
        default=await get_default_provider_multiplier(session, provider_id),
    )


@router.get(
    "/{provider_id}/credentials",
    response_model=CredentialListResponse,
    dependencies=[Depends(reject_embedded_agent)],
)
async def list_credentials(
    provider_id: str,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> CredentialListResponse:
    _validate_provider(provider_id, _t)
    repo = CredentialRepository(session)
    creds = await repo.list_by_provider(provider_id)
    responses = await asyncio.to_thread(lambda: [_cred_to_response(cred) for cred in creds])
    return CredentialListResponse(credentials=responses)


@router.post(
    "/{provider_id}/credentials",
    status_code=201,
    response_model=CredentialResponse,
    dependencies=[Depends(reject_embedded_agent)],
)
async def create_credential(
    provider_id: str,
    body: CreateCredentialRequest,
    request: Request,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> CredentialResponse:
    _validate_provider(provider_id, _t)
    _resolve_credential_group_switch(provider_id, _submitted_secret_values(provider_id, body), None, _t)
    repo = CredentialRepository(session)
    cred = await repo.create(
        provider=provider_id,
        name=body.name,
        api_key=body.api_key,
        base_url=body.base_url,
        access_key=body.access_key,
        secret_key=body.secret_key,
        billing_mode=body.billing_mode,
    )
    if cred.is_active:
        await seed_provider_recommendations(session, provider_id)
    await seed_starter_agent(session, provider_id)
    await session.commit()
    await record_builtin_provider(session, cred)
    await invalidate_provider_caches(request)
    return _cred_to_response(cred)


@router.patch("/{provider_id}/credentials/{cred_id}", status_code=204, dependencies=[Depends(reject_embedded_agent)])
async def update_credential(
    provider_id: str,
    cred_id: int,
    body: UpdateCredentialRequest,
    request: Request,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    _validate_provider(provider_id, _t)
    repo = CredentialRepository(session)
    cred = await _get_credential_or_404(repo, provider_id, cred_id, _t)
    submitted = _submitted_secret_values(provider_id, body)
    clear_keys = _resolve_credential_group_switch(
        provider_id,
        submitted,
        {k: getattr(cred, k, None) for k in submitted},
        _t,
    )
    kwargs: dict = {}
    if body.name is not None:
        kwargs["name"] = body.name
    if "api_key" in body.model_fields_set:
        kwargs["api_key"] = body.api_key
    if "base_url" in body.model_fields_set:
        kwargs["base_url"] = body.base_url
    if "access_key" in body.model_fields_set:
        kwargs["access_key"] = body.access_key
    if "secret_key" in body.model_fields_set:
        kwargs["secret_key"] = body.secret_key
    if body.billing_mode is not None:
        kwargs["billing_mode"] = body.billing_mode
    for key in clear_keys:
        kwargs[key] = None
    if kwargs:
        await repo.update(cred_id, **kwargs)
        changed = configuration_changed(cred, _CREDENTIAL_KEYS)
        await seed_starter_agent(session, provider_id)
        await session.commit()
        if changed:
            await record_builtin_provider(session, cred)
        if cred.is_active:
            await invalidate_provider_caches(request)
    return Response(status_code=204)


@router.delete("/{provider_id}/credentials/{cred_id}", status_code=204, dependencies=[Depends(reject_embedded_agent)])
async def delete_credential(
    provider_id: str,
    cred_id: int,
    request: Request,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    _validate_provider(provider_id, _t)
    repo = CredentialRepository(session)
    cred = await _get_credential_or_404(repo, provider_id, cred_id, _t)
    cred_path = cred.credentials_file()
    await repo.delete(cred_id)
    await session.commit()
    await invalidate_provider_caches(request)
    if cred_path:
        cred_file = Path(cred_path)
        if cred_file.is_file():  # noqa: ASYNC240 -- 凭证文件存在性检查，本地元数据
            try:
                cred_file.unlink()  # noqa: ASYNC240 -- 删除单个凭证文件，本地元数据
                logger.info("已删除凭证文件: %s", cred_file)
            except OSError:
                logger.warning("删除凭证文件失败: %s", cred_file, exc_info=True)
    return Response(status_code=204)


@router.post(
    "/{provider_id}/credentials/{cred_id}/activate",
    status_code=204,
    dependencies=[Depends(reject_embedded_agent)],
)
async def activate_credential(
    provider_id: str,
    cred_id: int,
    request: Request,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    _validate_provider(provider_id, _t)
    repo = CredentialRepository(session)
    cred = await _get_credential_or_404(repo, provider_id, cred_id, _t)
    await repo.activate(cred_id, provider_id)
    await seed_starter_agent(session, provider_id)
    await session.commit()
    await record_builtin_provider(session, cred)
    await invalidate_provider_caches(request)
    return Response(status_code=204)


def _write_vertex_credential_file(dest: Path, contents: bytes) -> None:
    """经临时文件原子落盘凭证，并在 POSIX 上收紧为仅属主可读写。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.with_suffix(".tmp")
    tmp_path.write_bytes(contents)
    # chmod 0o600 在 Windows 上只控制只读位，无法限制其他用户访问；
    # Windows 上凭证保护交给文件系统 ACL（用户级 %LOCALAPPDATA%）。
    if os.name == "posix":
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            logger.warning("无法设置临时凭证文件权限: %s", tmp_path, exc_info=True)
    os.replace(tmp_path, dest)
    if os.name == "posix":
        try:
            os.chmod(dest, 0o600)
        except OSError:
            logger.warning("无法设置凭证文件权限: %s", dest, exc_info=True)


def _write_vertex_credential_for_id(cred_id: int, contents: bytes) -> None:
    _write_vertex_credential_file(DataRootLayout.current().vertex_credential_path(cred_id), contents)


@router.post(
    "/gemini-vertex/credentials/upload",
    status_code=201,
    response_model=CredentialResponse,
    dependencies=[Depends(reject_embedded_agent)],
)
async def upload_vertex_credential(
    request: Request,
    _t: Translator,
    name: str = "Vertex Credentials",
    billing_mode: BillingMode | None = Query(default=None),
    session: AsyncSession = Depends(get_async_session),
    file: UploadFile = File(...),
) -> CredentialResponse:
    """上传 Vertex AI 服务账号 JSON 凭证文件，同时创建凭证记录。"""
    try:
        contents = await file.read(MAX_VERTEX_CREDENTIALS_BYTES + 1)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=_t("vertex_json_read_failed")) from exc

    if len(contents) > MAX_VERTEX_CREDENTIALS_BYTES:
        raise HTTPException(status_code=413, detail=_t("vertex_json_too_large"))

    try:
        payload = json.loads(contents.decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=_t("vertex_json_invalid")) from exc

    if not isinstance(payload, dict) or not payload.get("project_id"):
        raise HTTPException(status_code=400, detail=_t("vertex_json_missing_project_id"))

    repo = CredentialRepository(session)
    cred = await repo.create(provider="gemini-vertex", name=name, billing_mode=billing_mode)

    await run_sync_transaction(_write_vertex_credential_for_id, cred.id, contents)
    if cred.is_active:
        await seed_provider_recommendations(session, "gemini-vertex")

    await session.commit()
    await record_builtin_provider(session, cred)
    await invalidate_provider_caches(request)

    await session.refresh(cred)
    return await asyncio.to_thread(_cred_to_response, cred)


@router.post(
    "/{provider_id}/test",
    response_model=ConnectivityCheckResponse,
    dependencies=[Depends(reject_embedded_agent)],
)
async def check_provider_connectivity(
    provider_id: str,
    _t: Translator,
    locale: Locale,
    credential_id: int | None = None,
    session: AsyncSession = Depends(get_async_session),
) -> ConnectivityCheckResponse:
    """调用供应商只读探针验证凭证连通性。可指定 credential_id 测试特定凭证。"""
    _validate_provider(provider_id, _t)

    repo = CredentialRepository(session)
    if credential_id is not None:
        cred = await _get_credential_or_404(repo, provider_id, credential_id, _t)
    else:
        cred = await repo.get_active(provider_id)

    if cred is None:
        telemetry.provider_tested("connectivity", False, "invalid_config", 0, provider=provider_id)
        return ConnectivityCheckResponse(
            success=False,
            operation=builtin_probe_operation(provider_id),
            latency_ms=None,
            error_code="invalid_config",
            message=_t("missing_credentials"),
        )

    svc = ConfigService(session)
    config = await svc.get_provider_config(provider_id)
    await asyncio.to_thread(cred.overlay_config, config)

    if not config.get("base_url"):
        meta = PROVIDER_REGISTRY.get(provider_id)
        if meta and meta.default_base_url:
            config["base_url"] = meta.default_base_url

    result = await run_builtin_connectivity_check(provider_id, config, _t)
    if result is None:
        telemetry.provider_tested(
            "connectivity", False, "unsupported", 0, provider=provider_id, url=config.get("base_url")
        )
        names = await load_display_names_or_builtin(session, locale)
        return ConnectivityCheckResponse(
            success=False,
            operation=None,
            latency_ms=None,
            error_code="unsupported",
            message=render_message("connectivity_check_unsupported", {"provider_id": provider_id}, _t, names),
        )
    return connectivity_response_from_result(result, url=config.get("base_url"), provider=provider_id)
