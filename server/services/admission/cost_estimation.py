"""按请求事实估算视频和图片生成费用。"""

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from lib.backends.image_backends.base import ImageRequestFacts
from lib.backends.image_capabilities import (
    builtin_image_quality_options,
    custom_image_quality_options,
    effective_image_quality,
)
from lib.backends.image_usage import estimate_builtin_image_usage
from lib.billing.catalog_pricing import is_builtin_provider, price_builtin_call
from lib.billing.metering import Priced
from lib.billing.multipliers import get_provider_multiplier
from lib.config.resolver import ConfigResolver, project_image_quality
from lib.custom_provider import is_custom_provider, parse_provider_id
from lib.custom_provider.metering import CustomPriceSource, load_custom_price_source
from lib.db.engine import AsyncSessionFactory
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomModelPricing, CustomProviderRepository
from lib.generation.video_request_facts import VideoRequestCostFacts
from lib.video_runtime.builtin import builtin_video_metered_usage

logger = logging.getLogger(__name__)

CostBreakdown = dict[str, float]


@dataclass(frozen=True, slots=True)
class BatchCostEstimate:
    """一整批生成的预估费用：只合计已定价的部分，另数出算不出价的项数。

    ``total`` 按币种分开；``unpriced_count`` 不为 0 时，``total`` 低于这批的真实费用，界面据此提示，
    不把偏低的合计当作整批的价。
    """

    total: CostBreakdown
    unpriced_count: int
    lane_quotes: dict[ImageLane, tuple[float, str] | None] = field(default_factory=dict)

    def image_price(self, lane: ImageLane) -> dict[str, object]:
        quote = self.lane_quotes[lane]
        if quote is None:
            return {"estimated_cost": None, "billing_mode": "metered"}
        amount, currency = quote
        return {
            "estimated_cost": {currency: amount} if currency else None,
            "billing_mode": "metered" if currency else "subscription",
        }

    def to_payload(self) -> dict[str, object]:
        """批量预览端点里的两个字段；没有任何已定价的项时 ``estimated_cost`` 为 ``None``。"""

        return {"estimated_cost": self.total or None, "unpriced_count": self.unpriced_count}


@dataclass(frozen=True, slots=True)
class VideoRequestQuote:
    """一次视频请求按当前价格的报价；``amount`` 为 ``None`` 时按 ``billing_mode`` 区分订阅包含与未定价。"""

    amount: float | None
    currency: str | None
    provider_id: str
    model_id: str
    request_duration_seconds: int
    unpriced_reason: str | None = None
    billing_mode: str = "metered"
    api_equivalent_amount: float | None = None

    def to_payload(self) -> dict[str, object]:
        return {
            "amount": self.amount,
            "currency": self.currency,
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "request_duration_seconds": self.request_duration_seconds,
            "unpriced_reason": self.unpriced_reason,
            "billing_mode": self.billing_mode,
            "api_equivalent_amount": self.api_equivalent_amount,
        }


@dataclass(frozen=True, slots=True)
class VideoPriceSource:
    """视频报价要读库的三项：供应商倍率、计费平面，以及自定义供应商模型的报价来源（内置供应商为 ``None``）。"""

    custom: CustomPriceSource | None
    provider_multiplier: float
    billing_mode: str = "metered"


async def resolve_provider_billing_mode(session: AsyncSession, provider_id: str) -> str:
    """查询供应商当前生效的计费平面（``metered`` / ``subscription``）。"""
    if is_builtin_provider(provider_id):
        cred = await CredentialRepository(session).get_active(provider_id)
        if cred is not None:
            return "subscription" if cred.billing_mode == "subscription" else "metered"
        from lib.config.registry import PROVIDER_REGISTRY

        spec = PROVIDER_REGISTRY.get(provider_id)
        return "subscription" if spec is not None and spec.default_billing_mode == "subscription" else "metered"
    if is_custom_provider(provider_id):
        try:
            cp = await CustomProviderRepository(session).get_provider(parse_provider_id(provider_id))
        except ValueError:
            cp = None
        return "subscription" if cp is not None and cp.billing_mode == "subscription" else "metered"
    return "metered"


async def load_video_price_source(session: AsyncSession, provider_id: str, model_id: str) -> VideoPriceSource:
    """读一个视频模型报价所需的价格来源与计费平面，与结算同一组读取。"""
    return VideoPriceSource(
        custom=await load_custom_price_source(session, provider_id, model_id),
        provider_multiplier=await get_provider_multiplier(session, provider_id),
        billing_mode=await resolve_provider_billing_mode(session, provider_id),
    )


def quote_video_request_from_price(facts: VideoRequestCostFacts, source: VideoPriceSource) -> VideoRequestQuote:
    """按与结算同一个目录查询与计算器给一次视频请求报价；订阅平面不计现金成本也不记未定价。"""
    is_subscription = source.billing_mode == "subscription"
    if is_builtin_provider(facts.provider_id):
        usage = builtin_video_metered_usage(facts.provider_id, facts.model_id, facts.provider_request())
        cost = price_builtin_call(
            provider=facts.provider_id,
            model=facts.model_id,
            media_type="video",
            requests=(usage,),
            provider_multiplier=1.0 if is_subscription else source.provider_multiplier,
            model_multiplier=1.0 if is_subscription else None,
            estimate=True,
        )
    else:
        custom = source.custom or CustomPriceSource(CustomModelPricing())
        usage = custom.video_usage(facts.model_id, facts.provider_request())
        if is_subscription:
            from lib.billing.catalog_pricing import price_custom_call

            cost = price_custom_call(
                model=facts.model_id,
                media_type="video",
                entry_binding=custom.pricing.entry_binding,
                requests=(usage,),
                provider_multiplier=1.0,
                model_multiplier=1.0,
                estimate=True,
            )
        else:
            cost = custom.price(
                model=facts.model_id,
                media_type="video",
                requests=(usage,),
                provider_multiplier=source.provider_multiplier,
                estimate=True,
            )
    duration = usage.dimensions.get("duration")
    req_duration = duration if type(duration) is int and duration > 0 else facts.duration_seconds
    if is_subscription:
        equiv = round(cost.amount, 6) if isinstance(cost, Priced) else None
        currency = cost.currency if isinstance(cost, Priced) else None
        return VideoRequestQuote(
            amount=None,
            currency=currency,
            provider_id=facts.provider_id,
            model_id=facts.model_id,
            request_duration_seconds=req_duration,
            unpriced_reason=None,
            billing_mode="subscription",
            api_equivalent_amount=equiv,
        )
    if isinstance(cost, Priced):
        amount, currency, reason = round(cost.amount, 6), cost.currency, None
    else:
        amount, currency, reason = None, None, str(cost.reason)
    return VideoRequestQuote(
        amount=amount,
        currency=currency,
        provider_id=facts.provider_id,
        model_id=facts.model_id,
        request_duration_seconds=req_duration,
        unpriced_reason=reason,
        billing_mode="metered",
    )


async def quote_video_request(
    facts: VideoRequestCostFacts,
    session_factory: AsyncSessionFactory,
) -> VideoRequestQuote | None:
    """读取当前价格来源，给一次视频请求报价；读库失败或调用通道认不出请求时返回 ``None``。"""

    try:
        async with session_factory() as session:
            source = await load_video_price_source(session, facts.provider_id, facts.model_id)
        return quote_video_request_from_price(facts, source)
    except SQLAlchemyError, ValueError:
        logger.warning(
            "无法为 current video request 计算精确费用 provider=%s model=%s duration=%s",
            facts.provider_id,
            facts.model_id,
            facts.duration_seconds,
            exc_info=True,
        )
        return None


def quote_video_upgrade_from_price(
    provider_id: str,
    model_id: str,
    request: Any,
    source: VideoPriceSource,
) -> VideoRequestQuote:
    """按与结算同一个目录与计算器为一次样片转正片请求报价；缺价保持未知，不按 0 计。"""
    from lib.backends.video_backends.metering import video_upgrade_usage
    from lib.video_runtime.builtin import builtin_video_metered_upgrade_usage

    is_subscription = source.billing_mode == "subscription"
    if is_builtin_provider(provider_id):
        usage = builtin_video_metered_upgrade_usage(provider_id, model_id, request)
        cost = price_builtin_call(
            provider=provider_id,
            model=model_id,
            media_type="video",
            requests=(usage,),
            provider_multiplier=1.0 if is_subscription else source.provider_multiplier,
            model_multiplier=1.0 if is_subscription else None,
            estimate=True,
        )
    else:
        custom = source.custom or CustomPriceSource(CustomModelPricing())
        usage = video_upgrade_usage(request, None)
        if is_subscription:
            from lib.billing.catalog_pricing import price_custom_call

            cost = price_custom_call(
                model=model_id,
                media_type="video",
                entry_binding=custom.pricing.entry_binding,
                requests=(usage,),
                provider_multiplier=1.0,
                model_multiplier=1.0,
                estimate=True,
            )
        else:
            cost = custom.price(
                model=model_id,
                media_type="video",
                requests=(usage,),
                provider_multiplier=source.provider_multiplier,
                estimate=True,
            )
    if is_subscription:
        equiv = round(cost.amount, 6) if isinstance(cost, Priced) else None
        currency = cost.currency if isinstance(cost, Priced) else None
        return VideoRequestQuote(
            amount=None,
            currency=currency,
            provider_id=provider_id,
            model_id=model_id,
            request_duration_seconds=request.duration_seconds,
            unpriced_reason=None,
            billing_mode="subscription",
            api_equivalent_amount=equiv,
        )
    if isinstance(cost, Priced):
        return VideoRequestQuote(
            amount=round(cost.amount, 6),
            currency=cost.currency,
            provider_id=provider_id,
            model_id=model_id,
            request_duration_seconds=request.duration_seconds,
            unpriced_reason=None,
            billing_mode="metered",
        )
    return VideoRequestQuote(
        amount=None,
        currency=None,
        provider_id=provider_id,
        model_id=model_id,
        request_duration_seconds=request.duration_seconds,
        unpriced_reason=str(cost.reason),
        billing_mode="metered",
    )


async def quote_video_upgrade(
    provider_id: str,
    model_id: str,
    request: Any,
    session_factory: AsyncSessionFactory,
    *,
    price_cache: dict[tuple[str, str], VideoPriceSource] | None = None,
) -> VideoRequestQuote | None:
    """读取（或复用缓存的）价格来源为一次样片转正片请求报价。"""
    key = (provider_id, model_id)
    try:
        source = price_cache.get(key) if price_cache is not None else None
        if source is None:
            async with session_factory() as session:
                source = await load_video_price_source(session, provider_id, model_id)
            if price_cache is not None:
                price_cache[key] = source
        return quote_video_upgrade_from_price(provider_id, model_id, request, source)
    except SQLAlchemyError, ValueError:
        logger.warning(
            "无法为 draft upgrade 计算精确费用 provider=%s model=%s",
            provider_id,
            model_id,
            exc_info=True,
        )
        return None


def _quote_image(
    provider: str,
    model: str,
    price: CustomPriceSource | None,
    *,
    multiplier: float,
    image_size: str | None,
    aspect_ratio: str,
    reference_count: int | None,
    stored_quality: str | None,
) -> tuple[float, str] | None:
    """一张图的预估费用；未定价时返回 ``None``。

    内置供应商与结算同一个目录查询与计算器，用量由调用通道按请求事实推出；``image_size`` 是执行时会下发的
    分辨率档，没有就不下发，不另设计价保底档。自定义供应商（``price`` 是它的报价来源）按所对应条目的价目表
    计价，用量取调用端点的预估声明或通用口径。``stored_quality`` 是项目为这个模型存的画质，与执行时同经
    :func:`effective_image_quality` 按有效画质可选值换成生效的画质。
    """
    facts = ImageRequestFacts(
        model=model, aspect_ratio=aspect_ratio, image_size=image_size, reference_count=reference_count
    )
    if is_builtin_provider(provider):
        try:
            facts = replace(
                facts,
                quality=effective_image_quality(stored_quality, builtin_image_quality_options(provider, model)),
            )
            usage = estimate_builtin_image_usage(provider, facts)
        except ValueError:
            logger.debug("无法推出 image 预估用量 provider=%s model=%s", provider, model, exc_info=True)
            return None
        cost = price_builtin_call(
            provider=provider,
            model=model,
            media_type="image",
            requests=(usage,),
            provider_multiplier=multiplier,
            estimate=True,
        )
        return (cost.amount, cost.currency) if isinstance(cost, Priced) else None
    if price is None:
        return None
    if price.endpoint_spec is not None:
        options = custom_image_quality_options(
            model, endpoint_spec=price.endpoint_spec, entry_binding=price.pricing.entry_binding
        )
        facts = replace(facts, quality=effective_image_quality(stored_quality, options))
    cost = price.price(
        model=model,
        media_type="image",
        requests=(price.image_usage(facts),),
        provider_multiplier=multiplier,
        estimate=True,
    )
    return (cost.amount, cost.currency) if isinstance(cost, Priced) else None


def _add_cost(target: CostBreakdown, amount: float, currency: str) -> None:
    if amount <= 0:
        return
    target[currency] = round(target.get(currency, 0) + amount, 6)


ImageLane = Literal["t2i", "i2i"]


async def estimate_image_batch_cost(
    project: dict[str, Any],
    lanes: Sequence[ImageLane],
    *,
    grid: bool = False,
    reference_count: int | None = None,
    aspect_ratio: str,
    resolver: ConfigResolver,
    session_factory: AsyncSessionFactory,
) -> BatchCostEstimate:
    """一批图片生成按当前项目配置的预估费用：合计已定价的部分，并数出未定价的张数。

    每张图按自己的生图通道计价：文生图与图生图是两个正交的能力槽，可能配置成不同的模型。
    分辨率档与执行侧同样按通道解析出的模型取，取不到时不下发，按价目表的默认档计。``aspect_ratio`` 是这批
    图下发的比例（按尺寸计价的模型要用）。供应商解析不出、读库失败或算不出价的通道，它名下的每一张都
    计入未定价。
    """

    counts = Counter(lanes)
    quotes = {}
    total: CostBreakdown = {}
    unpriced = 0
    for lane, count in counts.items():
        quotes[lane] = quote = await _quote_image_lane(
            project,
            lane,
            aspect_ratio=aspect_ratio,
            resolver=resolver,
            session_factory=session_factory,
            grid=grid,
            reference_count=reference_count,
        )
        if quote is None:
            unpriced += count
        else:
            _add_cost(total, quote[0] * count, quote[1])
    return BatchCostEstimate(total=total, unpriced_count=unpriced, lane_quotes=quotes)


async def _quote_image_lane(
    project: dict[str, Any],
    lane: ImageLane,
    *,
    grid: bool,
    reference_count: int | None,
    aspect_ratio: str,
    resolver: ConfigResolver,
    session_factory: AsyncSessionFactory,
) -> tuple[float, str] | None:
    """一条生图通道上每张图的预估单价；通道解析不出、读库失败或未定价时返回 ``None``。"""

    try:
        from lib.config.resolver import project_resolution
        from lib.video_runtime.image_resolution import ImageRuntime

        async with resolver.session() as r:
            resolved, default_resolution = await ImageRuntime(r).read_identity(project, lane)
            provider, model = resolved.provider_id, resolved.model_id or ""
            resolution = project_resolution(project, provider, model) or default_resolution
            if grid:
                from lib.script.grid.grid_resolution import grid_image_size

                resolution = grid_image_size(resolution, provider, model)
        async with session_factory() as session:
            if await resolve_provider_billing_mode(session, provider) == "subscription":
                return (0.0, "")
            return _quote_image(
                provider,
                model,
                await load_custom_price_source(session, provider, model),
                multiplier=await get_provider_multiplier(session, provider),
                image_size=resolution,
                aspect_ratio=aspect_ratio,
                reference_count=0 if lane == "t2i" else reference_count,
                stored_quality=project_image_quality(project, provider, model),
            )
    except ValueError, SQLAlchemyError:
        logger.debug("无法估算这批图片的费用 lane=%s", lane, exc_info=True)
        return None
