"""Agent 会话上下文窗口单一原子口径采集（Spec #4245 / Issue #4250）。

严禁混拼两套口径的分子与分母：
1. ``sdk_context_usage``：会话空闲时整组取自 SDK ``get_context_usage()`` 返回的
   ``totalTokens / maxTokens / percentage``；任一必需字段缺失或非法即整组放弃。
2. ``main_turn_fallback``：运行中或 SDK 无返回时整组回退为：
   - 分子：最近一次主对话 API 调用输入（``input_tokens + cache_read_input_tokens +
     cache_creation_input_tokens``，严格排除带 ``parent_tool_use_id`` 的子智能体调用，
     并按 ``message_id`` 合并分帧取各项最大值）；
   - 分母：同一模型的上下文窗口（优先取 SDK ``model_usage`` 中的 ``contextWindow``，
     兜底取模型目录条目的 ``context_length``）；未知上限时 ``max_tokens`` 与 ``percentage``
     均为 ``None``，绝不伪造默认窗口。
"""

import math
from collections.abc import Mapping
from typing import Any

from lib.agent.pricing import AgentPricing
from lib.catalog import query as catalog
from lib.db.base import utc_now
from server.agent_runtime.models import ContextUsageSnapshot
from server.agent_runtime.usage_extraction import RequestTokens, request_tokens


def _non_negative_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        if not math.isfinite(value):
            return None
    except OverflowError:
        return None
    if value < 0:
        return None
    return int(value)


def _positive_int(value: object) -> int | None:
    parsed = _non_negative_int(value)
    if parsed is None or parsed <= 0:
        return None
    return parsed


def _non_negative_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        if not math.isfinite(value):
            return None
        result = float(value)
    except OverflowError:
        return None
    if result < 0:
        return None
    return result


def snapshot_from_sdk_context_usage(
    raw: object,
    *,
    fallback_model: str | None = None,
) -> ContextUsageSnapshot | None:
    """将 SDK ``get_context_usage()`` 响应原子转为快照；字段不完整或非法时整组返回 ``None``。"""
    if not isinstance(raw, Mapping):
        return None
    used_tokens = _non_negative_int(raw.get("totalTokens"))
    max_tokens = _positive_int(raw.get("maxTokens"))
    raw_percentage = _non_negative_float(raw.get("percentage"))
    if used_tokens is None or max_tokens is None or raw_percentage is None:
        return None

    raw_model = raw.get("model")
    model = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else fallback_model
    percentage = round(min(max(raw_percentage, 0.0), 100.0), 2)
    return ContextUsageSnapshot(
        source="sdk_context_usage",
        model=model,
        used_tokens=used_tokens,
        max_tokens=max_tokens,
        percentage=percentage,
        updated_at=utc_now(),
    )


def snapshot_same_metrics(a: ContextUsageSnapshot | None, b: ContextUsageSnapshot | None) -> bool:
    """比较两份快照的业务字段（忽略 ``updated_at``），用于避免重复落库与广播。"""
    if a is b:
        return True
    if a is None or b is None:
        return False
    return (
        a.source == b.source
        and a.model == b.model
        and a.used_tokens == b.used_tokens
        and a.max_tokens == b.max_tokens
        and a.percentage == b.percentage
    )


class ContextUsageTracker:
    """单个活跃会话连接的回退口径追踪器。

    仅追踪主对话（``parent_tool_use_id is None``）的最近一次 API 调用输入，
    与同一模型的 SDK ``contextWindow`` / 目录 ``context_length`` 配对。
    """

    def __init__(self, *, pricing: AgentPricing | None = None) -> None:
        self._pricing = pricing or AgentPricing()
        self._main_requests: dict[str, tuple[str, RequestTokens]] = {}
        self._latest_main_message_id: str | None = None
        self._sdk_context_windows: dict[object, int] = {}
        self._model_keys: dict[str, object] = {}

    def reset(self) -> None:
        """清空旧分子与缓存窗口（模型/凭证切换或会话重置时调用）。"""
        self._main_requests.clear()
        self._latest_main_message_id = None
        self._sdk_context_windows.clear()

    def observe_message(self, msg: Mapping[str, Any]) -> bool:
        """读入一条序列化后的 SDK 消息；主对话最近请求输入有变化或会话重置时返回 ``True``。"""
        msg_type = msg.get("type")
        if msg_type == "conversation_reset":
            self.reset()
            return True
        if msg_type != "assistant":
            return False
        if msg.get("parent_tool_use_id") is not None:
            return False

        usage = msg.get("usage")
        message_id = msg.get("message_id")
        model = msg.get("model")
        if not isinstance(usage, Mapping) or not isinstance(message_id, str) or not message_id:
            return False
        if not isinstance(model, str) or not model.strip():
            return False

        tokens = request_tokens(usage)
        previous = self._main_requests.get(message_id)
        merged = tokens if previous is None else previous[1].merge_max(tokens)
        if merged.total_input <= 0:
            return False

        cleaned_model = model.strip()
        self._main_requests[message_id] = (cleaned_model, merged)
        if previous is None:
            self._latest_main_message_id = message_id
            return True
        return self._latest_main_message_id == message_id and merged.total_input != previous[1].total_input

    def observe_result_model_usage(self, model_usage: object) -> bool:
        """记录 ``ResultMessage.model_usage`` 中各模型报告的 SDK ``contextWindow``。"""
        if not isinstance(model_usage, Mapping):
            return False
        updated = False
        for name, entry in model_usage.items():
            if not name or not isinstance(entry, Mapping):
                continue
            window = _positive_int(entry.get("contextWindow"))
            if window is None:
                continue
            key = self._model_key(str(name))
            if self._sdk_context_windows.get(key) != window:
                self._sdk_context_windows[key] = window
                updated = True
            canonical = entry.get("canonicalModel")
            if isinstance(canonical, str) and canonical.strip():
                canonical_key = self._model_key(canonical.strip())
                if self._sdk_context_windows.get(canonical_key) != window:
                    self._sdk_context_windows[canonical_key] = window
                    updated = True
        return updated

    def build_fallback_snapshot(self) -> ContextUsageSnapshot | None:
        """按回退口径原子生成当前快照；尚无主对话调用输入时返回 ``None``。"""
        if self._latest_main_message_id is None:
            return None
        record = self._main_requests.get(self._latest_main_message_id)
        if record is None:
            return None
        model, tokens = record
        used_tokens = tokens.total_input
        if used_tokens <= 0:
            return None

        max_tokens = self._resolve_context_window(model)
        percentage = (
            round(min(max((used_tokens / max_tokens) * 100.0, 0.0), 100.0), 2) if max_tokens is not None else None
        )
        return ContextUsageSnapshot(
            source="main_turn_fallback",
            model=model,
            used_tokens=used_tokens,
            max_tokens=max_tokens,
            percentage=percentage,
            updated_at=utc_now(),
        )

    def _resolve_context_window(self, model: str) -> int | None:
        key = self._model_key(model)
        sdk_window = self._sdk_context_windows.get(key)
        if sdk_window is not None and sdk_window > 0:
            return sdk_window
        entry = self._find_catalog_entry(model)
        if entry is not None and entry.context_length is not None and entry.context_length > 0:
            return entry.context_length
        return None

    def _find_catalog_entry(self, model: str):
        binding_ref = self._pricing.entry_binding_for(model)
        return catalog.find_entry(
            model,
            media_type="text",
            binding=catalog.binding_key(binding_ref, "text") if binding_ref else None,
        )

    def _model_key(self, model: str) -> object:
        key = self._model_keys.get(model)
        if key is None:
            entry = self._find_catalog_entry(model)
            key = entry.key if entry is not None else ("unlisted", model.strip().lower())
            self._model_keys[model] = key
        return key
