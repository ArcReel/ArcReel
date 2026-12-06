"""共享校验函数，供多个 router 复用。"""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError, validate_reasoning_effort
from lib.catalog import query as catalog
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.model_setting_keys import MODEL_SETTING_MEDIA_TYPES
from lib.config.registry import PROVIDER_REGISTRY
from lib.config.resolver import (
    ConfigResolver,
    ProviderModel,
    TextTierKey,
    VideoBucketCapabilityError,
    VideoGenerationType,
    resolve_text_reasoning_effort_value,
    split_provider_model_pair,
)
from lib.infra.api_errors import BadRequestError, UnprocessableError


def split_video_backend_query(video_backend: str) -> tuple[str, str]:
    """把能力查询的 ``video_backend`` 查询参数拆成 ``(provider_id, model_id)``。

    只接受 ``provider/model``：裸 provider 不按目录推荐补模型（docs/adr/0099），与解析链同口径。拆不出两段时抛
    ``BadRequestError``（``video_backend_malformed``）。
    """
    provider_id, _, model_id = video_backend.partition("/")
    if not provider_id or not model_id:
        raise BadRequestError("video_backend_malformed", value=video_backend)
    return provider_id, model_id


def reject_retired_query_params(request: Request, *names: str) -> None:
    """已删除的查询参数按未知字段拒收（422），与请求体 ``extra="forbid"`` 的拒收同形。"""

    errors = [
        {
            "type": "extra_forbidden",
            "loc": ("query", name),
            "msg": "Extra inputs are not permitted",
            "input": request.query_params[name],
        }
        for name in names
        if name in request.query_params
    ]
    if errors:
        raise RequestValidationError(errors)


async def require_video_bucket_capability(project: dict, generation_type: VideoGenerationType) -> None:
    """视频生成入口预检：按任务类型桶解析全局 + 项目配置并过解析闸（``docs/adr/0054``）。

    解析出的模型缺该桶所需能力、或配置引用已不可用（模型被删 / 能力被改 / 供应商被删）时抛
    ``BadRequestError``（app 级 handler 本地化为 400），让用户在提交入口即看到修复指引，而不是
    任务面板里的异步失败。引用的模型不在供应商清单中（``ModelNotInCatalogError``）同属此类，原样
    抛出，由它的 app 级 handler 返回要求重新选择模型的 400。worker 执行时仍经同一解析闸独立校验，
    预检失效不放行执行。其余解析失败（如未配置任何供应商）沿用既有行为，留给 worker 在任务面板暴露。
    """
    from lib.db import async_session_factory
    from lib.video_runtime.resolution import VideoRuntime

    try:
        await VideoRuntime(ConfigResolver(async_session_factory)).read_bucket(project, generation_type)
    except VideoBucketCapabilityError as exc:
        raise BadRequestError(exc.code, **exc.params) from exc
    except ModelNotInCatalogError:
        raise
    except ValueError:
        return


async def require_audio_switch_supported(project: dict, generation_type: VideoGenerationType) -> None:
    """视频生成入口预检：成片恒有声的模型不接受「关闭音频」的配置。

    这类模型在该执行路径上没有音轨开关可下发（音轨形态 ``always_on``），关闭意图无法抵达供应商，
    却会让编排层按无声路径裁掉全部音色约束——用户拿到的是失去音色约束的有声成片。提交入口
    显式拒绝并说明修复路径，比让请求带着不可能实现的意图执行下去更可用。

    设置界面已按同一判据禁用开关，此处覆盖存量配置里已存「关闭」的项目。判据取自
    :func:`server.services.tasks.video_caps.resolve_audio_switch_conflict`，与 Agent 入队路径同源；
    解析失败一律放行（与 :func:`require_video_bucket_capability` 同口径），不把配置解析问题
    升级为提交期拒绝。
    """
    from server.services.tasks.video_caps import resolve_audio_switch_conflict

    conflict = await resolve_audio_switch_conflict(project, generation_type)
    if conflict is None:
        return
    provider_id, model_id = conflict
    raise BadRequestError("video_audio_switch_not_supported", provider=provider_id, model=model_id)


def validate_backend_value(value: str, field_name: str) -> None:
    """校验 ``provider/model`` 格式的 backend 字段值。

    只接受 ``provider/model`` 完整形态，provider 部分须是规范 provider id（``PROVIDER_REGISTRY`` 的 key 或 ``custom-`` 前缀）。legacy provider 名
    （``gemini``/``aistudio``/``vertex``/``seedance``）一律拒绝——它们是待清除的历史数据，由一次性项目迁移
    转为规范 id 后即不再被接受（见 ``docs/adr/0001``）。

    额外校验模型目录内登记模型的 ``media_type`` 与 ``field_name``（经 ``MODEL_SETTING_MEDIA_TYPES``）期望的
    一致（如 text 档位字段不接受 video 模型）；只对模型目录内登记的内置模型判定，目录外
    （自定义供应商等）无逐模型能力事实，放行交由供应商 API 把关，不做猜测。

    Raises:
        BadRequestError: 格式不合法、provider 不在注册表中、为 legacy 名、或 media_type 不匹配。
            字段名只进诊断信息，不进面向使用者的摘要。
    """
    if "/" not in value:
        raise BadRequestError("invalid_backend_format").with_diagnostic(f"field: {field_name}")
    provider_id, model_id = value.split("/", 1)
    if provider_id not in PROVIDER_REGISTRY and not provider_id.startswith("custom-"):
        raise BadRequestError("unknown_provider", value=provider_id).with_diagnostic(f"field: {field_name}")
    expected_media_type = MODEL_SETTING_MEDIA_TYPES.get(field_name)
    if expected_media_type is not None:
        model_info = catalog.get_model(provider_id, model_id)
        if model_info is not None and model_info.media_type != expected_media_type:
            raise BadRequestError(
                "backend_media_type_mismatch",
                provider=provider_id,
                model=model_id,
                expected=expected_media_type,
                actual=model_info.media_type,
            ).with_diagnostic(f"field: {field_name}")


def _effective_text_pair(
    settings: Mapping[str, str],
    project: Mapping[str, object] | None,
    tier: TextTierKey,
) -> ProviderModel | None:
    tier_key = f"text_backend_{tier}"
    candidates: list[object] = []
    if project is not None:
        candidates.extend([project.get(tier_key), project.get("default_text_backend")])
    candidates.extend([settings.get(tier_key), settings.get("default_text_backend")])
    for raw in candidates:
        pair = split_provider_model_pair(raw)
        if pair is not None:
            return ProviderModel(*pair)
    return None


async def validate_text_tier_reasoning_efforts(
    session: AsyncSession,
    *,
    settings: Mapping[str, str],
    project: Mapping[str, object] | None = None,
    tiers: tuple[TextTierKey, ...] = ("simple", "complex"),
) -> None:
    """按统一能力求值校验全局/项目文本任务档位的生效推理强度；已知不支持或端点不可表达时 422 拒收。"""
    from lib.db import async_session_factory
    from lib.video_runtime.text import inspect_text_model_capabilities

    resolver = ConfigResolver(async_session_factory, _bound_session=session)
    for tier in tiers:
        try:
            effort = resolve_text_reasoning_effort_value(project, settings, tier)
        except ValueError as exc:
            key = f"text_reasoning_effort_{tier}"
            value = (project or {}).get(key) or settings.get(key)
            raise UnprocessableError("reasoning_effort_invalid", value=value) from exc
        if effort is None:
            continue
        selected = _effective_text_pair(settings, project, tier)
        try:
            caps = await inspect_text_model_capabilities(resolver, selected, allow_default_fallback=True)
            validate_reasoning_effort(
                effort,
                endpoint=caps.endpoint,
                snapshot=caps.snapshot,
                provider=caps.provider_id,
                model=caps.model_id,
            )
        except UnsupportedReasoningEffortError as exc:
            raise UnprocessableError(exc.code, **exc.params) from exc
        except ModelNotInCatalogError:
            raise
        except ValueError:
            continue
