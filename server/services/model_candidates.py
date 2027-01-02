"""可用于默认模型设置与辅助任务的供应商模型。"""

import logging
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from lib.backends.generation_type_buckets import (
    BucketFit,
    GenerationTypeBucket,
    builtin_model_bucket_fit,
    custom_model_bucket_fit,
)
from lib.catalog import query as catalog
from lib.config.registry import PROVIDER_REGISTRY
from lib.config.service import ConfigService
from lib.custom_provider.model_facts import builtin_text_snapshot, text_model_facts
from lib.i18n import DEFAULT_LOCALE, translate_or

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ModelCandidate:
    """一个可选模型及其任务类型桶归属，供不过滤的默认层与按桶过滤的细分层共用。"""

    option: str
    media_type: str
    fit: BucketFit
    display_name: str
    entry: str | None = None
    supports_vision: bool = False

    @property
    def provider(self) -> str:
        return self.option.split("/", 1)[0]

    @property
    def buckets(self) -> frozenset[GenerationTypeBucket]:
        return self.fit.buckets


async def enumerate_candidates(
    svc: ConfigService, session: AsyncSession, locale: str = DEFAULT_LOCALE
) -> tuple[list[ModelCandidate], dict[str, str]]:
    """列出所有可选模型（内置 ready 供应商与自定义供应商下已启用的供应商模型），并附任务类型桶归属。

    候选只来自已启用、未下线的供应商模型，默认层与任务类型桶层同受此约束（能力过滤只加在桶层）。内置供应商的这两项
    取自供应商状态的 ``disabled_models``（见 :func:`lib.catalog.builtin_models.disabled_builtin_models`）；自定义供应商
    看模型行的启用状态与所对应条目的生命周期（:func:`lib.custom_provider.default_models.model_lifecycle`）。

    供应商名与模型名走 ``translate_or``，与 ``/providers`` 目录同一条路径：有译名表的按请求
    语言成文，没有的（纯品牌名、自定义供应商用户自填的名字）原样返回 registry / DB 里的原名。
    """
    statuses = await svc.get_all_providers_status(include_models=False)
    ready_providers = {s.name: s for s in statuses if s.status == "ready"}

    candidates: list[ModelCandidate] = []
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
                ModelCandidate(
                    option=f"{provider_id}/{model_id}",
                    media_type=model_info.media_type,
                    fit=builtin_model_bucket_fit(provider_id, model_id, model_info),
                    display_name=model_info.display_name,
                    supports_vision=model_info.media_type == "text"
                    and builtin_text_snapshot(provider_id, model_id).effective.get("image_input") is True,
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
                ModelCandidate(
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
                    supports_vision=endpoint_spec.media_type == "text"
                    and text_model_facts(
                        model.model_id,
                        model.capability_overrides,
                        endpoint=endpoint_spec.text_description(),
                        entry_binding=model.entry_binding,
                    ).image_input
                    is True,
                    entry=entry.key.ref if entry is not None else None,
                )
            )
            if pid not in provider_names and model.provider_id in provider_name_map:
                provider_names[pid] = provider_name_map[model.provider_id]
    except Exception:
        logger.warning("Failed to enumerate custom provider candidates", exc_info=True)

    from server.agent_runtime.image_adapters import list_agent_image_candidates

    agent_candidates, agent_names = await list_agent_image_candidates(session, locale)
    candidates.extend(agent_candidates)
    provider_names.update(agent_names)
    return candidates, provider_names
