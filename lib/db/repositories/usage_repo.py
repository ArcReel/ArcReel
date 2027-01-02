"""Async repository for API call usage tracking."""

import base64
import binascii
import json
import logging
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any

from sqlalchemy import ColumnElement, Date, Interval, and_, case, cast, func, literal, null, or_, select, update

from lib.backends.providers import (
    CALL_TYPE_TEXT,
    CallPurpose,
    CallStatus,
    CallType,
    is_agent_provider,
    is_custom_provider,
    parse_provider_id,
)
from lib.billing.call_failure import CallErrorCode
from lib.billing.catalog_pricing import (
    is_builtin_provider,
    price_agent_call,
    price_builtin_call,
    price_custom_call,
)
from lib.billing.metering import Priced, UnpricedReason, Usage
from lib.billing.multipliers import get_provider_multiplier
from lib.billing.usage_summary import (
    MAX_DAILY_BUCKETS,
    MIN_ATTENTION_FAILED,
    UsageConsecutiveFailureRow,
    UsageDailyRow,
    UsageDimensionRow,
    UsageFilterOptions,
    UsageSummaryAggregates,
    UsageSummaryRow,
    UsageWindowTooWideError,
    summarize_dimension_bounds,
    utc_offset_segments,
    validate_explicit_window,
)
from lib.catalog import query as catalog
from lib.db.base import DEFAULT_USER_ID, as_utc, utc_now
from lib.db.models.api_call import ApiCall
from lib.db.models.session import AgentSession
from lib.db.models.task import Task
from lib.db.repositories.agent_repo import AgentRepository
from lib.db.repositories.base import BaseRepository, rowcount
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.db.repositories.display_names import provider_display_names
from lib.generation.task_terminal_events import TERMINAL_TASK_STATUSES
from lib.i18n import DEFAULT_LOCALE
from lib.telemetry.client import telemetry

if TYPE_CHECKING:
    from lib.agent.pricing import AgentPricing

logger = logging.getLogger(__name__)

MAX_BILLED_DURATION_SECONDS = 86400
MAX_PROVIDER_RESPONSE_BYTES = 64 * 1024


def _persisted_size(value: object) -> int:
    """该值落进 JSON 列时占的字节数。

    量的必须是 SQLAlchemy 真正写出去的那份文本，因此这里逐项对齐它的缺省：引擎没有配
    ``json_serializer``，用的就是裸 ``json.dumps``——``ensure_ascii=True`` 把非 ASCII escape 成
    ``\\uXXXX``，分隔符带空白。任一项按更紧凑的口径去量，上限都会被真实写入体量突破。
    """
    try:
        return len(json.dumps(value, default=str).encode("utf-8"))
    except TypeError, ValueError, RecursionError:
        return len(str(value).encode("utf-8"))


def bound_provider_response(body: object) -> object:
    """把最后一次供应商响应限制在 64 KiB；超限保留可诊断前缀与截断标记。"""
    if _persisted_size(body) <= MAX_PROVIDER_RESPONSE_BYTES:
        return body
    try:
        text = json.dumps(body, ensure_ascii=False, separators=(",", ":"), default=str)
    except TypeError, ValueError, RecursionError:
        text = str(body)
    prefix = text[: MAX_PROVIDER_RESPONSE_BYTES // 2]
    while prefix and _persisted_size({"truncated": True, "body": prefix}) > MAX_PROVIDER_RESPONSE_BYTES:
        prefix = prefix[: len(prefix) // 2]
    return {"truncated": True, "body": prefix}


@dataclass(frozen=True)
class SettlementInput:
    """仓储写侧的申报值对象：承载 caller 在快照时刻提交的原始计费维度。

    这些是"申报时刻"的原始值——``billed_duration_seconds`` 可能非法/超限、显式
    ``cost_amount`` 绕过自动计算——由 ``_settle`` 归一为生效值。

    ``usage`` 是按用量契约上报的计量项用量与选择维度，每次供应商请求一份（降级链上被丢弃的请求也已计费，各占
    一份）：内置与自定义供应商的这次调用按所对应条目的价目表逐次计价后相加；不给时计量项全部落空，记为未定价。
    供应商既不是内置也不是自定义时记为未定价。Agent 会话的轮次不经这里，见 :meth:`UsageRepository.record_agent_turn`。
    三项缓存 token 是各次请求之和，原样写入同名列。新增计费字段自此只扩本对象，不再穿仓储写侧散参。
    """

    cost_amount: float | None = None
    currency: str | None = None
    generate_audio: bool | None = None
    billed_duration_seconds: int | None = None
    usage_tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    image_input_tokens: int | None = None
    image_output_tokens: int | None = None
    text_input_tokens: int | None = None
    text_output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_5m_tokens: int | None = None
    cache_write_1h_tokens: int | None = None
    usage: tuple[Usage, ...] = ()


@dataclass(frozen=True)
class AgentModelCall:
    """Agent 会话一轮里一个模型的用量，写成一条供应商调用记录。

    ``requests`` 是这一轮各次请求的计量，计价时各自落上下文档；四个 token 字段是各次请求之和，``input_tokens``
    是总输入（含缓存读与两档缓存写）。
    """

    model: str
    requests: tuple[Usage, ...]
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_5m_tokens: int
    cache_write_1h_tokens: int


@dataclass(frozen=True)
class _SettledCall:
    """``_settle`` 输出：两条快照路径共用的生效结算值，各自 UPDATE 直接取用。"""

    duration_ms: int
    effective_duration_seconds: int | None
    effective_generate_audio: bool | None
    input_tokens: int | None
    output_tokens: int | None
    cost_amount: float | None
    currency: str
    unpriced_reason: str | None = None
    api_equivalent_cost: float | None = None


def _parse_billing_snapshot(raw: object) -> dict[str, Any] | None:
    return raw if isinstance(raw, dict) else None


def _settlement_telemetry(
    row: ApiCall,
    settled: _SettledCall,
    *,
    status: CallStatus,
    error_code: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
    cache_read_tokens: int | None,
) -> dict[str, Any]:
    snapshot = _parse_billing_snapshot(row.billing_snapshot_json) or {}
    binding = snapshot.get("entry_binding")
    entry_binding = binding if isinstance(binding, str) else None
    p_mult = snapshot.get("provider_multiplier")
    m_mult = snapshot.get("model_multiplier")
    provider_mult = float(p_mult) if isinstance(p_mult, int | float) else 1.0
    model_mult = float(m_mult) if isinstance(m_mult, int | float) else 1.0
    return {
        "provider": row.provider,
        "model": row.model,
        "call_type": row.call_type,
        "billing_mode": row.billing_mode or "metered",
        "status": str(status),
        "entry_binding": entry_binding,
        "multiplier": provider_mult * model_mult,
        "currency": settled.currency,
        "error_code": error_code,
        "unpriced_reason": settled.unpriced_reason,
        "purpose": str(row.purpose) if row.purpose else None,
        "resolution": row.resolution,
        "generate_audio": settled.effective_generate_audio,
        "duration_seconds": settled.effective_duration_seconds if status == CallStatus.SUCCESS else None,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cost_amount": settled.cost_amount,
        "api_equivalent_cost": settled.api_equivalent_cost,
    }


@dataclass(frozen=True, slots=True)
class InterruptedCallSettlement:
    """启动收口翻掉的一行：调用 id、所属项目与翻成的终态，供上层发项目事件。"""

    call_id: int
    project_name: str | None
    status: CallStatus


def _interrupted_target(task_id: str | None, task_statuses: dict[str, str]) -> tuple[CallStatus, str | None] | None:
    """判定一行 pending 调用该翻成什么终态；任务仍存活时返回 ``None``（不动这一行）。

    - 无 ``task_id``：这次调用不归属任何任务（端点试跑、文本调用等），进程重启后没有任何
      在跑的东西能结算它 —— 翻 failed 并写 ``interrupted``，读侧据此渲染「被中断」。
    - ``task_id`` 查不到任务行：任务已被清理，调用同样无人接续，与上一条同处理。
    - 任务已终态：按任务的结局翻（cancelled → cancelled，succeeded / failed → failed）。
      成功任务也翻 failed —— 调用没走完结算就是没记成账，把它记成 success 会凭空补一笔费用。
    - 任务未终态（queued / running）：还活着，它自己的结算路径会收尾。
    """
    if not task_id:
        return CallStatus.FAILED, CallErrorCode.INTERRUPTED
    status = task_statuses.get(task_id)
    if status is None:
        return CallStatus.FAILED, CallErrorCode.INTERRUPTED
    if status not in TERMINAL_TASK_STATUSES:
        return None
    if status == "cancelled":
        return CallStatus.CANCELLED, None
    return CallStatus.FAILED, None


class UsageRepository(BaseRepository):
    async def update_last_provider_response(self, call_id: int, body: object) -> None:
        await self.session.execute(
            update(ApiCall).where(ApiCall.id == call_id).values(last_provider_response=bound_provider_response(body))
        )
        await self.session.commit()

    async def _resolve_billing_plane_and_snapshot(
        self,
        *,
        provider: str | None,
        model: str,
        call_type: str,
        explicit_billing_mode: str | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """在 ``start_call`` 时刻冻结计费平面（metered / subscription）与倍率/条目绑定快照。"""
        billing_mode = explicit_billing_mode
        provider_id = provider or ""
        snapshot: dict[str, Any] = {}
        if is_agent_provider(provider_id):
            return await AgentRepository(self.session).provider_billing_mode(provider_id), None
        if provider_id and is_builtin_provider(provider_id):
            if billing_mode is None:
                from lib.config.registry import PROVIDER_REGISTRY
                from lib.db.repositories.credential_repository import CredentialRepository

                cred = await CredentialRepository(self.session).get_active(provider_id)
                if cred is not None:
                    billing_mode = cred.billing_mode
                else:
                    spec = PROVIDER_REGISTRY.get(provider_id)
                    billing_mode = spec.default_billing_mode if spec is not None else "metered"
            target = catalog.provider_model_price(provider_id, model, call_type)
            entry = catalog.provider_model_entry(provider_id, model, call_type)
            snapshot["model_multiplier"] = target.multiplier if target is not None else 1.0
            snapshot["entry_binding"] = entry.key.ref if entry is not None else None
            snapshot["provider_multiplier"] = await get_provider_multiplier(self.session, provider_id)
        elif provider_id and is_custom_provider(provider_id):
            cp_repo = CustomProviderRepository(self.session)
            if billing_mode is None:
                try:
                    cp = await cp_repo.get_provider(parse_provider_id(provider_id))
                except ValueError:
                    cp = None
                billing_mode = cp.billing_mode if cp is not None else "metered"
            pricing = await cp_repo.resolve_pricing(provider_id, model)
            snapshot["provider_multiplier"] = await get_provider_multiplier(self.session, provider_id)
            snapshot["model_multiplier"] = pricing.multiplier
            snapshot["entry_binding"] = pricing.entry_binding

        resolved_mode = "subscription" if billing_mode == "subscription" else "metered"
        return resolved_mode, snapshot or None

    async def start_call(
        self,
        *,
        project_name: str | None,
        scope_kind: str = "project",
        call_type: CallType,
        model: str,
        prompt: str | None = None,
        resolution: str | None = None,
        duration_seconds: int | None = None,
        aspect_ratio: str | None = None,
        generate_audio: bool | None = None,
        provider: str,
        user_id: str = DEFAULT_USER_ID,
        segment_id: str | None = None,
        task_id: str | None = None,
        purpose: CallPurpose | None = None,
        session_id: str | None = None,
        inputs: object | None = None,
        billing_mode: str | None = None,
    ) -> int:
        """落一条 pending 行并冻结当前计费平面与价格参数快照，返回它的 id。"""
        now = utc_now()
        resolved_billing_mode, snapshot_json = await self._resolve_billing_plane_and_snapshot(
            provider=provider,
            model=model,
            call_type=call_type,
            explicit_billing_mode=billing_mode,
        )

        initial_cost: Any = null() if resolved_billing_mode == "subscription" else 0.0
        if scope_kind not in ("global", "project", "endpoint_trial") or (
            not project_name if scope_kind == "project" else project_name is not None
        ):
            raise ValueError("invalid usage scope")
        row = ApiCall(
            scope_kind=scope_kind,
            project_name=project_name,
            call_type=call_type,
            model=model,
            prompt=prompt,
            resolution=resolution,
            duration_seconds=duration_seconds,
            aspect_ratio=aspect_ratio,
            generate_audio=generate_audio,
            status=CallStatus.PENDING,
            started_at=now,
            provider=provider,
            user_id=user_id,
            segment_id=segment_id,
            task_id=task_id,
            purpose=purpose,
            session_id=session_id,
            inputs=inputs,
            billing_mode=resolved_billing_mode,
            cost_amount=initial_cost,
            billing_snapshot_json=snapshot_json,
        )
        self.session.add(row)
        await self.session.commit()
        await self.session.refresh(row)
        return row.id

    async def _settle(
        self,
        *,
        row: ApiCall,
        finished_at: datetime,
        settlement: SettlementInput,
        auto_calc: bool,
        base_currency: str,
    ) -> _SettledCall:
        """两条快照路径共享的结算函数：输入 ApiCall 行与申报值，输出生效计费时长、
        生效有声标志、duration_ms、费用与币种（含 OpenAI 图片 token 聚合列归一）。

        - duration_ms 按 ``finished_at - started_at`` 回写；SQLite 跨 session 回读的
          ``started_at`` 为 naive datetime，相减前按 UTC 补齐 tzinfo 与 aware 的
          ``finished_at`` 对齐口径；计算异常仍兜底为 0（最终防线）。
        - 计费时长/有声标志覆盖：backend 回报值覆盖 start_call 时的请求值，非正或超出
          ``MAX_BILLED_DURATION_SECONDS`` 的计费时长视同未提供、回落请求时长。
        - 费用：显式 ``cost_amount`` 视作 provider 直报计费数据、优先于自动计算；否则在
          ``auto_calc`` 为真时计算并冻结：内置与自定义供应商的调用按模型目录的价目表与两级倍率计价，查不到单价时
          费用为 ``None`` 并带未定价原因；其余供应商记为未定价（``no_entry``）。
        - ``base_currency`` 由 caller 传入承载各自的币种兜底口径（finish_call 兜底
          ``row.currency``，resume 兜底 ``settlement.currency``），保持行为不分叉。

        防重复计费的 pending 守卫由各 public 方法的 UPDATE WHERE 子句显式承担，不在此。
        """
        try:
            started_at = row.started_at
            if started_at.tzinfo is None:
                started_at = started_at.replace(tzinfo=UTC)
            settled_finished_at = finished_at if finished_at.tzinfo is not None else finished_at.replace(tzinfo=UTC)
            duration_ms = int((settled_finished_at - started_at).total_seconds() * 1000)
        except ValueError, TypeError:
            duration_ms = 0

        effective_generate_audio = (
            settlement.generate_audio if settlement.generate_audio is not None else row.generate_audio
        )

        billed = settlement.billed_duration_seconds
        effective_duration_seconds = (
            billed if billed is not None and 0 < billed <= MAX_BILLED_DURATION_SECONDS else row.duration_seconds
        )

        input_tokens = settlement.input_tokens
        output_tokens = settlement.output_tokens
        has_image_tokens = any(
            t is not None
            for t in (
                settlement.image_input_tokens,
                settlement.image_output_tokens,
                settlement.text_input_tokens,
                settlement.text_output_tokens,
            )
        )
        if has_image_tokens:
            input_tokens = (settlement.image_input_tokens or 0) + (settlement.text_input_tokens or 0)
            output_tokens = (settlement.image_output_tokens or 0) + (settlement.text_output_tokens or 0)

        is_subscription = (row.billing_mode or "metered") == "subscription"
        snapshot = _parse_billing_snapshot(row.billing_snapshot_json)
        cost_amount: float | None = None if is_subscription else 0.0
        api_equivalent_cost: float | None = None
        currency = base_currency
        unpriced_reason: str | None = None
        provider = row.provider or ""

        if settlement.cost_amount is not None:
            if not is_subscription:
                cost_amount = settlement.cost_amount
                currency = settlement.currency or base_currency
            elif settlement.cost_amount > 0:
                api_equivalent_cost = settlement.cost_amount
                currency = settlement.currency or base_currency
        elif auto_calc and (is_builtin_provider(provider) or is_custom_provider(provider)):
            frozen = snapshot or {}
            provider_mult = frozen.get("provider_multiplier")
            if is_subscription:
                provider_mult = 1.0
            elif not isinstance(provider_mult, int | float):
                provider_mult = await get_provider_multiplier(self.session, provider)
            model_mult = frozen.get("model_multiplier")
            if not isinstance(model_mult, int | float):
                model_mult = None
            entry_binding = frozen.get("entry_binding")
            if not isinstance(entry_binding, str):
                entry_binding = None
            if is_builtin_provider(provider):
                cost = price_builtin_call(
                    provider=provider,
                    model=row.model or "",
                    media_type=row.call_type,
                    requests=settlement.usage,
                    provider_multiplier=provider_mult,
                    model_multiplier=1.0 if is_subscription else model_mult,
                    entry_binding=entry_binding,
                )
            else:
                if "entry_binding" not in frozen:
                    pricing = await CustomProviderRepository(self.session).resolve_pricing(provider, row.model or "")
                    entry_binding, model_mult = pricing.entry_binding, pricing.multiplier
                cost = price_custom_call(
                    model=row.model or "",
                    media_type=row.call_type,
                    requests=settlement.usage,
                    provider_multiplier=provider_mult,
                    model_multiplier=1.0 if is_subscription or model_mult is None else model_mult,
                    entry_binding=entry_binding,
                )
            if isinstance(cost, Priced):
                currency = cost.currency
                if is_subscription:
                    api_equivalent_cost = cost.amount
                else:
                    cost_amount = cost.amount
            elif not is_subscription:
                cost_amount, unpriced_reason = None, str(cost.reason)
        elif auto_calc and not is_subscription:
            cost_amount, unpriced_reason = None, str(UnpricedReason.NO_ENTRY)

        return _SettledCall(
            duration_ms=duration_ms,
            effective_duration_seconds=effective_duration_seconds,
            effective_generate_audio=effective_generate_audio,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_amount=cost_amount,
            currency=currency,
            unpriced_reason=unpriced_reason,
            api_equivalent_cost=api_equivalent_cost,
        )

    async def find_pending_call_id_by_task_id(self, task_id: str) -> int | None:
        """按任务反查它那条尚未结算的调用行 id；没有则 None。

        任务与调用的关联只有 ``api_calls.task_id`` 一个真相源。一个任务至多一条 pending 调用
        （重试下载与 resume 都原地复用同一行），并发提交时按 id 取最新的那条。
        """
        result = await self.session.execute(
            select(ApiCall.id)
            .where(ApiCall.task_id == task_id, ApiCall.status == CallStatus.PENDING)
            .order_by(ApiCall.id.desc())
            .limit(1)
        )
        return result.scalars().first()

    async def finalize_pending_by_call_id(
        self,
        *,
        call_id: int,
        settlement: SettlementInput,
        status: CallStatus = CallStatus.SUCCESS,
        error_message: str | None = None,
        error_code: str | None = None,
        error_params: dict[str, object] | None = None,
        telemetry_error_code: str | None = None,
    ) -> int:
        """Resume 路径专用：按 call_id 精准翻 pending → success/failed。

        Repo WHERE 子句包含 ``status='pending'`` —— 已 success 行不 touch
        （防止 generate 已 finish_call 后崩、resume 反向把 success 行覆写）；provider 端
        已扣费的事实由此守卫，绝不触发再次扣费。结算逻辑（计费时长/有声覆盖、自动 cost、
        duration_ms 回写）与 finish_call 共享 ``_settle``，唯币种兜底口径按 resume 语义
        取 ``settlement.currency``。返回受影响行数（0=幂等无操作；1=正常翻一行）。

        失败三元组与 ``finish_call`` 同口径（原文截断 500 字），只在调用方给了失败信息时才写：
        success / cancelled 出口不带它，那三列保持原样。
        """
        finished_at = utc_now()

        select_result = await self.session.execute(select(ApiCall).where(ApiCall.id == call_id))
        row = select_result.scalar_one_or_none()
        if row is None:
            return 0

        settled = await self._settle(
            row=row,
            finished_at=finished_at,
            settlement=settlement,
            auto_calc=status == CallStatus.SUCCESS and row.status == CallStatus.PENDING,
            base_currency=settlement.currency or "USD",
        )

        values: dict[str, Any] = {
            "status": status,
            "finished_at": finished_at,
            "duration_ms": settled.duration_ms,
            "duration_seconds": settled.effective_duration_seconds,
            "cost_amount": settled.cost_amount,
            "api_equivalent_cost": settled.api_equivalent_cost,
            "currency": settled.currency,
            "unpriced_reason": settled.unpriced_reason,
            "usage_tokens": settlement.usage_tokens,
            "generate_audio": settled.effective_generate_audio,
        }
        if error_message is not None or error_code is not None:
            values["error_message"] = error_message[:500] if error_message else None
            values["error_code"] = error_code
            values["error_params"] = error_params

        usage_kwargs = _settlement_telemetry(
            row,
            settled,
            status=status,
            error_code=(
                (error_code or telemetry_error_code)
                if (error_message is not None or error_code is not None or telemetry_error_code is not None)
                else row.error_code
            ),
            input_tokens=settled.input_tokens if settled.input_tokens is not None else row.input_tokens,
            output_tokens=settled.output_tokens if settled.output_tokens is not None else row.output_tokens,
            cache_read_tokens=(
                settlement.cache_read_tokens if settlement.cache_read_tokens is not None else row.cache_read_tokens
            ),
        )
        result = await self.session.execute(
            update(ApiCall).where(ApiCall.id == call_id, ApiCall.status == CallStatus.PENDING).values(**values)
        )
        affected = rowcount(result)
        if affected > 0:
            await self.session.commit()
            telemetry.record_usage(**usage_kwargs)
        return affected

    async def get_call_project_name(self, call_id: int) -> str | None:
        """取该调用所属项目名；行不存在时返回 None（调用方据此不发事件）。"""
        result = await self.session.execute(select(ApiCall.project_name).where(ApiCall.id == call_id))
        return result.scalar_one_or_none()

    async def settle_interrupted_pending_calls(
        self, *, taskless_started_before: datetime | None
    ) -> list[InterruptedCallSettlement]:
        """服务启动收口：把没有存活任务的 pending 调用行翻成终态（零费用），返回翻掉的行。

        进程崩溃/重启会让「已落 pending、还没结算」的调用行永远停在 pending —— 用量报表里
        它既不是成功也不是失败，只是一直悬着。启动时一次性收口：分流规则见 ``_interrupted_target``，
        有存活任务的行一律不动（它们的结算路径还在）。

        无任务身份的调用（文本调用、端点试跑）由发起它的进程自己结算，只有「本进程启动之前
        发起的」才能断定没人接续：``taskless_started_before`` 给这个时刻，只收口在它之前发起的
        无任务行；进程启动后、收口跑起来之前发起的调用仍在跑，不碰。传 ``None`` 则完全不碰
        无任务行（进程存活期间的重扫）。

        零费用是这里的口径：调用没走完结算，没有任何可信的计费维度可用，按 0 记账不给用户凭空
        补账；``duration_ms`` 同理写 NULL（墙钟时长不是调用耗时，长期停摆的行还会超出整数宽度）。
        每行的 UPDATE 带 ``status='pending'`` 守卫，与并发的正常结算竞态时只会有一方生效。
        """
        finished_at = utc_now()
        pending_rows = (
            (await self.session.execute(select(ApiCall).where(ApiCall.status == CallStatus.PENDING))).scalars().all()
        )
        if not pending_rows:
            return []

        task_ids = {row.task_id for row in pending_rows if row.task_id}
        task_statuses: dict[str, str] = {}
        if task_ids:
            rows = await self.session.execute(select(Task.task_id, Task.status).where(Task.task_id.in_(task_ids)))
            task_statuses = {task_id: status for task_id, status in rows.all()}  # noqa: C416 -- Row 元组不是二元序列，dict() 无法直接消费

        settled: list[InterruptedCallSettlement] = []
        settled_usages: list[dict[str, Any]] = []
        for row in pending_rows:
            if not row.task_id and (
                taskless_started_before is None or as_utc(row.started_at) >= taskless_started_before
            ):
                continue
            target = _interrupted_target(row.task_id, task_statuses)
            if target is None:
                continue
            status, error_code = target
            settlement = SettlementInput(cost_amount=0.0)
            effective = await self._settle(
                row=row,
                finished_at=finished_at,
                settlement=settlement,
                auto_calc=False,
                base_currency=row.currency or "USD",
            )
            values: dict[str, Any] = {
                "status": status,
                "finished_at": finished_at,
                "duration_ms": None,
                "cost_amount": effective.cost_amount,
                "api_equivalent_cost": effective.api_equivalent_cost,
                "unpriced_reason": effective.unpriced_reason,
                "currency": effective.currency,
            }
            if error_code is not None:
                values["error_code"] = error_code
                values["error_params"] = {}
            usage_kwargs = _settlement_telemetry(
                row,
                effective,
                status=status,
                error_code=error_code if error_code is not None else row.error_code,
                input_tokens=row.input_tokens,
                output_tokens=row.output_tokens,
                cache_read_tokens=row.cache_read_tokens,
            )
            result = await self.session.execute(
                update(ApiCall).where(ApiCall.id == row.id, ApiCall.status == CallStatus.PENDING).values(**values)
            )
            if rowcount(result) > 0:
                settled_usages.append(usage_kwargs)
                settled.append(InterruptedCallSettlement(call_id=row.id, project_name=row.project_name, status=status))

        if settled:
            await self.session.commit()
        for usage_kwargs in settled_usages:
            telemetry.record_usage(**usage_kwargs)
        return settled

    async def record_agent_turn(
        self,
        *,
        project_name: str,
        session_id: str | None = None,
        prompt: str | None,
        user_id: str,
        provider: str,
        pricing: AgentPricing,
        status: CallStatus,
        calls: list[AgentModelCall],
        purpose: CallPurpose = CallPurpose.ASSISTANT_SESSION,
        billing_mode: str = "metered",
    ) -> list[int]:
        """Agent 会话的一轮：每个模型写一条终态行，返回各行 id（ADR 0016）。

        ``billing_mode="subscription"`` 时不计入现金成本（``cost_amount=NULL``），
        将目录推算参考值单独落入 ``api_equivalent_cost``，与按量付费现金总额物理隔离。
        """
        now = utc_now()
        is_subscription = billing_mode == "subscription"
        rows: list[ApiCall] = []
        turn_usages: list[dict[str, Any]] = []
        for call in calls:
            if pricing.source_kind == "builtin" and is_builtin_provider(provider):
                matches_primary = pricing.matches_model(call.model)
                cost = price_builtin_call(
                    provider=provider,
                    model=call.model,
                    media_type=CALL_TYPE_TEXT,
                    requests=call.requests,
                    model_multiplier=(
                        1.0 if is_subscription else (pricing.model_multiplier if matches_primary else None)
                    ),
                    provider_multiplier=1.0 if is_subscription else pricing.multiplier,
                    entry_binding=pricing.entry_binding_for(call.model),
                )
                if not isinstance(cost, Priced):
                    cost = price_agent_call(
                        model=call.model,
                        entry_binding=pricing.entry_binding_for(call.model),
                        requests=call.requests,
                        multiplier=(
                            1.0 if is_subscription else pricing.multiplier * pricing.model_multiplier_for(call.model)
                        ),
                    )
            elif pricing.source_kind == "custom":
                cost = price_custom_call(
                    model=call.model,
                    media_type=CALL_TYPE_TEXT,
                    entry_binding=pricing.entry_binding_for(call.model),
                    requests=call.requests,
                    provider_multiplier=1.0 if is_subscription else pricing.multiplier,
                    model_multiplier=1.0 if is_subscription else pricing.model_multiplier_for(call.model),
                )
            else:
                cost = price_agent_call(
                    model=call.model,
                    entry_binding=pricing.entry_binding_for(call.model),
                    requests=call.requests,
                    multiplier=1.0 if is_subscription else pricing.multiplier,
                )
            if is_subscription:
                raw_cost: float | None = None
                raw_equiv: float | None = cost.amount if isinstance(cost, Priced) else None
                currency = cost.currency if isinstance(cost, Priced) else "USD"
                unpriced_reason = None
            elif isinstance(cost, Priced):
                raw_cost, raw_equiv, currency, unpriced_reason = cost.amount, None, cost.currency, None
            else:
                raw_cost, raw_equiv, currency, unpriced_reason = None, None, "USD", str(cost.reason)
                logger.warning(
                    "Agent 模型对应不到可计价的条目，费用记为未定价 provider=%s model=%s reason=%s",
                    provider,
                    call.model,
                    cost.reason,
                )
            billing_label = "subscription" if is_subscription else "metered"
            turn_usages.append(
                {
                    "provider": provider,
                    "model": call.model,
                    "call_type": CALL_TYPE_TEXT,
                    "billing_mode": billing_label,
                    "status": str(status),
                    "entry_binding": pricing.entry_binding_for(call.model),
                    "multiplier": pricing.multiplier * pricing.model_multiplier_for(call.model),
                    "currency": currency,
                    "unpriced_reason": unpriced_reason,
                    "purpose": str(purpose) if purpose else None,
                    "resolution": None,
                    "generate_audio": None,
                    "duration_seconds": None,
                    "input_tokens": call.input_tokens,
                    "output_tokens": call.output_tokens,
                    "cache_read_tokens": call.cache_read_tokens,
                    "cost_amount": raw_cost,
                    "api_equivalent_cost": raw_equiv,
                }
            )
            rows.append(
                ApiCall(
                    project_name=project_name,
                    call_type=CALL_TYPE_TEXT,
                    model=call.model,
                    prompt=prompt,
                    status=status,
                    started_at=now,
                    finished_at=now,
                    duration_ms=0,
                    provider=provider,
                    user_id=user_id,
                    purpose=purpose,
                    session_id=session_id,
                    billing_mode=billing_label,
                    cost_amount=null() if raw_cost is None else raw_cost,
                    api_equivalent_cost=null() if raw_equiv is None else raw_equiv,
                    currency=currency,
                    unpriced_reason=unpriced_reason,
                    usage_tokens=call.input_tokens + call.output_tokens,
                    input_tokens=call.input_tokens,
                    output_tokens=call.output_tokens,
                    cache_read_tokens=call.cache_read_tokens,
                    cache_write_5m_tokens=call.cache_write_5m_tokens,
                    cache_write_1h_tokens=call.cache_write_1h_tokens,
                )
            )
        self.session.add_all(rows)
        await self.session.flush()
        row_ids = [row.id for row in rows]
        await self.session.commit()
        for item in turn_usages:
            telemetry.record_usage(**item)
        return row_ids

    async def finish_call(
        self,
        call_id: int,
        *,
        status: CallStatus,
        settlement: SettlementInput,
        output_path: str | None = None,
        error_message: str | None = None,
        error_code: str | None = None,
        error_params: dict[str, object] | None = None,
        telemetry_error_code: str | None = None,
    ) -> bool:
        """只结算仍在 pending 的行，返回是否写入。提交确认丢失后的兜底结算不能覆盖已记费用。"""
        finished_at = utc_now()

        result = await self.session.execute(select(ApiCall).where(ApiCall.id == call_id))
        row = result.scalar_one_or_none()
        if row is None or row.status != CallStatus.PENDING:
            return False

        settled = await self._settle(
            row=row,
            finished_at=finished_at,
            settlement=settlement,
            auto_calc=status == CallStatus.SUCCESS
            or (status == CallStatus.FAILED and row.call_type in ("text", "decision") and bool(settlement.usage))
            or (status == CallStatus.CANCELLED and row.call_type == "decision" and bool(settlement.usage)),
            base_currency=row.currency or "USD",
        )

        usage_kwargs = _settlement_telemetry(
            row,
            settled,
            status=status,
            error_code=error_code or telemetry_error_code,
            input_tokens=settled.input_tokens,
            output_tokens=settled.output_tokens,
            cache_read_tokens=settlement.cache_read_tokens,
        )
        error_truncated = error_message[:500] if error_message else None

        result = await self.session.execute(
            update(ApiCall)
            .where(ApiCall.id == call_id, ApiCall.status == CallStatus.PENDING)
            .values(
                status=status,
                finished_at=finished_at,
                duration_ms=settled.duration_ms,
                duration_seconds=settled.effective_duration_seconds,
                generate_audio=settled.effective_generate_audio,
                cost_amount=settled.cost_amount,
                api_equivalent_cost=settled.api_equivalent_cost,
                currency=settled.currency,
                unpriced_reason=settled.unpriced_reason,
                usage_tokens=settlement.usage_tokens,
                input_tokens=settled.input_tokens,
                output_tokens=settled.output_tokens,
                cache_read_tokens=settlement.cache_read_tokens,
                cache_write_5m_tokens=settlement.cache_write_5m_tokens,
                cache_write_1h_tokens=settlement.cache_write_1h_tokens,
                image_input_tokens=settlement.image_input_tokens,
                image_output_tokens=settlement.image_output_tokens,
                text_input_tokens=settlement.text_input_tokens,
                text_output_tokens=settlement.text_output_tokens,
                output_path=output_path,
                error_message=error_truncated,
                error_code=error_code,
                error_params=error_params,
            )
        )
        if rowcount(result) <= 0:
            return False
        await self.session.commit()
        telemetry.record_usage(**usage_kwargs)
        return True

    async def list_records(
        self,
        *,
        filters: UsageFilters | None = None,
        statuses: tuple[str, ...] = (),
        segment_ids: tuple[str, ...] = (),
        limit: int = 20,
        cursor: UsageCursor | None = None,
    ) -> dict[str, Any]:
        """按 ``started_at DESC, id DESC`` 取一页使用记录。

        返回 ``{"items", "next_cursor", "total"}``：``total`` 是筛选后的总数、不随游标变化，
        ``next_cursor`` 为 ``None`` 表示已到末页。``task_type`` 经 ``task_id`` 外连 ``tasks``
        得到，任务行已被清理时留空。
        """
        clauses = _records_base_clauses(filters or UsageFilters(), statuses=statuses, segment_ids=segment_ids)

        count_stmt = self._scope_query(select(func.count()).select_from(ApiCall).where(*clauses), ApiCall)
        total = (await self.session.execute(count_stmt)).scalar() or 0

        page_clauses = [*clauses]
        if cursor is not None:
            page_clauses.append(
                or_(
                    ApiCall.started_at < cursor.started_at,
                    and_(ApiCall.started_at == cursor.started_at, ApiCall.id < cursor.id),
                )
            )
        items_stmt = (
            select(ApiCall, Task.task_type)
            .outerjoin(Task, Task.task_id == ApiCall.task_id)
            .where(*page_clauses)
            .order_by(ApiCall.started_at.desc(), ApiCall.id.desc())
            .limit(limit + 1)
        )
        rows = (await self.session.execute(self._scope_query(items_stmt, ApiCall))).all()

        page = rows[:limit]
        next_cursor = UsageCursor(started_at=page[-1][0].started_at, id=page[-1][0].id) if len(rows) > limit else None
        return {
            "items": [_record_to_dict(row, task_type) for row, task_type in page],
            "next_cursor": next_cursor.encode() if next_cursor is not None else None,
            "total": total,
        }

    async def get_record(self, record_id: int) -> dict[str, Any] | None:
        """单条使用记录的详情；不存在或不在 scope 内返回 ``None``。

        不套列表那条「有任务的 pending 不出现」——那条只为避免进行中区与记录表重复展示，
        按 id 直达（``record=<id>`` 深链）的一行仍应可读。
        """
        stmt = (
            select(ApiCall, Task.task_type)
            .outerjoin(Task, Task.task_id == ApiCall.task_id)
            .where(ApiCall.id == record_id)
        )
        row = (await self.session.execute(self._scope_query(stmt, ApiCall))).first()
        return _record_detail_to_dict(row[0], row[1]) if row is not None else None

    async def provider_display_names(self, provider_ids: set[str], *, locale: str = DEFAULT_LOCALE) -> dict[str, str]:
        """供应商 id → 目录里的显示名；目录查不到的回退 id 本身，查不到的 Agent 供应商给泛称。"""
        return await provider_display_names(self.session, provider_ids, locale=locale)

    async def fetch_usage_totals(self, *, filters: UsageFilters | None = None) -> dict[str, Any]:
        """在 SQL 侧按币种一次聚出终态调用的计数与费用，供项目费用摘要等只取总计的场景使用。

        口径与 ``aggregate_usage(fetch_summary_rows(...)).to_dict()`` 一致：
        排除 ``status = 'pending'``，订阅调用不计入现金成本与未定价计数，只汇总正数金额。
        """
        currency_col = func.coalesce(ApiCall.currency, "USD").label("currency")
        is_sub = ApiCall.billing_mode == "subscription"
        not_sub = or_(ApiCall.billing_mode.is_(None), ~is_sub)
        unpriced = and_(not_sub, ApiCall.cost_amount.is_(None))
        metered_positive_cost = case((and_(not_sub, ApiCall.cost_amount > 0), ApiCall.cost_amount), else_=0.0)
        sub_positive_equiv = case(
            (and_(is_sub, ApiCall.api_equivalent_cost > 0), ApiCall.api_equivalent_cost), else_=0.0
        )

        stmt = (
            select(
                currency_col,
                func.sum(case((ApiCall.status == CallStatus.SUCCESS, 1), else_=0)).label("success"),
                func.sum(case((ApiCall.status == CallStatus.FAILED, 1), else_=0)).label("failed"),
                func.sum(case((ApiCall.status == CallStatus.CANCELLED, 1), else_=0)).label("cancelled"),
                func.sum(case((unpriced, 1), else_=0)).label("unpriced_calls"),
                func.sum(case((is_sub, 1), else_=0)).label("subscription_calls"),
                func.sum(metered_positive_cost).label("cost_amount"),
                func.sum(sub_positive_equiv).label("api_equivalent_cost"),
            )
            .where(ApiCall.status != CallStatus.PENDING, *usage_filter_clauses(filters or UsageFilters()))
            .group_by(currency_col)
        )
        rows = (await self.session.execute(self._scope_query(stmt, ApiCall))).all()

        success = 0
        failed = 0
        cancelled = 0
        unpriced_calls = 0
        subscription_calls = 0
        cost: dict[str, float] = {}
        equivalent_cost: dict[str, float] = {}
        for row in rows:
            success += int(row.success or 0)
            failed += int(row.failed or 0)
            cancelled += int(row.cancelled or 0)
            unpriced_calls += int(row.unpriced_calls or 0)
            subscription_calls += int(row.subscription_calls or 0)
            currency = str(row.currency or "USD")
            cost_val = float(row.cost_amount or 0.0)
            if cost_val > 0:
                cost[currency] = cost.get(currency, 0.0) + cost_val
            equiv_val = float(row.api_equivalent_cost or 0.0)
            if equiv_val > 0:
                equivalent_cost[currency] = equivalent_cost.get(currency, 0.0) + equiv_val

        decided = success + failed
        return {
            "calls": success + failed + cancelled,
            "success": success,
            "failed": failed,
            "cancelled": cancelled,
            "unpriced_calls": unpriced_calls,
            "subscription_calls": subscription_calls,
            "success_rate": round(success / decided, 6) if decided else None,
            "cost": {currency: round(amount, 6) for currency, amount in sorted(cost.items())},
            "api_equivalent_cost": {currency: round(amount, 6) for currency, amount in sorted(equivalent_cost.items())},
        }

    async def fetch_summary_aggregates(
        self,
        *,
        filters: UsageFilters | None = None,
        tz: tzinfo = UTC,
    ) -> UsageSummaryAggregates:
        """在 SQL 侧按维度、本地日与连续失败段三次轻聚合，避免把全表 ``api_calls`` 拉进 Python 内存。

        结果经 :func:`lib.billing.usage_summary.build_summary_from_aggregates` 组装后，
        与 ``build_summary(fetch_summary_rows(...))`` 保持逐字段同口径。
        """
        flt = filters or UsageFilters()
        since_day, until_day = validate_explicit_window(tz=tz, since=flt.since, until=flt.until)
        base_clauses = [ApiCall.status != CallStatus.PENDING, *usage_filter_clauses(flt)]

        dimensions = await self._fetch_summary_dimensions(base_clauses)
        if not dimensions:
            return UsageSummaryAggregates(dimensions=[], daily=[], consecutive_failures=[])

        _, primary_currency, min_started_at, max_started_at, non_agent_failed = summarize_dimension_bounds(dimensions)

        daily: list[UsageDailyRow] = []
        if (
            min_started_at is not None
            and max_started_at is not None
            and not (since_day is not None and until_day is not None and since_day > until_day)
        ):
            approx_first = since_day or min_started_at.astimezone(tz).date()
            approx_last = until_day or max_started_at.astimezone(tz).date()
            # DST 午夜回拨至多使单个本地日偏移 ±1 天；超过上限 + 2 天必然超限，跳过日桶查询。
            if (approx_last - approx_first).days + 1 > MAX_DAILY_BUCKETS + 2:
                raise UsageWindowTooWideError(f"窗口 {approx_first} ~ {approx_last} 超过 {MAX_DAILY_BUCKETS} 个日桶")
            daily = await self._fetch_summary_daily(
                base_clauses,
                tz=tz,
                start=min_started_at,
                end=max_started_at,
                primary_currency=primary_currency,
            )

        consecutive_failures: list[UsageConsecutiveFailureRow] = []
        if flt.agent is not True and non_agent_failed >= MIN_ATTENTION_FAILED:
            consecutive_failures = await self._fetch_consecutive_failures(base_clauses)

        return UsageSummaryAggregates(
            dimensions=dimensions,
            daily=daily,
            consecutive_failures=consecutive_failures,
        )

    async def _fetch_summary_dimensions(self, base_clauses: list[ColumnElement[bool]]) -> list[UsageDimensionRow]:
        is_sub = ApiCall.billing_mode == "subscription"
        not_sub = or_(ApiCall.billing_mode.is_(None), ~is_sub)
        unpriced = and_(not_sub, ApiCall.cost_amount.is_(None))
        metered_positive_cost = case((and_(not_sub, ApiCall.cost_amount > 0), ApiCall.cost_amount), else_=0.0)
        sub_positive_equiv = case(
            (and_(is_sub, ApiCall.api_equivalent_cost > 0), ApiCall.api_equivalent_cost), else_=0.0
        )
        currency_col = func.coalesce(func.nullif(ApiCall.currency, ""), "USD")
        is_agent_col = case((ApiCall.purpose == CallPurpose.ASSISTANT_SESSION, 1), else_=0)
        provider_key_col = case((ApiCall.purpose == CallPurpose.ASSISTANT_SESSION, ""), else_=ApiCall.provider)

        inner = self._scope_query(
            select(
                ApiCall.scope_kind.label("scope_kind"),
                ApiCall.project_name.label("project_name"),
                is_agent_col.label("is_agent"),
                provider_key_col.label("provider_key"),
                ApiCall.model.label("model"),
                currency_col.label("currency"),
                ApiCall.status.label("status"),
                ApiCall.call_type.label("call_type"),
                ApiCall.started_at.label("started_at"),
                case((unpriced, 1), else_=0).label("is_unpriced"),
                case((is_sub, 1), else_=0).label("is_sub"),
                metered_positive_cost.label("metered_cost"),
                sub_positive_equiv.label("equivalent_cost"),
                case((is_sub, func.coalesce(ApiCall.input_tokens, 0)), else_=0).label("sub_input_tokens"),
                case((is_sub, func.coalesce(ApiCall.output_tokens, 0)), else_=0).label("sub_output_tokens"),
                case((is_sub, func.coalesce(ApiCall.cache_read_tokens, 0)), else_=0).label("sub_cache_read_tokens"),
                case(
                    (
                        is_sub,
                        func.coalesce(ApiCall.cache_write_5m_tokens, 0)
                        + func.coalesce(ApiCall.cache_write_1h_tokens, 0),
                    ),
                    else_=0,
                ).label("sub_cache_write_tokens"),
            ).where(*base_clauses),
            ApiCall,
        ).subquery()

        stmt = select(
            inner.c.scope_kind,
            inner.c.project_name,
            inner.c.is_agent,
            inner.c.provider_key,
            inner.c.model,
            inner.c.currency,
            func.count().label("row_count"),
            func.sum(case((inner.c.status == CallStatus.SUCCESS, 1), else_=0)).label("success"),
            func.sum(case((inner.c.status == CallStatus.FAILED, 1), else_=0)).label("failed"),
            func.sum(case((inner.c.status == CallStatus.CANCELLED, 1), else_=0)).label("cancelled"),
            func.sum(inner.c.is_unpriced).label("unpriced"),
            func.sum(inner.c.is_sub).label("subscription_calls"),
            func.sum(inner.c.metered_cost).label("metered_cost"),
            func.sum(inner.c.equivalent_cost).label("equivalent_cost"),
            func.sum(case((and_(inner.c.is_sub == 1, inner.c.call_type == "text"), 1), else_=0)).label(
                "sub_text_calls"
            ),
            func.sum(case((and_(inner.c.is_sub == 1, inner.c.call_type == "image"), 1), else_=0)).label(
                "sub_image_calls"
            ),
            func.sum(case((and_(inner.c.is_sub == 1, inner.c.call_type == "video"), 1), else_=0)).label(
                "sub_video_calls"
            ),
            func.sum(case((and_(inner.c.is_sub == 1, inner.c.call_type == "audio"), 1), else_=0)).label(
                "sub_audio_calls"
            ),
            func.sum(case((and_(inner.c.is_sub == 1, inner.c.call_type == "decision"), 1), else_=0)).label(
                "sub_decision_calls"
            ),
            func.sum(inner.c.sub_input_tokens).label("sub_input_tokens"),
            func.sum(inner.c.sub_output_tokens).label("sub_output_tokens"),
            func.sum(inner.c.sub_cache_read_tokens).label("sub_cache_read_tokens"),
            func.sum(inner.c.sub_cache_write_tokens).label("sub_cache_write_tokens"),
            func.min(inner.c.started_at).label("min_started_at"),
            func.max(inner.c.started_at).label("max_started_at"),
        ).group_by(
            inner.c.scope_kind,
            inner.c.project_name,
            inner.c.is_agent,
            inner.c.provider_key,
            inner.c.model,
            inner.c.currency,
        )

        rows = (await self.session.execute(stmt)).all()
        return [
            UsageDimensionRow(
                scope_kind=str(row.scope_kind or "project"),
                project_name=row.project_name,
                agent=bool(row.is_agent),
                provider=str(row.provider_key or ""),
                model=str(row.model),
                currency=str(row.currency or "USD"),
                row_count=int(row.row_count or 0),
                success=int(row.success or 0),
                failed=int(row.failed or 0),
                cancelled=int(row.cancelled or 0),
                unpriced=int(row.unpriced or 0),
                subscription_calls=int(row.subscription_calls or 0),
                metered_cost=float(row.metered_cost or 0.0),
                equivalent_cost=float(row.equivalent_cost or 0.0),
                sub_text_calls=int(row.sub_text_calls or 0),
                sub_image_calls=int(row.sub_image_calls or 0),
                sub_video_calls=int(row.sub_video_calls or 0),
                sub_audio_calls=int(row.sub_audio_calls or 0),
                sub_decision_calls=int(row.sub_decision_calls or 0),
                sub_input_tokens=int(row.sub_input_tokens or 0),
                sub_output_tokens=int(row.sub_output_tokens or 0),
                sub_cache_read_tokens=int(row.sub_cache_read_tokens or 0),
                sub_cache_write_tokens=int(row.sub_cache_write_tokens or 0),
                min_started_at=as_utc(row.min_started_at) if row.min_started_at is not None else None,
                max_started_at=as_utc(row.max_started_at) if row.max_started_at is not None else None,
            )
            for row in rows
        ]

    async def _fetch_summary_daily(
        self,
        base_clauses: list[ColumnElement[bool]],
        *,
        tz: tzinfo,
        start: datetime,
        end: datetime,
        primary_currency: str | None,
    ) -> list[UsageDailyRow]:
        dialect_name = self.session.get_bind().dialect.name
        local_day_expr = _local_day_sql_expr(dialect_name, tz=tz, start=start, end=end)
        is_sub = ApiCall.billing_mode == "subscription"
        not_sub = or_(ApiCall.billing_mode.is_(None), ~is_sub)
        unpriced = and_(not_sub, ApiCall.cost_amount.is_(None))
        currency_col = func.coalesce(func.nullif(ApiCall.currency, ""), "USD")

        inner_cols: list[Any] = [
            local_day_expr.label("local_day"),
            ApiCall.call_type.label("call_type"),
            ApiCall.status.label("status"),
            case((unpriced, 1), else_=0).label("is_unpriced"),
            case((is_sub, 1), else_=0).label("is_sub"),
        ]
        if primary_currency is not None:
            inner_cols.append(
                case(
                    (
                        and_(not_sub, ApiCall.cost_amount.is_not(None), currency_col == primary_currency),
                        ApiCall.cost_amount,
                    ),
                    else_=None,
                ).label("priced_cost")
            )

        inner = self._scope_query(select(*inner_cols).where(*base_clauses), ApiCall).subquery()

        outer_cols: list[Any] = [
            inner.c.local_day,
            inner.c.call_type,
            func.sum(case((inner.c.status == CallStatus.SUCCESS, 1), else_=0)).label("success"),
            func.sum(case((inner.c.status == CallStatus.FAILED, 1), else_=0)).label("failed"),
            func.sum(case((inner.c.status == CallStatus.CANCELLED, 1), else_=0)).label("cancelled"),
            func.sum(inner.c.is_unpriced).label("unpriced"),
            func.sum(inner.c.is_sub).label("subscription_calls"),
        ]
        if primary_currency is not None:
            outer_cols.append(func.sum(inner.c.priced_cost).label("priced_cost"))

        stmt = select(*outer_cols).group_by(inner.c.local_day, inner.c.call_type)

        rows = (await self.session.execute(stmt)).all()
        return [
            UsageDailyRow(
                day=row.local_day if isinstance(row.local_day, date) else date.fromisoformat(str(row.local_day)),
                media_type=str(row.call_type),
                success=int(row.success or 0),
                failed=int(row.failed or 0),
                cancelled=int(row.cancelled or 0),
                unpriced=int(row.unpriced or 0),
                subscription_calls=int(row.subscription_calls or 0),
                priced_cost=float(row.priced_cost)
                if primary_currency is not None and row.priced_cost is not None
                else None,
            )
            for row in rows
        ]

    async def _fetch_consecutive_failures(
        self,
        base_clauses: list[ColumnElement[bool]],
    ) -> list[UsageConsecutiveFailureRow]:
        target_clauses: list[ColumnElement[bool]] = [
            *base_clauses,
            ApiCall.status != CallStatus.CANCELLED,
            or_(ApiCall.purpose.is_(None), ApiCall.purpose != CallPurpose.ASSISTANT_SESSION),
            ApiCall.project_name.is_not(None),
            ApiCall.project_name != "",
            ApiCall.segment_id.is_not(None),
            ApiCall.segment_id != "",
        ]
        # 先走 idx_api_calls_status 筛出失败次数 ≥ 2 的候选目标，避免对所有成功分镜做窗口排序。
        failed_candidates = (
            self._scope_query(
                select(ApiCall.project_name, ApiCall.call_type, ApiCall.segment_id)
                .where(*target_clauses, ApiCall.status == CallStatus.FAILED)
                .group_by(ApiCall.project_name, ApiCall.call_type, ApiCall.segment_id)
                .having(func.count() >= MIN_ATTENTION_FAILED),
                ApiCall,
            )
        ).cte("failed_candidates")

        partition = (ApiCall.project_name, ApiCall.call_type, ApiCall.segment_id)
        order = (ApiCall.started_at.desc(), ApiCall.id.desc())
        non_failed_after = func.sum(case((ApiCall.status != CallStatus.FAILED, 1), else_=0)).over(
            partition_by=partition,
            order_by=order,
            rows=(None, 0),
        )
        rn = func.row_number().over(partition_by=partition, order_by=order)

        ranked = (
            self._scope_query(
                select(
                    ApiCall.project_name.label("project_name"),
                    ApiCall.call_type.label("call_type"),
                    ApiCall.segment_id.label("segment_id"),
                    ApiCall.started_at.label("started_at"),
                    ApiCall.error_code.label("error_code"),
                    non_failed_after.label("non_failed_after"),
                    rn.label("rn"),
                )
                .join(
                    failed_candidates,
                    and_(
                        ApiCall.project_name == failed_candidates.c.project_name,
                        ApiCall.call_type == failed_candidates.c.call_type,
                        ApiCall.segment_id == failed_candidates.c.segment_id,
                    ),
                )
                .where(*target_clauses),
                ApiCall,
            )
        ).subquery()

        stmt = (
            select(
                ranked.c.project_name,
                ranked.c.call_type,
                ranked.c.segment_id,
                func.count().label("streak_count"),
                func.min(ranked.c.started_at).label("first_failed_at"),
                func.max(ranked.c.started_at).label("last_failed_at"),
                func.max(case((ranked.c.rn == 1, ranked.c.error_code), else_=None)).label("last_error_code"),
            )
            .where(ranked.c.non_failed_after == 0)
            .group_by(ranked.c.project_name, ranked.c.call_type, ranked.c.segment_id)
            .having(func.count() >= MIN_ATTENTION_FAILED)
        )

        rows = (await self.session.execute(stmt)).all()
        return [
            UsageConsecutiveFailureRow(
                project_name=str(row.project_name),
                media_type=str(row.call_type),
                segment_id=str(row.segment_id),
                count=int(row.streak_count),
                first_failed_at=as_utc(row.first_failed_at),
                last_failed_at=as_utc(row.last_failed_at),
                last_error_code=row.last_error_code,
            )
            for row in rows
        ]

    async def fetch_summary_rows(self, *, filters: UsageFilters | None = None) -> list[UsageSummaryRow]:
        """期间内可聚合的调用行（轻投影）；pending 行不参与任何汇总口径。"""
        stmt = select(
            ApiCall.id,
            ApiCall.project_name,
            ApiCall.scope_kind,
            ApiCall.call_type,
            ApiCall.provider,
            ApiCall.model,
            ApiCall.status,
            ApiCall.started_at,
            ApiCall.cost_amount,
            ApiCall.currency,
            ApiCall.segment_id,
            ApiCall.error_code,
            ApiCall.purpose,
            ApiCall.billing_mode,
            ApiCall.api_equivalent_cost,
            ApiCall.input_tokens,
            ApiCall.output_tokens,
            ApiCall.cache_read_tokens,
            ApiCall.cache_write_5m_tokens,
            ApiCall.cache_write_1h_tokens,
        ).where(ApiCall.status != CallStatus.PENDING, *usage_filter_clauses(filters or UsageFilters()))
        stmt = self._scope_query(stmt, ApiCall)

        return [
            UsageSummaryRow(
                id=row.id,
                project_name=row.project_name,
                scope_kind=row.scope_kind,
                media_type=row.call_type,
                provider=row.provider,
                model=row.model,
                status=row.status,
                started_at=row.started_at,
                cost_amount=row.cost_amount,
                currency=row.currency or "USD",
                segment_id=row.segment_id,
                error_code=row.error_code,
                agent=row.purpose == CallPurpose.ASSISTANT_SESSION,
                billing_mode=row.billing_mode or "metered",
                api_equivalent_cost=row.api_equivalent_cost,
                input_tokens=int(row.input_tokens or 0),
                output_tokens=int(row.output_tokens or 0),
                cache_read_tokens=int(row.cache_read_tokens or 0),
                cache_write_tokens=int(row.cache_write_5m_tokens or 0) + int(row.cache_write_1h_tokens or 0),
            )
            for row in (await self.session.execute(stmt)).all()
        ]

    async def fetch_usage_filter_options(
        self, *, agent: bool | None = None, locale: str = DEFAULT_LOCALE
    ) -> UsageFilterOptions:
        """筛选候选值：期间不限的 distinct，不受本次筛选影响，好让下拉项在筛选后不消失。

        ``agent`` 选定视图：``False`` 只列生成调用的项目、供应商与模型，``True`` 只列 Agent 会话的，
        ``None`` 不分视图。
        """
        view = _view_clauses(agent)
        projects_stmt = self._scope_query(
            select(ApiCall.project_name).where(*view, ApiCall.project_name.is_not(None)).distinct(), ApiCall
        )
        models_stmt = self._scope_query(select(ApiCall.provider, ApiCall.model).where(*view).distinct(), ApiCall)

        projects = sorted({row[0] for row in (await self.session.execute(projects_stmt)).all()})
        models = sorted({(row.provider, row.model) for row in (await self.session.execute(models_stmt)).all()})
        provider_ids = {provider for provider, _ in models}
        labels = await self.provider_display_names(provider_ids, locale=locale)

        return UsageFilterOptions(
            projects=projects,
            providers=[(provider, labels[provider]) for provider in sorted(provider_ids)],
            models=models,
        )

    async def list_agent_sessions(
        self,
        *,
        filters: UsageFilters | None = None,
        limit: int = 20,
        cursor: UsageSessionCursor | None = None,
    ) -> dict[str, Any]:
        """按最近一轮的时间倒序取一页 Agent 会话；每个会话一行。

        ``filters`` 与记录列表同口径，先筛记录再按会话聚合（会话只含落在筛选内的记录）。``session_id``
        为空的记录不成会话，不出现在这里。返回 ``{"items", "next_cursor", "total"}``。
        """
        clauses = [
            *usage_filter_clauses(replace(filters or UsageFilters(), agent=True)),
            ApiCall.session_id.is_not(None),
            ApiCall.status != CallStatus.PENDING,
        ]
        last_started = func.max(ApiCall.started_at)
        if cursor is None:
            page_stmt = (
                select(
                    ApiCall.session_id.label("session_id"),
                    last_started.label("last_started_at"),
                    func.count().over().label("total_sessions"),
                )
                .where(*clauses)
                .group_by(ApiCall.session_id)
                .order_by(last_started.desc(), ApiCall.session_id.desc())
                .limit(limit + 1)
            )
            heads = (await self.session.execute(self._scope_query(page_stmt, ApiCall))).all()
            total = int(heads[0].total_sessions) if heads else 0
        else:
            count_stmt = self._scope_query(
                select(func.count(func.distinct(ApiCall.session_id))).where(*clauses),
                ApiCall,
            )
            total = (await self.session.execute(count_stmt)).scalar() or 0
            page_stmt = (
                select(ApiCall.session_id.label("session_id"), last_started.label("last_started_at"))
                .where(*clauses)
                .group_by(ApiCall.session_id)
                .having(
                    or_(
                        last_started < cursor.last_started_at,
                        and_(last_started == cursor.last_started_at, ApiCall.session_id < cursor.session_id),
                    )
                )
                .order_by(last_started.desc(), ApiCall.session_id.desc())
                .limit(limit + 1)
            )
            heads = (await self.session.execute(self._scope_query(page_stmt, ApiCall))).all()

        page = heads[:limit]
        if not page:
            return {"items": [], "next_cursor": None, "total": total}
        next_cursor = (
            UsageSessionCursor(last_started_at=page[-1].last_started_at, session_id=page[-1].session_id)
            if len(heads) > limit
            else None
        )

        session_ids = [row.session_id for row in page]
        in_page = [*clauses, ApiCall.session_id.in_(session_ids)]
        is_sub = ApiCall.billing_mode == "subscription"
        not_sub = or_(ApiCall.billing_mode.is_(None), ~is_sub)
        unpriced = and_(ApiCall.cost_amount.is_(None), not_sub)
        metered_cost_expr = case((and_(not_sub, ApiCall.cost_amount.is_not(None)), ApiCall.cost_amount), else_=None)
        sub_equiv_expr = case(
            (and_(is_sub, ApiCall.api_equivalent_cost.is_not(None)), ApiCall.api_equivalent_cost), else_=None
        )
        page_agg_stmt = (
            select(
                ApiCall.session_id,
                ApiCall.currency,
                ApiCall.model,
                func.min(ApiCall.project_name).label("project_name"),
                func.count().label("calls"),
                func.coalesce(func.sum(ApiCall.input_tokens), 0).label("input_tokens"),
                func.coalesce(func.sum(ApiCall.output_tokens), 0).label("output_tokens"),
                func.min(ApiCall.started_at).label("first_started_at"),
                func.sum(case((unpriced, 1), else_=0)).label("unpriced_calls"),
                func.sum(case((is_sub, 1), else_=0)).label("subscription_calls"),
                func.sum(metered_cost_expr).label("metered_cost"),
                func.sum(sub_equiv_expr).label("equiv_cost"),
            )
            .where(*in_page)
            .group_by(ApiCall.session_id, ApiCall.currency, ApiCall.model)
        )

        totals: dict[str, dict[str, Any]] = {}
        costs: dict[str, dict[str, float]] = {}
        equiv_costs: dict[str, dict[str, float]] = {}
        model_first_seen: dict[str, dict[str, datetime]] = {}
        for row in (await self.session.execute(self._scope_query(page_agg_stmt, ApiCall))).all():
            sid = row.session_id
            acc = totals.get(sid)
            first_seen_utc = as_utc(row.first_started_at)
            if acc is None:
                acc: dict[str, Any] = {
                    "project_name": row.project_name,
                    "calls": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "first_started_at": first_seen_utc,
                    "unpriced_calls": 0,
                    "subscription_calls": 0,
                }
                totals[sid] = acc
            else:
                if row.project_name is not None and (
                    acc["project_name"] is None or row.project_name < acc["project_name"]
                ):
                    acc["project_name"] = row.project_name
                if first_seen_utc < acc["first_started_at"]:
                    acc["first_started_at"] = first_seen_utc
            acc["calls"] += int(row.calls or 0)
            acc["input_tokens"] += int(row.input_tokens or 0)
            acc["output_tokens"] += int(row.output_tokens or 0)
            acc["unpriced_calls"] += int(row.unpriced_calls or 0)
            acc["subscription_calls"] += int(row.subscription_calls or 0)

            currency = row.currency or "USD"
            if row.metered_cost is not None:
                session_costs = costs.setdefault(sid, {})
                session_costs[currency] = session_costs.get(currency, 0.0) + float(row.metered_cost)
            if row.equiv_cost is not None:
                session_equiv = equiv_costs.setdefault(sid, {})
                session_equiv[currency] = session_equiv.get(currency, 0.0) + float(row.equiv_cost)

            seen = model_first_seen.setdefault(sid, {})
            prev = seen.get(row.model)
            if prev is None or first_seen_utc < prev:
                seen[row.model] = first_seen_utc

        titles = await self._session_titles(session_ids)
        items = []
        for head in page:
            acc = totals[head.session_id]
            ordered_models = [
                model
                for model, _first_seen in sorted(
                    model_first_seen.get(head.session_id, {}).items(),
                    key=lambda kv: (kv[1], kv[0] or ""),
                )
            ]
            items.append(
                {
                    "session_id": head.session_id,
                    "title": titles.get(head.session_id),
                    "session_deleted": head.session_id not in titles,
                    "project_name": acc["project_name"],
                    "models": ordered_models,
                    "calls": acc["calls"],
                    "input_tokens": acc["input_tokens"],
                    "output_tokens": acc["output_tokens"],
                    "cost": costs.get(head.session_id, {}),
                    "api_equivalent_cost": equiv_costs.get(head.session_id, {}),
                    "subscription_calls": acc["subscription_calls"],
                    "unpriced_calls": acc["unpriced_calls"],
                    "first_started_at": _record_iso(acc["first_started_at"]),
                    "last_started_at": _record_iso(head.last_started_at),
                }
            )
        return {
            "items": items,
            "next_cursor": next_cursor.encode() if next_cursor is not None else None,
            "total": total,
        }

    async def _session_titles(self, session_ids: list[str]) -> dict[str, str]:
        """``api_calls.session_id``（SDK 会话 id）→ 会话标题；会话元数据已删除的不在结果里。"""
        stmt = select(AgentSession.sdk_session_id, AgentSession.title).where(
            AgentSession.sdk_session_id.in_(session_ids)
        )
        rows = (await self.session.execute(self._scope_query(stmt, AgentSession))).all()
        return {sdk_session_id: title or "" for sdk_session_id, title in rows}

    async def list_agent_session_records(self, session_id: str) -> list[dict[str, Any]]:
        """一个 Agent 会话的全部记录，按时间正序；同一轮的几条记录写入时间相同，自然排在一起。"""
        stmt = (
            select(ApiCall)
            .where(*usage_filter_clauses(UsageFilters(agent=True)), ApiCall.session_id == session_id)
            .order_by(ApiCall.started_at, ApiCall.id)
        )
        rows = (await self.session.execute(self._scope_query(stmt, ApiCall))).scalars().all()
        return [_session_record_to_dict(row) for row in rows]


class UsageCursorError(ValueError):
    """游标串无法解码——不是合法 base64，或载荷不是 ``(started_at, id)``。"""


@dataclass(frozen=True)
class UsageFilters:
    """使用记录的筛选维度，``/usage/records`` 与 ``/usage/summary`` 同口径。

    ``providers`` / ``models`` / ``media_types`` 是多选，空元组表示该维度不筛。
    ``since`` / ``until`` 是作用于 ``started_at`` 的半开区间 ``[since, until)``。
    """

    scope_kind: str | None = None
    project_name: str | None = None
    providers: tuple[str, ...] = ()
    models: tuple[str, ...] = ()
    media_types: tuple[str, ...] = ()
    since: datetime | None = None
    until: datetime | None = None
    agent: bool | None = None


_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _utc_epoch_seconds(value: datetime) -> int:
    return int((as_utc(value) - _UNIX_EPOCH).total_seconds())


def _local_day_sql_expr(
    dialect_name: str,
    *,
    tz: tzinfo,
    start: datetime,
    end: datetime,
) -> ColumnElement[Any]:
    """构造 SQLite / PostgreSQL 兼容的本地日分组表达式。

    用 :func:`utc_offset_segments` 算出时间窗内 ``tz`` 的精确 UTC 偏移分段，两端方言按同一套
    跳变点做秒级偏移，保证与 Python ``ZoneInfo`` 在 DST 切换、半小时/45 分钟偏移上完全一致。
    """
    transitions, final_offset = utc_offset_segments(tz, start, end)
    if dialect_name == "sqlite":
        # SQLite < 3.49 在 date()/unixepoch() 里会把 .9995 及以上的微秒进位到下一秒，
        # 截断到整秒（YYYY-MM-DD HH:MM:SS）可保证跨所有 SQLite 版本不把 23:59:59.999999 推到次日。
        started_sec = func.substr(ApiCall.started_at, 1, 19)
        if not transitions:
            if final_offset == 0:
                return func.date(started_sec)
            return func.date(started_sec, f"{final_offset:+d} seconds")
        epoch_col = func.unixepoch(started_sec)
        modifier = case(
            *[(epoch_col < _utc_epoch_seconds(bound), f"{offset:+d} seconds") for bound, offset in transitions],
            else_=f"{final_offset:+d} seconds",
        )
        return func.date(started_sec, modifier)

    if not transitions:
        shifted: Any = (
            ApiCall.started_at
            if final_offset == 0
            else ApiCall.started_at + literal(timedelta(seconds=final_offset), type_=Interval())
        )
    else:
        offset_interval = case(
            *[
                (ApiCall.started_at < bound, literal(timedelta(seconds=offset), type_=Interval()))
                for bound, offset in transitions
            ],
            else_=literal(timedelta(seconds=final_offset), type_=Interval()),
        )
        shifted = ApiCall.started_at + offset_interval
    return cast(func.timezone("UTC", shifted), Date)


def _view_clauses(agent: bool | None) -> list[ColumnElement[bool]]:
    """按视图筛记录。来源为空的记录不是 Agent 记录。"""
    if agent is None:
        return []
    if agent:
        return [ApiCall.purpose == CallPurpose.ASSISTANT_SESSION]
    return [or_(ApiCall.purpose.is_(None), ApiCall.purpose != CallPurpose.ASSISTANT_SESSION)]


def usage_filter_clauses(filters: UsageFilters) -> list[ColumnElement[bool]]:
    """把 ``UsageFilters`` 展开成 WHERE 子句。

    非项目调用按 scope_kind 筛选。
    """
    clauses: list[ColumnElement[bool]] = []
    if filters.scope_kind:
        clauses.append(ApiCall.scope_kind == filters.scope_kind)
    if filters.project_name is not None:
        clauses.append(ApiCall.project_name == filters.project_name)
    if filters.providers:
        clauses.append(ApiCall.provider.in_(filters.providers))
    if filters.models:
        clauses.append(ApiCall.model.in_(filters.models))
    if filters.media_types:
        clauses.append(ApiCall.call_type.in_(filters.media_types))
    if filters.since is not None:
        clauses.append(ApiCall.started_at >= as_utc(filters.since))
    if filters.until is not None:
        clauses.append(ApiCall.started_at < as_utc(filters.until))
    clauses.extend(_view_clauses(filters.agent))
    return clauses


def _records_base_clauses(
    filters: UsageFilters,
    *,
    statuses: tuple[str, ...],
    segment_ids: tuple[str, ...],
) -> list[ColumnElement[bool]]:
    """记录列表的完整 WHERE：共享维度 + 状态/分镜多选 + 「有任务的 pending 不出现」。

    ``status=pending`` 且 ``task_id`` 非空的行由它服务的那个生成任务代表（进行中区读任务
    store），列表里再出现一次就是重复；无任务的 pending 调用没有别的代表，必须留下。
    """
    clauses = usage_filter_clauses(filters)
    if statuses:
        clauses.append(ApiCall.status.in_(statuses))
    if segment_ids:
        clauses.append(ApiCall.segment_id.in_(segment_ids))
    clauses.append(or_(ApiCall.status != CallStatus.PENDING, ApiCall.task_id.is_(None)))
    return clauses


@dataclass(frozen=True)
class UsageCursor:
    """keyset 分页的位置：上一页最后一行的 ``(started_at, id)``。

    对客户端不透明——只允许原样回传，故编码成 base64。
    """

    started_at: datetime
    id: int

    def encode(self) -> str:
        payload = json.dumps({"started_at": as_utc(self.started_at).isoformat(), "id": self.id})
        return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")

    @classmethod
    def decode(cls, raw: str) -> UsageCursor:
        try:
            payload = json.loads(base64.b64decode(raw.encode("ascii"), altchars=b"-_", validate=True))
            started_at = payload["started_at"]
            cursor_id = payload["id"]
            if not isinstance(started_at, str) or type(cursor_id) is not int or not 1 <= cursor_id <= 2**31 - 1:
                raise ValueError("游标字段类型或范围无效")
            return cls(started_at=as_utc(datetime.fromisoformat(started_at)), id=cursor_id)
        except (binascii.Error, LookupError, OverflowError, TypeError, UnicodeError, ValueError) as exc:
            raise UsageCursorError(f"无法解码的游标: {raw!r}") from exc


@dataclass(frozen=True)
class UsageSessionCursor:
    """会话列表 keyset 分页的位置：上一页最后一个会话的 ``(最近一轮时间, session_id)``。"""

    last_started_at: datetime
    session_id: str

    def encode(self) -> str:
        payload = json.dumps(
            {"last_started_at": as_utc(self.last_started_at).isoformat(), "session_id": self.session_id}
        )
        return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")

    @classmethod
    def decode(cls, raw: str) -> UsageSessionCursor:
        try:
            payload = json.loads(base64.b64decode(raw.encode("ascii"), altchars=b"-_", validate=True))
            last_started_at = payload["last_started_at"]
            session_id = payload["session_id"]
            if not isinstance(last_started_at, str) or not isinstance(session_id, str) or not session_id:
                raise ValueError("游标字段类型或范围无效")
            return cls(last_started_at=as_utc(datetime.fromisoformat(last_started_at)), session_id=session_id)
        except (binascii.Error, LookupError, OverflowError, TypeError, UnicodeError, ValueError) as exc:
            raise UsageCursorError(f"无法解码的游标: {raw!r}") from exc


def _record_iso(value: datetime | None) -> str | None:
    """记录里的时刻一律输出 UTC ISO 串。

    不能直接 ``isoformat``：SQLite 的 ``DateTime(timezone=True)`` 取回来是 naive 的，
    不带偏移量的串会被前端按浏览器本地时区解读，同一行在 SQLite 与 PostgreSQL 上还会
    得到不同含义。
    """
    return as_utc(value).isoformat() if value is not None else None


def _record_to_dict(row: ApiCall, task_type: str | None) -> dict[str, Any]:
    """一次调用的列表投影。``user_id`` 不出现在响应里。"""
    return {
        "id": row.id,
        "project_name": row.project_name,
        "scope_kind": row.scope_kind,
        "purpose": row.purpose,
        "task_id": row.task_id,
        "task_type": task_type,
        "media_type": row.call_type,
        "provider": row.provider,
        "model": row.model,
        "status": row.status,
        "error_code": row.error_code,
        "error_params": row.error_params,
        "error_message": row.error_message,
        "segment_id": row.segment_id,
        "output_path": row.output_path,
        "started_at": _record_iso(row.started_at),
        "finished_at": _record_iso(row.finished_at),
        "duration_ms": row.duration_ms,
        "billing_mode": row.billing_mode or "metered",
        "cost_amount": row.cost_amount,
        "api_equivalent_cost": row.api_equivalent_cost,
        "unpriced_reason": row.unpriced_reason,
        "currency": row.currency,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "cache_read_tokens": row.cache_read_tokens,
        "cache_write_5m_tokens": row.cache_write_5m_tokens,
        "cache_write_1h_tokens": row.cache_write_1h_tokens,
        "usage_tokens": row.usage_tokens,
        "image_input_tokens": row.image_input_tokens,
        "image_output_tokens": row.image_output_tokens,
        "text_input_tokens": row.text_input_tokens,
        "text_output_tokens": row.text_output_tokens,
        "resolution": row.resolution,
        "duration_seconds": row.duration_seconds,
        "aspect_ratio": row.aspect_ratio,
        "session_id": row.session_id,
    }


def _record_detail_to_dict(row: ApiCall, task_type: str | None) -> dict[str, Any]:
    """详情比列表多三项重载荷：提示词全文、输入与最后一次供应商响应。"""
    return {
        **_record_to_dict(row, task_type),
        "prompt": row.prompt,
        "inputs": row.inputs,
        "last_provider_response": row.last_provider_response,
    }


SESSION_PROMPT_PREVIEW_CHARS = 300


def _session_record_to_dict(row: ApiCall) -> dict[str, Any]:
    """会话明细里一条记录的投影：时间、这一轮的用户消息、模型、各项 token 与费用。"""
    prompt = row.prompt
    if prompt is not None and len(prompt) > SESSION_PROMPT_PREVIEW_CHARS:
        prompt = prompt[:SESSION_PROMPT_PREVIEW_CHARS] + "…"
    return {
        "id": row.id,
        "started_at": _record_iso(row.started_at),
        "status": row.status,
        "prompt": prompt,
        "provider": row.provider,
        "model": row.model,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "cache_read_tokens": row.cache_read_tokens,
        "cache_write_5m_tokens": row.cache_write_5m_tokens,
        "cache_write_1h_tokens": row.cache_write_1h_tokens,
        "billing_mode": row.billing_mode or "metered",
        "cost_amount": row.cost_amount,
        "api_equivalent_cost": row.api_equivalent_cost,
        "unpriced_reason": row.unpriced_reason,
        "currency": row.currency,
    }
