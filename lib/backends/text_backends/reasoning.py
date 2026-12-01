"""文本调用端点的推理强度协议边界与出站线格式编码（ADR 0104）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final, Literal, cast

from arcreel_catalog_core import REASONING_EFFORTS, ReasoningEffort
from lib.capabilities.kernel import CapabilitySnapshot, Endpoint
from lib.infra.retry import NonRetryableError


class UnsupportedReasoningEffortError(NonRetryableError):
    """请求的推理强度不被当前调用端点或生效模型能力支持。"""

    def __init__(
        self,
        *,
        effort: str,
        endpoint: str,
        supported: tuple[str, ...],
        model: str | None = None,
        provider: str | None = None,
        reason: Literal["endpoint", "model"] = "endpoint",
    ) -> None:
        self.effort = effort
        self.endpoint = endpoint
        self.supported = supported
        self.model = model
        self.provider = provider
        self.reason = reason
        target = f"{provider}/{model}" if provider and model else (model or endpoint)
        if supported:
            allowed = ", ".join(supported)
            message = f"{target}（端点 {endpoint}）不支持推理强度 {effort!r}，可用档位：{allowed}。"
        else:
            message = f"{target}（端点 {endpoint}）不支持显式推理强度 {effort!r}。"
        super().__init__(message)


@dataclass(frozen=True)
class TextEndpointProtocol:
    """文本调用端点的协议方言与可表达推理强度集合。"""

    endpoint: str
    expressible_efforts: tuple[ReasoningEffort, ...]
    wire_format: str


TEXT_ENDPOINT_PROTOCOLS: Final[Mapping[str, TextEndpointProtocol]] = MappingProxyType(
    {
        "openai-responses": TextEndpointProtocol(
            endpoint="openai-responses",
            expressible_efforts=("off", "low", "medium", "high", "xhigh", "max"),
            wire_format="openai_responses",
        ),
        "openai-chat": TextEndpointProtocol(
            endpoint="openai-chat",
            expressible_efforts=("off", "low", "medium", "high", "xhigh", "max"),
            wire_format="openai_chat",
        ),
        "dashscope-chat": TextEndpointProtocol(
            endpoint="dashscope-chat",
            expressible_efforts=("off", "low", "medium", "high", "xhigh", "max"),
            wire_format="dashscope_chat",
        ),
        "ark-chat": TextEndpointProtocol(
            endpoint="ark-chat",
            expressible_efforts=("off", "low", "medium", "high"),
            wire_format="ark_chat",
        ),
        "agnes-chat": TextEndpointProtocol(
            endpoint="agnes-chat",
            expressible_efforts=("off", "low", "medium", "high", "xhigh"),
            wire_format="agnes_chat",
        ),
        "gemini-generate": TextEndpointProtocol(
            endpoint="gemini-generate",
            expressible_efforts=("low", "medium", "high"),
            wire_format="gemini_thinking_level",
        ),
        "anthropic-messages": TextEndpointProtocol(
            endpoint="anthropic-messages",
            expressible_efforts=("off", "low", "medium", "high", "xhigh", "max"),
            wire_format="anthropic_messages",
        ),
        "grok-chat": TextEndpointProtocol(
            endpoint="grok-chat",
            expressible_efforts=("off", "low", "medium", "high", "xhigh"),
            wire_format="grok_grpc",
        ),
    }
)


def text_endpoint_protocol(endpoint: str) -> TextEndpointProtocol:
    protocol = TEXT_ENDPOINT_PROTOCOLS.get(endpoint)
    if protocol is None:
        raise ValueError(f"unknown text endpoint protocol: {endpoint!r}")
    return protocol


def text_endpoint(endpoint: str) -> Endpoint:
    """按端点协议方言构造文本能力内核 Endpoint 描述。"""
    protocol = text_endpoint_protocol(endpoint)
    return Endpoint("text", reasoning_efforts=protocol.expressible_efforts)


def validate_reasoning_effort(
    effort: str | None,
    *,
    endpoint: str,
    snapshot: CapabilitySnapshot | None = None,
    provider: str | None = None,
    model: str | None = None,
) -> ReasoningEffort | None:
    """校验显式推理强度是否在端点协议边界与模型生效能力范围内；未指定时返回 None。"""
    if effort is None:
        return None
    protocol = text_endpoint_protocol(endpoint)
    if effort not in REASONING_EFFORTS or effort not in protocol.expressible_efforts:
        raise UnsupportedReasoningEffortError(
            effort=effort,
            endpoint=endpoint,
            supported=protocol.expressible_efforts,
            provider=provider,
            model=model,
            reason="endpoint",
        )
    if snapshot is not None:
        effective = snapshot.effective.get("reasoning_efforts")
        if effective is not None and effort not in effective:
            raise UnsupportedReasoningEffortError(
                effort=effort,
                endpoint=endpoint,
                supported=tuple(effective),
                provider=provider,
                model=model,
                reason="model",
            )
    return cast(ReasoningEffort, effort)


def encode_openai_chat_reasoning(endpoint: str, effort: ReasoningEffort) -> tuple[str | None, dict[str, Any]]:
    """按 Chat Completions 方言编码推理强度，返回 (reasoning_effort, extra_body)。"""
    protocol = text_endpoint_protocol(endpoint)
    if effort not in protocol.expressible_efforts:
        raise UnsupportedReasoningEffortError(effort=effort, endpoint=endpoint, supported=protocol.expressible_efforts)
    if endpoint == "openai-chat":
        return ("none" if effort == "off" else effort), {}
    if endpoint == "dashscope-chat":
        if effort == "off":
            return None, {"enable_thinking": False}
        return effort, {"enable_thinking": True}
    if endpoint == "ark-chat":
        if effort == "off":
            return None, {"thinking": {"type": "disabled"}}
        return effort, {"thinking": {"type": "enabled"}}
    if endpoint == "agnes-chat":
        if effort == "off":
            return None, {"enable_thinking": False}
        return effort, {"enable_thinking": True}
    raise ValueError(f"endpoint {endpoint!r} is not an OpenAI Chat Completions dialect")


def encode_openai_responses_reasoning(effort: ReasoningEffort) -> dict[str, str]:
    """编码 OpenAI Responses API 的 ``reasoning`` 对象。"""
    protocol = text_endpoint_protocol("openai-responses")
    if effort not in protocol.expressible_efforts:
        raise UnsupportedReasoningEffortError(
            effort=effort, endpoint="openai-responses", supported=protocol.expressible_efforts
        )
    return {"effort": "none" if effort == "off" else effort}


_GEMINI_LEVELS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "low": "LOW",
        "medium": "MEDIUM",
        "high": "HIGH",
    }
)


def encode_gemini_thinking_config(effort: ReasoningEffort) -> dict[str, str]:
    """编码 Gemini ``generationConfig.thinkingConfig``（仅真实 ``thinkingLevel`` 档位，不伪装 off 或 max）。"""
    level = _GEMINI_LEVELS.get(effort)
    if level is None:
        protocol = text_endpoint_protocol("gemini-generate")
        raise UnsupportedReasoningEffortError(
            effort=effort, endpoint="gemini-generate", supported=protocol.expressible_efforts
        )
    return {"thinking_level": level}


def encode_anthropic_reasoning(effort: ReasoningEffort) -> tuple[dict[str, str] | None, str | None]:
    """编码 Anthropic Messages 推理强度，返回 (thinking, output_config.effort)。"""
    protocol = text_endpoint_protocol("anthropic-messages")
    if effort not in protocol.expressible_efforts:
        raise UnsupportedReasoningEffortError(
            effort=effort, endpoint="anthropic-messages", supported=protocol.expressible_efforts
        )
    if effort == "off":
        return {"type": "disabled"}, None
    return None, effort


_GROK_EFFORTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "off": "none",
        "low": "low",
        "medium": "medium",
        "high": "high",
        "xhigh": "xhigh",
    }
)


def encode_grok_reasoning_effort(effort: ReasoningEffort) -> str:
    """编码 xAI Grok gRPC ``reasoning_effort``（proto 无 max，拒绝映射为 high/xhigh）。"""
    mapped = _GROK_EFFORTS.get(effort)
    if mapped is None:
        protocol = text_endpoint_protocol("grok-chat")
        raise UnsupportedReasoningEffortError(
            effort=effort, endpoint="grok-chat", supported=protocol.expressible_efforts
        )
    return mapped
