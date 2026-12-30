"""视频后端注册与工厂。"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from arcreel_market_core.video_backend_contract import (
    VideoBackend,
    VideoCapabilities,
    VideoDraftUpgradeRequest,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.video_backends.metering import video_upgrade_usage, with_metering_capabilities
from lib.backends.video_backends.name_family import catalog_entry_of
from lib.backends.video_capabilities import VideoEndpointCapabilities, video_endpoint
from lib.billing.metering import Usage
from lib.capabilities.kernel import Endpoint

if TYPE_CHECKING:
    from arcreel_catalog_core import CatalogEntry

_BACKEND_FACTORIES: dict[str, Callable[..., VideoBackend]] = {}


def register_backend(name: str, factory: Callable[..., VideoBackend]) -> None:
    """注册一个视频后端工厂函数。"""
    _BACKEND_FACTORIES[name] = factory


def create_backend(name: str, **kwargs: Any) -> VideoBackend:
    """根据名称创建视频后端实例。"""
    if name not in _BACKEND_FACTORIES:
        raise ValueError(f"Unknown video backend: {name}")
    return _BACKEND_FACTORIES[name](**kwargs)


def video_capabilities_for_model(name: str, model_id: str, entry: CatalogEntry | None = None) -> VideoCapabilities:
    """读某后端对某 model 声明的视频能力 —— 纯查表，不构造实例（无需 api_key）。

    ``name`` 是 registry 名（内置侧由 ``ProviderSpec.registry_backend`` 给出，与 provider_id
    不必相同：gemini-aistudio / gemini-vertex 同映射到 ``gemini``）。展示层解析内置模型的
    布尔能力位走这里，使 backend 保持唯一真相源，不在注册表复制第二份能力声明。``entry`` 是模型对应的
    条目，backend 按它的名字认定通道能力；不给时按 ``model_id`` 现查（ADR 0013）。
    """
    factory = _BACKEND_FACTORIES.get(name)
    if factory is None:
        raise ValueError(f"Unknown video backend: {name}")
    caps_fn = getattr(factory, "video_capabilities_for_model", None)
    if caps_fn is None:
        raise ValueError(f"video backend {name!r} does not declare video_capabilities_for_model")
    caps = caps_fn(model_id, entry)
    if not isinstance(caps, VideoCapabilities):
        raise ValueError(f"video backend {name!r} video_capabilities_for_model returned {type(caps).__name__}")
    return caps


def describe_video_endpoint(name: str, model_id: str, entry: CatalogEntry | None) -> Endpoint:
    factory = _BACKEND_FACTORIES.get(name)
    if isinstance(factory, type) and issubclass(factory, VideoEndpointCapabilities):
        return factory.describe_video_endpoint(model_id, entry)
    return video_endpoint(video_capabilities_for_model(name, model_id, entry))


def effective_generate_audio_for_model(name: str, model_id: str, entry: CatalogEntry | None = None) -> bool:
    """读 backend 对默认执行档声明的有效 ``generate_audio`` 计价参数。

    未声明专属规则的 backend 沿用请求值；需要按 model / 默认档收窄的 backend 通过同名
    静态方法提供纯查询，避免估算侧复制执行实现。``entry`` 是模型对应的条目，与能力声明同一个。
    """
    factory = _BACKEND_FACTORIES.get(name)
    if factory is None:
        raise ValueError(f"Unknown video backend: {name}")
    effective_fn = getattr(factory, "effective_generate_audio_for_model", None)
    if effective_fn is None:
        return True
    result = effective_fn(model_id, entry)
    if not isinstance(result, bool):
        raise ValueError(f"video backend {name!r} effective_generate_audio_for_model returned {type(result).__name__}")
    return result


def backend_metered_usage(
    backend: VideoBackend, request: VideoGenerationRequest, result: VideoGenerationResult | None = None
) -> Usage | None:
    """调用通道实例按用量契约上报的这次请求的计量；通道没有声明 ``metered_usage`` 时为 ``None``。

    内置调用通道都声明了它（见 :mod:`lib.backends.video_backends.metering`），自定义供应商的包装层转交被包装
    的通道或按通用口径上报（见 :mod:`lib.custom_provider.metering`）。计量按实例装配时的条目认定模型
    （:func:`~lib.backends.video_backends.name_family.catalog_entry_of`），与它的能力和请求构造同一个来源。
    """
    metered_usage = getattr(backend, "metered_usage", None)
    if metered_usage is None:
        return None
    caps = getattr(backend, "snapshot_capabilities", None)
    if isinstance(caps, VideoCapabilities) and caps.resolutions is not None:
        request = with_metering_capabilities(request, caps)
    usage = metered_usage(backend.model, request, result, entry=catalog_entry_of(backend))
    if not isinstance(usage, Usage):
        raise ValueError(f"video backend {backend.name!r} metered_usage returned {type(usage).__name__}")
    return usage


def metered_usage_for_model(
    name: str,
    model_id: str,
    request: VideoGenerationRequest,
    result: VideoGenerationResult | None = None,
    *,
    entry: CatalogEntry | None = None,
) -> Usage:
    """按 registry 名读某后端对一个请求上报的计量 —— 纯计算，不构造实例；``result`` 为 ``None`` 时是提交前预估。

    ``entry`` 是模型对应的条目，调用通道按它认定模型（ADR 0013），与执行时实例装配的条目同一个。
    """
    factory = _BACKEND_FACTORIES.get(name)
    if factory is None:
        raise ValueError(f"Unknown video backend: {name}")
    metered_usage = getattr(factory, "metered_usage", None)
    if metered_usage is None:
        raise ValueError(f"video backend {name!r} does not declare metered_usage")
    usage = metered_usage(model_id, request, result, entry=entry)
    if not isinstance(usage, Usage):
        raise ValueError(f"video backend {name!r} metered_usage returned {type(usage).__name__}")
    return usage


def backend_metered_upgrade_usage(
    backend: VideoBackend, request: VideoDraftUpgradeRequest, result: VideoGenerationResult | None = None
) -> Usage:
    """转正片调用通道上报的独立计量；通道未覆写 ``metered_upgrade_usage`` 时走通用口径。"""
    metered_fn = getattr(backend, "metered_upgrade_usage", None)
    if metered_fn is not None:
        usage = metered_fn(backend.model, request, result, entry=catalog_entry_of(backend))
        if not isinstance(usage, Usage):
            raise ValueError(f"video backend {backend.name!r} metered_upgrade_usage returned {type(usage).__name__}")
        return usage
    return video_upgrade_usage(request, result)


def metered_upgrade_usage_for_model(
    name: str,
    model_id: str,
    request: VideoDraftUpgradeRequest,
    result: VideoGenerationResult | None = None,
    *,
    entry: CatalogEntry | None = None,
) -> Usage:
    """按 registry 名计算转正片请求的预估或结算计量。"""
    factory = _BACKEND_FACTORIES.get(name)
    if factory is None:
        raise ValueError(f"Unknown video backend: {name}")
    metered_fn = getattr(factory, "metered_upgrade_usage", None)
    if metered_fn is not None:
        usage = metered_fn(model_id, request, result, entry=entry)
        if not isinstance(usage, Usage):
            raise ValueError(f"video backend {name!r} metered_upgrade_usage returned {type(usage).__name__}")
        return usage
    return video_upgrade_usage(request, result)


def url_image_slots_of(backend_class: object) -> frozenset[str]:
    """视频调用通道类显式声明的外部图片 URL 支持槽位集合；未声明时抛 ``ValueError``。"""
    declared = getattr(backend_class, "URL_IMAGE_SLOTS", None)
    if not isinstance(declared, frozenset):
        raise ValueError(f"video backend {backend_class!r} does not declare URL_IMAGE_SLOTS")
    return declared


def required_url_image_slots_of(backend_class: object) -> frozenset[str]:
    """视频调用通道类声明强制走外部图片 URL 的槽位集合；未声明时为空集。"""
    declared = getattr(backend_class, "REQUIRED_URL_IMAGE_SLOTS", frozenset())
    if not isinstance(declared, frozenset):
        raise ValueError(f"video backend {backend_class!r} declares invalid REQUIRED_URL_IMAGE_SLOTS")
    return declared


def channel_url_image_slots(name: str) -> frozenset[str]:
    """读某个内置视频调用通道声明支持外部图片 URL 的槽位集合，不构造实例。"""
    factory = _BACKEND_FACTORIES.get(name)
    if factory is None:
        raise ValueError(f"Unknown video backend: {name}")
    return url_image_slots_of(factory)


def channel_required_url_image_slots(name: str) -> frozenset[str]:
    """读某个内置视频调用通道声明强制走外部图片 URL 的槽位集合，不构造实例。"""
    factory = _BACKEND_FACTORIES.get(name)
    if factory is None:
        raise ValueError(f"Unknown video backend: {name}")
    return required_url_image_slots_of(factory)
