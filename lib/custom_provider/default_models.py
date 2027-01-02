"""自定义供应商调用哪一个模型：请求的模型能否直接使用、默认模型的按桶解析 —— 默认回退与解析期能力闸共用一份过滤。

默认模型是按任务类型桶分槽的：保存期的唯一性检查（``server/routers/providers/custom_providers.py``
``_check_unique_defaults``）按 image 能力集判互斥，t2i 与 i2i 各设一个默认是放行的，故
「provider + media_type」只定位到一组候选行，挑哪一行须再带上桶。桶归属一律经
``lib.backends.generation_type_buckets.custom_model_buckets`` 判，不在此另写一份能力解读。

桶未知（视频侧不定桶解析、text / audio 无桶）时不过滤：这些 media_type 的默认在保存期就是
同一 media_type 至多一个，候选恒不超过一行。

生命周期与内置供应商共用一个读模型（``lib.catalog.lifecycle``，ADR 0013）：供应商模型按条目绑定或名字对应到
条目（``lib.custom_provider.model_facts.model_entry``），条目已下线的模型不作默认、不进候选；显式引用了它就报下线错误，
不回退到默认模型。
"""

from typing import TYPE_CHECKING

from lib.backends.generation_type_buckets import (
    BUCKETS_BY_MEDIA_TYPE,
    GenerationTypeBucket,
    custom_model_buckets,
)
from lib.backends.providers import make_provider_id
from lib.catalog.lifecycle import Lifecycle, entry_lifecycle
from lib.config.recommended_models import DEFAULT_MODEL_SEED_ORDER, seed_default_model_if_empty
from lib.custom_provider.endpoint_resolution import resolve_endpoint_spec, resolve_endpoint_specs_bulk
from lib.custom_provider.model_facts import model_entry
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from lib.custom_provider.endpoints import EndpointSpec
    from lib.db.models.custom_provider import CustomProviderModel


def model_lifecycle(model: CustomProviderModel, media_type: str) -> Lifecycle:
    """供应商模型所对应条目在今天的生命周期；``media_type`` 取调用端点的媒体类型。对应不上条目时为可用。"""
    return entry_lifecycle(model_entry(model.model_id, media_type, model.entry_binding))


def callable_models(models: list[CustomProviderModel], media_type: str) -> list[CustomProviderModel]:
    """滤掉条目已下线的模型行，保持入参顺序：默认模型与候选只来自其余的行。"""
    return [model for model in models if not model_lifecycle(model, media_type).discontinued]


async def model_buckets(session: AsyncSession, model: CustomProviderModel) -> frozenset[GenerationTypeBucket]:
    """模型行具备的任务类型桶；端点已下线 / 解析不出时空集（候选宁缺勿滥）。"""
    try:
        endpoint_spec = await resolve_endpoint_spec(model.endpoint, CustomEndpointRepository(session).get)
    except ValueError:
        endpoint_spec = None
    return _buckets_for_endpoint(model, endpoint_spec)


def _buckets_for_endpoint(
    model: CustomProviderModel, endpoint_spec: EndpointSpec | None
) -> frozenset[GenerationTypeBucket]:
    return custom_model_buckets(
        endpoint=model.endpoint,
        model_id=model.model_id,
        capability_overrides=model.capability_overrides,
        endpoint_spec=endpoint_spec,
        entry_binding=model.entry_binding,
    )


async def filter_by_bucket(
    session: AsyncSession,
    models: list[CustomProviderModel],
    generation_type: str | None,
) -> list[CustomProviderModel]:
    """保留具备该桶的模型行，保持入参顺序；``generation_type`` 为 None 时原样返回。"""
    if generation_type is None:
        return models
    specs = await resolve_endpoint_specs_bulk(session, (model.endpoint for model in models))
    return [model for model in models if generation_type in _buckets_for_endpoint(model, specs.get(model.endpoint))]


async def resolve_default_model(
    session: AsyncSession,
    *,
    provider_id: str,
    db_id: int,
    media_type: str,
    generation_type: str | None = None,
) -> CustomProviderModel:
    """取该供应商在该 media_type × 桶上唯一的默认已启用模型；条目已下线的默认模型跳过，按没有设默认处理。

    零行与多行都 fail loud：挑不出唯一那一行时静默取其中之一等于静默换模型，而多行只在
    「该桶配了两个默认」这种保存期本该拦住的状态下出现。

    Raises:
        ValueError: 没有默认模型，或该桶有多个默认模型。
    """
    candidates = await CustomProviderRepository(session).list_default_models(db_id, media_type)
    candidates = await filter_by_bucket(session, callable_models(candidates, media_type), generation_type)
    label = f"{generation_type} {media_type}" if generation_type is not None else media_type
    if not candidates:
        raise ValueError(f"自定义供应商 {provider_id} 没有默认 {label} 模型")
    if len(candidates) > 1:
        conflict = ", ".join(model.model_id for model in candidates)
        raise ValueError(f"自定义供应商 {provider_id} 有多个默认 {label} 模型：{conflict}")
    return candidates[0]


async def seed_custom_provider_defaults(session: AsyncSession, provider_id: int) -> None:
    """保存自定义模型后按供应商内的默认标记、添加顺序选取各媒体类型或用途桶的首个可用模型。

    该媒体类型下所有可用桶命中同一个模型时写入媒体全局默认值；不同桶命中不同模型（例如
    ``openai-images-generations`` 与 ``openai-images-edits`` 分拆配置）时分别补齐空缺的用途层，
    避免用单用途模型占住全局默认而阻塞另一用途。
    """
    rows = await CustomProviderRepository(session).list_models(provider_id)
    specs = await resolve_endpoint_specs_bulk(
        session, (row.endpoint for row in rows if row.is_enabled and row.model_id.strip())
    )
    unbucketed_picks: dict[str, str] = {}
    bucket_picks: dict[str, dict[GenerationTypeBucket, str]] = {}
    for row in sorted(rows, key=lambda row: not row.is_default):
        if not row.is_enabled or not row.model_id.strip():
            continue
        spec = specs.get(row.endpoint)
        if spec is None:
            continue
        media_type = spec.media_type
        if media_type not in DEFAULT_MODEL_SEED_ORDER or model_lifecycle(row, media_type).discontinued:
            continue
        buckets = BUCKETS_BY_MEDIA_TYPE.get(media_type)
        if buckets is None:
            unbucketed_picks.setdefault(media_type, row.model_id)
            continue
        supported = _buckets_for_endpoint(row, spec)
        if not supported:
            continue
        picked = bucket_picks.setdefault(media_type, {})
        for bucket in buckets:
            if bucket in supported and bucket not in picked:
                picked[bucket] = row.model_id

    provider_key = make_provider_id(provider_id)
    for media_type in DEFAULT_MODEL_SEED_ORDER:
        buckets = BUCKETS_BY_MEDIA_TYPE.get(media_type)
        if buckets is None:
            if model := unbucketed_picks.get(media_type):
                await seed_default_model_if_empty(session, media_type, provider_key, model)
            continue
        picked = bucket_picks.get(media_type)
        if not picked:
            continue
        if len(set(picked.values())) == 1:
            await seed_default_model_if_empty(session, media_type, provider_key, next(iter(picked.values())))
            continue
        for bucket in buckets:
            if model := picked.get(bucket):
                await seed_default_model_if_empty(session, media_type, provider_key, model, bucket=bucket)
