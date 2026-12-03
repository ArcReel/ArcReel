"""Agent Anthropic 凭证 + 预设供应商目录 API。

路由前缀: /api/v1/agent
"""

from __future__ import annotations

import logging
from typing import Literal, NoReturn

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import ReasoningEffort
from lib.agent.agent_provider_catalog import CUSTOM_SENTINEL_ID, get_preset, list_presets
from lib.agent.credential_tiers import Tier, tier_statuses
from lib.agent.session_config import (
    InvalidAgentCredentialSelectionError,
    InvalidAgentReasoningEffortError,
    MissingAgentCredentialError,
    UnsupportedAgentReasoningEffortError,
    clear_agent_session_defaults,
    evaluate_agent_model_capability,
    resolve_agent_session_defaults,
    resolve_switch_target,
    save_agent_session_defaults,
)
from lib.catalog import query as catalog
from lib.config.anthropic_probe import DiagnosisCode, run_test
from lib.config.anthropic_probe import ProbeResult as ProbeResultDC
from lib.config.anthropic_probe import TestConnectionResponse as TestConnectionResponseDC
from lib.config.repository import SystemSettingRepository, mask_secret
from lib.config.url_utils import InvalidAnthropicBaseUrlError, validate_anthropic_base_url
from lib.db import get_async_session
from lib.db.base import dt_to_iso
from lib.db.models.agent_credential import AgentAnthropicCredential
from lib.db.repositories.agent_credential_repo import AgentCredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.infra.api_errors import BadRequestError, UnprocessableError
from server.i18n import Translator

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agent", tags=["Agent 配置"])


class PresetProviderResponse(BaseModel):
    id: str
    display_name: str
    icon_key: str
    messages_url: str
    discovery_url: str | None
    default_model: str
    suggested_models: list[str]
    docs_url: str | None
    api_key_url: str | None
    notes: str | None
    api_key_pattern: str | None
    is_recommended: bool


class PresetProvidersResponse(BaseModel):
    providers: list[PresetProviderResponse]
    custom_sentinel_id: str


@router.get("/preset-providers", response_model=PresetProvidersResponse)
async def list_preset_providers(_t: Translator) -> PresetProvidersResponse:
    return PresetProvidersResponse(
        providers=[
            PresetProviderResponse(
                id=p.id,
                display_name=p.display_name,
                icon_key=p.icon_key,
                messages_url=p.messages_url,
                discovery_url=p.discovery_url,
                default_model=p.default_model,
                suggested_models=list(p.suggested_models),
                docs_url=p.docs_url,
                api_key_url=p.api_key_url,
                notes=_t(p.notes_i18n_key) if p.notes_i18n_key else None,
                api_key_pattern=p.api_key_pattern,
                is_recommended=p.is_recommended,
            )
            for p in list_presets()
        ],
        custom_sentinel_id=CUSTOM_SENTINEL_ID,
    )


class TierStatusResponse(BaseModel):
    """一个档位的定价状态，按当前目录现查。``model_name`` 为 None 表示档位留空、由 CLI 决定调用的模型。"""

    tier: Tier
    model_name: str | None
    entry_display_name: str | None
    manually_bound: bool
    binding_stale: bool
    priced: bool


class CredentialResponse(BaseModel):
    id: int
    preset_id: str
    display_name: str
    icon_key: str | None
    base_url: str
    api_key_masked: str
    model: str | None
    haiku_model: str | None
    sonnet_model: str | None
    opus_model: str | None
    subagent_model: str | None
    multiplier: float
    tiers: list[TierStatusResponse]
    is_active: bool
    created_at: str | None


class CredentialListResponse(BaseModel):
    credentials: list[CredentialResponse]


class CreateCredentialRequest(BaseModel):
    preset_id: str
    display_name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    from_custom_provider_id: int | None = None
    model: str | None = None
    haiku_model: str | None = None
    sonnet_model: str | None = None
    opus_model: str | None = None
    subagent_model: str | None = None
    multiplier: float = Field(default=1.0, ge=0, allow_inf_nan=False)
    tier_bindings: dict[Tier, str | None] | None = None
    activate: bool | None = None


class UpdateCredentialRequest(BaseModel):
    display_name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None
    haiku_model: str | None = None
    sonnet_model: str | None = None
    opus_model: str | None = None
    subagent_model: str | None = None
    multiplier: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    tier_bindings: dict[Tier, str | None] | None = None


class TierBindingRequest(BaseModel):
    """给一个档位选择模型条目：「模型厂商/官方模型名」，须是目录里当前存在的文本模型条目。"""

    entry_binding: str


def _cred_to_response(cred: AgentAnthropicCredential, settings: dict[str, str]) -> CredentialResponse:
    """``settings`` 是系统设置，凭证上留空的档位以其中的旧值兜底（与注入会话的环境变量一致）。"""
    preset = get_preset(cred.preset_id) if cred.preset_id != CUSTOM_SENTINEL_ID else None
    return CredentialResponse(
        id=cred.id,
        preset_id=cred.preset_id,
        display_name=cred.display_name,
        icon_key=preset.icon_key if preset else None,
        base_url=cred.base_url,
        api_key_masked=mask_secret(cred.api_key),
        model=cred.model,
        haiku_model=cred.haiku_model,
        sonnet_model=cred.sonnet_model,
        opus_model=cred.opus_model,
        subagent_model=cred.subagent_model,
        multiplier=cred.multiplier,
        tiers=[
            TierStatusResponse(
                tier=status.tier,
                model_name=status.model_name,
                entry_display_name=status.entry_display_name,
                manually_bound=status.manually_bound,
                binding_stale=status.binding_stale,
                priced=status.priced,
            )
            for status in tier_statuses(cred, settings)
        ],
        is_active=cred.is_active,
        created_at=dt_to_iso(cred.created_at),
    )


def _validated_tier_bindings(bindings: dict[Tier, str | None] | None, _t: Translator) -> dict[Tier, str | None]:
    """写入侧校验：新给出的绑定必须指向目录里现有的文本条目。

    只校验这次提交的值；已存的绑定不会随保存回传（按档位合并），所绑条目下架后不会堵住与它无关的编辑。
    """
    validated: dict[Tier, str | None] = {}
    for tier, ref in (bindings or {}).items():
        ref = (ref or "").strip() or None
        if ref is not None and catalog.find_bound_entry(ref, "text") is None:
            raise HTTPException(status_code=422, detail=_t("agent_tier_binding_invalid"))
        validated[tier] = ref
    return validated


def _normalized_base_url(raw: str, _t: Translator) -> str:
    """入库前归一 + 校验：存储值即 Claude CLI 的调用值。

    错误文案固定，不回显输入——地址里可能带着用户误填的 api_key。
    """
    try:
        return validate_anthropic_base_url(raw)
    except InvalidAnthropicBaseUrlError as exc:
        raise HTTPException(status_code=422, detail=_t("agent_base_url_invalid")) from exc


async def _resolve_key_source(
    body: CreateCredentialRequest, _t: Translator, session: AsyncSession
) -> tuple[str, str | None]:
    """确定新凭证的 (api_key, 待归一的 base_url)。

    给出 from_custom_provider_id 时密钥取自该供应商，请求未带 base_url 则沿用供应商的地址；
    否则密钥取自请求体。两种来源不可同时给出。
    """
    if body.from_custom_provider_id is None:
        if not body.api_key:
            raise HTTPException(status_code=422, detail=_t("agent_api_key_required"))
        return body.api_key, body.base_url
    if body.api_key is not None:
        raise HTTPException(status_code=422, detail=_t("agent_api_key_source_conflict"))
    provider = await CustomProviderRepository(session).get_provider(body.from_custom_provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail=_t("provider_not_found"))
    if not provider.api_key:
        raise HTTPException(status_code=422, detail=_t("agent_import_provider_no_key"))
    return provider.api_key, body.base_url or provider.base_url


@router.get("/credentials", response_model=CredentialListResponse)
async def list_credentials(
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> CredentialListResponse:
    repo = AgentCredentialRepository(session)
    creds = await repo.list_for_user()
    settings = await SystemSettingRepository(session).get_all()
    return CredentialListResponse(credentials=[_cred_to_response(c, settings) for c in creds])


@router.post("/credentials", response_model=CredentialResponse, status_code=201)
async def create_credential(
    body: CreateCredentialRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> CredentialResponse:
    api_key, requested_base_url = await _resolve_key_source(body, _t, session)
    if body.preset_id != CUSTOM_SENTINEL_ID:
        preset = get_preset(body.preset_id)
        if preset is None:
            raise HTTPException(status_code=422, detail=_t("agent_preset_unknown", preset_id=body.preset_id))
        base_url = _normalized_base_url(requested_base_url, _t) if requested_base_url else preset.messages_url
        display_name = body.display_name or preset.display_name
        model = body.model or preset.default_model
    else:
        if not requested_base_url:
            raise HTTPException(status_code=422, detail=_t("agent_base_url_required_custom"))
        base_url = _normalized_base_url(requested_base_url, _t)
        display_name = body.display_name or "Custom"
        model = body.model

    bindings = _validated_tier_bindings(body.tier_bindings, _t)
    repo = AgentCredentialRepository(session)
    cred = await repo.create(
        preset_id=body.preset_id,
        display_name=display_name,
        base_url=base_url,
        api_key=api_key,
        model=model,
        haiku_model=body.haiku_model,
        sonnet_model=body.sonnet_model,
        opus_model=body.opus_model,
        subagent_model=body.subagent_model,
        multiplier=body.multiplier,
        tier_bindings={tier: ref for tier, ref in bindings.items() if ref is not None},
    )
    should_activate = body.activate is True
    if body.activate is None:
        existing_active = await repo.get_active()
        if existing_active is None:
            should_activate = True
    if should_activate:
        await repo.set_active(cred.id)
    await session.commit()
    await session.refresh(cred)
    return _cred_to_response(cred, await SystemSettingRepository(session).get_all())


@router.patch("/credentials/{cred_id}", response_model=CredentialResponse)
async def update_credential(
    cred_id: int,
    body: UpdateCredentialRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> CredentialResponse:
    repo = AgentCredentialRepository(session)
    fields = body.model_dump(exclude_unset=True)
    for required in ("display_name", "base_url", "api_key", "multiplier"):
        if fields.get(required) is None:
            fields.pop(required, None)
    binding_changes = _validated_tier_bindings(fields.pop("tier_bindings", None), _t)
    if "base_url" in fields:
        fields["base_url"] = _normalized_base_url(fields["base_url"], _t)
    if not fields and not binding_changes:
        raise HTTPException(status_code=400, detail=_t("agent_no_fields_to_update"))
    cred = await repo.update(cred_id, **fields)
    if cred is not None and binding_changes:
        cred = await repo.merge_tier_bindings(cred_id, binding_changes)
    if cred is None:
        raise HTTPException(status_code=404, detail=_t("agent_credential_not_found"))
    await session.commit()
    return _cred_to_response(cred, await SystemSettingRepository(session).get_all())


@router.put("/credentials/{cred_id}/tiers/{tier}/binding", response_model=CredentialResponse)
async def bind_tier(
    cred_id: int,
    tier: Tier,
    body: TierBindingRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> CredentialResponse:
    """为单个档位选择模型条目。绑定只存在凭证上，不修改条目，也不影响条目的官方同步。"""
    changes = _validated_tier_bindings({tier: body.entry_binding}, _t)
    if changes[tier] is None:
        raise HTTPException(status_code=422, detail=_t("agent_tier_binding_invalid"))
    cred = await AgentCredentialRepository(session).merge_tier_bindings(cred_id, changes)
    if cred is None:
        raise HTTPException(status_code=404, detail=_t("agent_credential_not_found"))
    await session.commit()
    return _cred_to_response(cred, await SystemSettingRepository(session).get_all())


@router.delete("/credentials/{cred_id}/tiers/{tier}/binding", response_model=CredentialResponse)
async def unbind_tier(
    cred_id: int,
    tier: Tier,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> CredentialResponse:
    """解除单个档位的绑定，回到按模型名自动对应；档位本来没有绑定时也成功。"""
    cred = await AgentCredentialRepository(session).merge_tier_bindings(cred_id, {tier: None})
    if cred is None:
        raise HTTPException(status_code=404, detail=_t("agent_credential_not_found"))
    await session.commit()
    return _cred_to_response(cred, await SystemSettingRepository(session).get_all())


@router.delete("/credentials/{cred_id}", status_code=204)
async def delete_credential(
    cred_id: int,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> None:
    repo = AgentCredentialRepository(session)
    try:
        deleted = await repo.delete(cred_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=_t("agent_cannot_delete_active")) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=_t("agent_credential_not_found"))
    await session.commit()


class ActivateResponse(BaseModel):
    active_id: int


def raise_unsupported_agent_effort(exc: UnsupportedAgentReasoningEffortError) -> NoReturn:
    """将已知模型不支持指定推理强度的领域异常统一转为 422 翻译错误。"""
    if exc.allowed:
        raise UnprocessableError(
            "agent_reasoning_effort_unsupported_with_allowed",
            model=exc.model,
            effort=exc.effort,
            allowed=", ".join(exc.allowed),
        ) from exc
    raise UnprocessableError(
        "agent_reasoning_effort_unsupported_none",
        model=exc.model,
        effort=exc.effort,
    ) from exc


@router.post("/credentials/{cred_id}/activate", response_model=ActivateResponse)
async def activate_credential(
    cred_id: int,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> ActivateResponse:
    repo = AgentCredentialRepository(session)
    prev_active = await repo.get_active()
    try:
        await repo.set_active(cred_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=_t("agent_credential_not_found")) from exc
    if prev_active is None or prev_active.id != cred_id:
        await clear_agent_session_defaults(session)
    await session.commit()
    return ActivateResponse(active_id=cred_id)


class AgentSessionDefaultsResponse(BaseModel):
    credential_id: int | None
    model: str | None
    reasoning_effort: ReasoningEffort | None
    reasoning_efforts_known: bool
    allowed_reasoning_efforts: list[ReasoningEffort]
    hide_reasoning_effort: bool
    reasoning_effort_reset: bool = False
    reasoning_effort_reset_from: ReasoningEffort | None = None


class UpdateAgentSessionDefaultsRequest(BaseModel):
    credential_id: int | None = None
    model: str | None = Field(default=None, max_length=128)
    reasoning_effort: str | None = Field(default=None, max_length=32)


class AgentModelCapabilitiesResponse(BaseModel):
    credential_id: int | None
    model: str | None
    effective_model: str | None
    entry_display_name: str | None
    reasoning_efforts_known: bool
    allowed_reasoning_efforts: list[ReasoningEffort]
    hide_reasoning_effort: bool


@router.get("/session-defaults", response_model=AgentSessionDefaultsResponse)
async def get_agent_session_defaults(
    session: AsyncSession = Depends(get_async_session),
) -> AgentSessionDefaultsResponse:
    config, cap, _cred = await resolve_agent_session_defaults(session)
    return AgentSessionDefaultsResponse(
        credential_id=config.credential_id,
        model=config.model,
        reasoning_effort=config.reasoning_effort,
        reasoning_efforts_known=cap.reasoning_efforts_known,
        allowed_reasoning_efforts=list(cap.allowed_reasoning_efforts),
        hide_reasoning_effort=cap.hide_reasoning_effort,
    )


@router.put("/session-defaults", response_model=AgentSessionDefaultsResponse)
async def update_agent_session_defaults(
    body: UpdateAgentSessionDefaultsRequest,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> AgentSessionDefaultsResponse:
    current, _cap, _cred = await resolve_agent_session_defaults(session)
    try:
        resolved = await resolve_switch_target(
            session,
            current,
            credential_id_provided="credential_id" in body.model_fields_set,
            credential_id=body.credential_id,
            model_provided="model" in body.model_fields_set,
            model=body.model,
            reasoning_effort_provided="reasoning_effort" in body.model_fields_set,
            reasoning_effort=body.reasoning_effort,
        )
    except MissingAgentCredentialError as exc:
        raise HTTPException(status_code=404, detail=_t("agent_credential_not_found")) from exc
    except InvalidAgentCredentialSelectionError as exc:
        raise BadRequestError("request_invalid") from exc
    except InvalidAgentReasoningEffortError as exc:
        raise UnprocessableError("reasoning_effort_invalid", value=exc.value) from exc
    except UnsupportedAgentReasoningEffortError as exc:
        raise_unsupported_agent_effort(exc)

    await save_agent_session_defaults(session, resolved.config)
    await session.commit()
    return AgentSessionDefaultsResponse(
        credential_id=resolved.config.credential_id,
        model=resolved.config.model,
        reasoning_effort=resolved.config.reasoning_effort,
        reasoning_efforts_known=resolved.capability.reasoning_efforts_known,
        allowed_reasoning_efforts=list(resolved.capability.allowed_reasoning_efforts),
        hide_reasoning_effort=resolved.capability.hide_reasoning_effort,
        reasoning_effort_reset=resolved.reasoning_effort_reset,
        reasoning_effort_reset_from=resolved.reasoning_effort_reset_from,
    )


@router.get("/model-capabilities", response_model=AgentModelCapabilitiesResponse)
async def get_agent_model_capabilities(
    _t: Translator,
    credential_id: int | None = None,
    model: str | None = None,
    session: AsyncSession = Depends(get_async_session),
) -> AgentModelCapabilitiesResponse:
    cred = None
    if credential_id is not None:
        cred = await AgentCredentialRepository(session).get(credential_id)
        if cred is None:
            raise HTTPException(status_code=404, detail=_t("agent_credential_not_found"))
    settings = await SystemSettingRepository(session).get_all()
    cap = evaluate_agent_model_capability(cred, model, settings)
    return AgentModelCapabilitiesResponse(
        credential_id=credential_id,
        model=(model or "").strip() or None,
        effective_model=cap.effective_model,
        entry_display_name=cap.entry_display_name,
        reasoning_efforts_known=cap.reasoning_efforts_known,
        allowed_reasoning_efforts=list(cap.allowed_reasoning_efforts),
        hide_reasoning_effort=cap.hide_reasoning_effort,
    )


class ProbeResultModel(BaseModel):
    success: bool
    status_code: int | None
    latency_ms: int | None
    error: str | None


class SuggestionModel(BaseModel):
    kind: Literal["check_api_key", "run_discovery", "see_docs"]
    suggested_value: str | None = None


class TestConnectionResponseModel(BaseModel):
    overall: Literal["ok", "fail"]
    messages_probe: ProbeResultModel | None
    diagnosis: str | None
    suggestion: SuggestionModel | None
    messages_url: str


class TestConnectionRequest(BaseModel):
    preset_id: str | None = None
    base_url: str | None = None
    api_key: str
    model: str | None = None


def _serialize_probe(p: ProbeResultDC | None) -> ProbeResultModel | None:
    if p is None:
        return None
    return ProbeResultModel(success=p.success, status_code=p.status_code, latency_ms=p.latency_ms, error=p.error)


def _serialize_test_response(r: TestConnectionResponseDC) -> TestConnectionResponseModel:
    return TestConnectionResponseModel(
        overall=r.overall,
        messages_probe=_serialize_probe(r.messages_probe),
        diagnosis=r.diagnosis.value if isinstance(r.diagnosis, DiagnosisCode) else None,
        suggestion=SuggestionModel(kind=r.suggestion.kind, suggested_value=r.suggestion.suggested_value)
        if r.suggestion
        else None,
        messages_url=r.messages_url,
    )


async def _run_and_serialize(
    *,
    preset_id: str | None,
    base_url: str | None,
    api_key: str,
    model: str | None,
    _t: Translator,
) -> TestConnectionResponseModel:
    try:
        result = await run_test(preset_id=preset_id, base_url=base_url, api_key=api_key, model=model)
    except InvalidAnthropicBaseUrlError as exc:
        raise HTTPException(status_code=422, detail=_t("agent_base_url_invalid")) from exc
    except ValueError as exc:
        raise UnprocessableError("agent_test_validation_error").with_diagnostic(str(exc)) from exc
    return _serialize_test_response(result)


@router.post("/test-connection", response_model=TestConnectionResponseModel)
async def run_draft_connection_test(
    body: TestConnectionRequest,
    _t: Translator,
) -> TestConnectionResponseModel:
    return await _run_and_serialize(
        preset_id=body.preset_id,
        base_url=body.base_url,
        api_key=body.api_key,
        model=body.model,
        _t=_t,
    )


@router.post("/credentials/{cred_id}/test", response_model=TestConnectionResponseModel)
async def run_credential_test(
    cred_id: int,
    _t: Translator,
    session: AsyncSession = Depends(get_async_session),
) -> TestConnectionResponseModel:
    repo = AgentCredentialRepository(session)
    cred = await repo.get(cred_id)
    if cred is None:
        raise HTTPException(status_code=404, detail=_t("agent_credential_not_found"))
    return await _run_and_serialize(
        preset_id=cred.preset_id,
        base_url=cred.base_url,
        api_key=cred.api_key,
        model=cred.model,
        _t=_t,
    )
