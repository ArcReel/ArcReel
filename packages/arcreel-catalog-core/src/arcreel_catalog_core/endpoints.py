"""内置调用端点清单：目录数据里的端点声明按它校验，最低应用版本按它推导。

应用与目录构建共用这份清单。主仓测试校验清单与内置装配及自定义端点注册表一致。
修改方式与起始版本的填写规则见 ADR 0013。
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from .vocabulary import MediaType


@dataclass(frozen=True)
class BuiltinEndpoint:
    """一个内置调用端点。

    ``since`` 是起始版本，即第一个带这个端点的应用版本；基线端点不带起始版本。
    ``requires_output_token_rules`` 表示挂接它的图片模型按 ``image_output_tokens`` 计价时，条目须收录输出 token 估算规则。
    """

    media_type: MediaType
    since: str | None = None
    requires_output_token_rules: bool = False


@dataclass(frozen=True)
class ProviderEndpointOptions:
    """一个内置供应商在一个媒体类型下可挂接的内置调用端点与默认端点。"""

    endpoints: tuple[str, ...]
    default: str


def _baseline(media_type: MediaType, *names: str) -> dict[str, BuiltinEndpoint]:
    return dict.fromkeys(names, BuiltinEndpoint(media_type))


def _single(endpoint: str) -> ProviderEndpointOptions:
    return ProviderEndpointOptions((endpoint,), endpoint)


BUILTIN_ENDPOINTS: Final[Mapping[str, BuiltinEndpoint]] = MappingProxyType(
    {
        **_baseline(
            "text",
            "agnes-chat",
            "anthropic-messages",
            "ark-chat",
            "gemini-generate",
            "grok-chat",
            "openai-chat",
            "openai-responses",
        ),
        **_baseline(
            "image",
            "agnes-image-pixels",
            "agnes-image-tier",
            "ark-seedream-3",
            "ark-seedream-4",
            "dashscope-qwen-image",
            "dashscope-qwen-image-edit",
            "dashscope-wan-image",
            "gemini-image",
            "grok-image",
            "kling-image",
            "minimax-image",
            "vidu-image",
        ),
        "openai-images": BuiltinEndpoint("image", requires_output_token_rules=True),
        **_baseline(
            "video",
            "agnes-video-2",
            "agnes-video-2-5",
            "ark-seedance-1",
            "ark-seedance-2",
            "ark-seedance-2-5",
            "dashscope-always-on-video",
            "dashscope-reference-video",
            "dashscope-reference-voice-video",
            "dashscope-video",
            "dashscope-wan3-video",
            "gemini-vertex-video",
            "gemini-video",
            "grok-video-classic",
            "grok-video-mixed",
            "kling-video-audio",
            "kling-video-pro-audio",
            "kling-video-pro-silent",
            "kling-video-silent",
            "minimax-h3",
            "minimax-hailuo-v1",
            "minimax-hailuo-v1-fast",
            "minimax-s2v-01",
            "openai-video",
            "vidu-video-2",
            "vidu-video-generic",
            "vidu-video-q1",
            "vidu-video-q1-classic",
            "vidu-video-q2",
            "vidu-video-q2-fast",
            "vidu-video-q2-pro",
            "vidu-video-q3-fast",
            "vidu-video-q3-pro",
            "vidu-video-q3-reference",
            "vidu-video-q3-turbo",
        ),
        **_baseline("audio", "dashscope-tts", "gemini-tts", "minimax-tts"),
        "gemini-decisions": BuiltinEndpoint("decision", since="1.1.0"),
        "gemini-vertex-decisions": BuiltinEndpoint("decision", since="1.1.0"),
        "systemone": BuiltinEndpoint("decision", since="1.1.0"),
        "openai-decisions": BuiltinEndpoint("decision", since="1.1.0"),
        "kling-image-single": BuiltinEndpoint("image", since="0.35.1"),
        "kling-video-model-path": BuiltinEndpoint("video", since="0.35.1"),
        "dashscope-speech-synthesizer": BuiltinEndpoint("audio", since="0.35.1"),
        "gemini-interactions-video": BuiltinEndpoint("video", since="0.35.1"),
        "gemini-vertex-interactions-video": BuiltinEndpoint("video", since="0.35.1"),
        "vidu-video-q4": BuiltinEndpoint("video", since="0.35.1"),
        "breezeblue-tts": BuiltinEndpoint("audio", since="1.3.0"),
        "grok-tts": BuiltinEndpoint("audio", since="0.35.1"),
        "ark-agent-plan-tts": BuiltinEndpoint("audio", since="0.36.1"),
        "vidu-video-q3-drama": BuiltinEndpoint("video", since="0.37.1"),
        "vidu-video-q3-mix": BuiltinEndpoint("video", since="0.37.1"),
        "vidu-video-q3-ad": BuiltinEndpoint("video", since="0.37.1"),
        "minimax-h3-image": BuiltinEndpoint("image", since="0.37.1"),
        "kling-image-model-path": BuiltinEndpoint("image", since="0.38.1"),
        "dashscope-chat": BuiltinEndpoint("text", since="0.38.1"),
        "dashscope-pixverse-reference-video": BuiltinEndpoint("video", since="1.2.0"),
        "dashscope-pixverse-video": BuiltinEndpoint("video", since="0.39.1"),
        "dashscope-happywan-video": BuiltinEndpoint("video", since="0.40.1"),
        "dashscope-kling-v45-video": BuiltinEndpoint("video", since="1.2.0"),
        "dashscope-kling-flash-video": BuiltinEndpoint("video", since="1.2.0"),
        "dashscope-kling-omni-video": BuiltinEndpoint("video", since="1.2.0"),
        "dashscope-vidu-image": BuiltinEndpoint("image", since="0.39.1"),
        "dashscope-vidu-i25-image": BuiltinEndpoint("image", since="1.2.0"),
        "dashscope-kling-image": BuiltinEndpoint("image", since="0.40.1"),
        "dashscope-z-image": BuiltinEndpoint("image", since="1.2.0"),
    }
)

_SEEDREAM = ProviderEndpointOptions(("ark-seedream-3", "ark-seedream-4"), "ark-seedream-4")
_SEEDANCE = ProviderEndpointOptions(("ark-seedance-1", "ark-seedance-2", "ark-seedance-2-5"), "ark-seedance-2")

BUILTIN_PROVIDER_ENDPOINTS: Final[Mapping[str, Mapping[str, ProviderEndpointOptions]]] = MappingProxyType(
    {
        "agnes": {
            "decision": _single("systemone"),
            "text": _single("agnes-chat"),
            "image": ProviderEndpointOptions(("agnes-image-pixels", "agnes-image-tier"), "agnes-image-tier"),
            "video": ProviderEndpointOptions(("agnes-video-2", "agnes-video-2-5"), "agnes-video-2-5"),
        },
        "anthropic": {"text": _single("anthropic-messages")},
        "ark": {"text": _single("ark-chat"), "image": _SEEDREAM, "video": _SEEDANCE},
        "ark-agent-plan": {
            "text": _single("ark-chat"),
            "image": _SEEDREAM,
            "video": _SEEDANCE,
            "audio": _single("ark-agent-plan-tts"),
        },
        "ark-coding-plan": {"text": _single("ark-chat")},
        "dashscope": {
            "decision": _single("systemone"),
            "text": ProviderEndpointOptions(("dashscope-chat", "openai-chat"), "dashscope-chat"),
            "image": ProviderEndpointOptions(
                (
                    "dashscope-qwen-image",
                    "dashscope-wan-image",
                    "dashscope-qwen-image-edit",
                    "dashscope-z-image",
                    "dashscope-vidu-image",
                    "dashscope-vidu-i25-image",
                    "dashscope-kling-image",
                ),
                "dashscope-qwen-image",
            ),
            "video": ProviderEndpointOptions(
                (
                    "dashscope-video",
                    "dashscope-always-on-video",
                    "dashscope-reference-video",
                    "dashscope-reference-voice-video",
                    "dashscope-wan3-video",
                    "dashscope-pixverse-reference-video",
                    "dashscope-pixverse-video",
                    "dashscope-happywan-video",
                    "dashscope-kling-v45-video",
                    "dashscope-kling-flash-video",
                    "dashscope-kling-omni-video",
                ),
                "dashscope-always-on-video",
            ),
            "audio": ProviderEndpointOptions(("dashscope-tts", "dashscope-speech-synthesizer"), "dashscope-tts"),
        },
        "deepseek": {"text": _single("openai-chat")},
        "gemini-aistudio": {
            "decision": _single("gemini-decisions"),
            "text": _single("gemini-generate"),
            "image": _single("gemini-image"),
            "video": ProviderEndpointOptions(("gemini-video", "gemini-interactions-video"), "gemini-video"),
            "audio": _single("gemini-tts"),
        },
        "gemini-vertex": {
            "decision": _single("gemini-vertex-decisions"),
            "text": _single("gemini-generate"),
            "image": _single("gemini-image"),
            "video": ProviderEndpointOptions(
                ("gemini-vertex-video", "gemini-vertex-interactions-video"), "gemini-vertex-video"
            ),
            "audio": _single("gemini-tts"),
        },
        "breezeblue": {"audio": _single("breezeblue-tts")},
        "grok": {
            "text": _single("grok-chat"),
            "image": _single("grok-image"),
            "video": ProviderEndpointOptions(("grok-video-classic", "grok-video-mixed"), "grok-video-classic"),
            "audio": _single("grok-tts"),
        },
        "kimi-code": {"text": _single("anthropic-messages")},
        "kling": {
            "image": ProviderEndpointOptions(
                ("kling-image", "kling-image-single", "kling-image-model-path"), "kling-image"
            ),
            "video": ProviderEndpointOptions(
                (
                    "kling-video-pro-silent",
                    "kling-video-pro-audio",
                    "kling-video-audio",
                    "kling-video-silent",
                    "kling-video-model-path",
                ),
                "kling-video-pro-silent",
            ),
        },
        "minimax": {
            "text": _single("openai-chat"),
            "image": ProviderEndpointOptions(("minimax-image", "minimax-h3-image"), "minimax-image"),
            "video": ProviderEndpointOptions(
                ("minimax-hailuo-v1", "minimax-hailuo-v1-fast", "minimax-s2v-01", "minimax-h3"), "minimax-hailuo-v1"
            ),
            "audio": _single("minimax-tts"),
        },
        "minimax-coding-plan": {"text": _single("openai-chat")},
        "moonshot": {"text": _single("openai-chat")},
        "openai": {
            "decision": _single("openai-decisions"),
            "text": _single("openai-responses"),
            "image": _single("openai-images"),
            "video": _single("openai-video"),
        },
        "vidu": {
            "image": _single("vidu-image"),
            "video": ProviderEndpointOptions(
                (
                    "vidu-video-generic",
                    "vidu-video-q3-pro",
                    "vidu-video-q3-turbo",
                    "vidu-video-q3-fast",
                    "vidu-video-q3-reference",
                    "vidu-video-q3-drama",
                    "vidu-video-q3-mix",
                    "vidu-video-q3-ad",
                    "vidu-video-q2",
                    "vidu-video-q2-pro",
                    "vidu-video-q2-fast",
                    "vidu-video-q1",
                    "vidu-video-q1-classic",
                    "vidu-video-2",
                    "vidu-video-q4",
                ),
                "vidu-video-q3-turbo",
            ),
        },
        "xiaomi": {"text": _single("openai-chat")},
        "xiaomi-token-plan": {"text": _single("openai-chat")},
        "zhipu": {"text": _single("openai-chat")},
        "zhipu-coding-plan": {"text": _single("openai-chat")},
    }
)

ENDPOINT_DECLARATIONS_SINCE: str | None = "0.35.1"

_APP_VERSION = re.compile(r"\d+(\.\d+){0,2}")


def is_app_version(value: str) -> bool:
    """``value`` 是否是形如 ``0.34.0`` 的应用版本。"""
    return _APP_VERSION.fullmatch(value) is not None


def app_version_key(value: str) -> tuple[int, int, int]:
    """应用版本的数字比较键；省略的次版本、补丁号按 0 计，格式不合法时抛 ``ValueError``。"""
    if not is_app_version(value):
        raise ValueError(f"invalid application version: {value!r}")
    major, minor, patch = (*map(int, value.split(".")), 0, 0)[:3]
    return major, minor, patch


def provider_endpoint_options(provider_id: str, media_type: str) -> ProviderEndpointOptions | None:
    """内置供应商在这个媒体类型下的可选端点与默认端点；供应商或媒体类型没有声明时为 None。"""
    return BUILTIN_PROVIDER_ENDPOINTS.get(provider_id, {}).get(media_type)


def endpoint_version_floor(
    provider_id: str, media_type: str, endpoint: str, *, include_declaration_version: bool = True
) -> str | None:
    """挂接这个端点的官方收录供应商模型由端点决定的最低应用版本；没有下限时为 None。

    取两项中较高的那个：端点的起始版本；该供应商在这个媒体类型下有多个可选端点时，实例开始读取端点声明的版本。
    后者与模型是否挂默认端点无关：读取端点声明之前的实例按名字选端点，新模型可能被路由到别的端点。手写的最低应用版本
    由目录构建处理。已逐条核验的首发模型传 ``include_declaration_version=False`` 豁免声明读取版本，
    仍计入端点起始版本。
    """
    declared = BUILTIN_ENDPOINTS.get(endpoint)
    options = provider_endpoint_options(provider_id, media_type)
    floors = [declared.since] if declared is not None and declared.since is not None else []
    if (
        include_declaration_version
        and options is not None
        and len(options.endpoints) > 1
        and ENDPOINT_DECLARATIONS_SINCE is not None
    ):
        floors.append(ENDPOINT_DECLARATIONS_SINCE)
    return max(floors, key=app_version_key, default=None)
