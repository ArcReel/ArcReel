"""保存态单模型连接测试（文本轻量探测、音频轻量探测、不支持兜底与媒体最小默认测试参数）。

所有模态共用 ``lib.backends.connectivity.ConnectivityErrorCode`` 错误码体系与脱敏/摘要规则：
- 文本模型严格走正式的 ``resolve_text_spec_for_model`` + ``assemble_text`` + ``TextGenerator`` + ``Ledger`` 链路，
  按协议传递极小输出预算（16 token，兼容 OpenAI Chat / Responses / Anthropic / Gemini / Grok）；思考模型在
  最小输出预算内达到输出上限但 HTTP 成功正常返回时，判定连通成功并给出清晰说明；
- 音频模型走正式的 ``resolve_audio_spec_for_model`` + ``assemble_audio`` + ``Ledger`` 链路，以极短文本探测；
- 图片/视频模型的一键测试复用 ``TrialRunManager`` 与 ``model_ref``，由 :func:`build_default_trial_inputs`
  从生效能力快照派生最小默认测试参数（不在快照之外硬编码能力档位）；
- 确无测试后端、已下线或版本不满足的模型返回结构化 ``unsupported`` 与清晰原因。
"""

from __future__ import annotations

import asyncio
import functools
import io
import logging
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import MEDIA_TYPES, DurationConstraints, MediaType
from arcreel_market_core.aspect_size import IMAGE_TIER_SHORT_EDGE, VIDEO_TIER_SHORT_EDGE, resolution_to_short_edge
from arcreel_market_core.endpoint_definition import AssetData
from arcreel_market_core.video_backend_contract import VideoAudioMode
from lib.backends.audio_backends.base import AudioSynthesisRequest
from lib.backends.audio_profiles import endpoint_profile
from lib.backends.connectivity import (
    ConnectivityErrorCode,
    classify_probe_exception,
    safe_error_summary,
)
from lib.backends.providers import CALL_TYPE_AUDIO, CallPurpose
from lib.backends.text_backends.base import TextGenerationRequest
from lib.backends.text_generator import TextGenerator
from lib.backends.video_frame_slots import (
    reference_image_limit,
    snapshot_request_capabilities,
    video_request_conditions,
)
from lib.billing.ledger import Ledger
from lib.catalog import query as catalog
from lib.catalog.errors import ModelDiscontinuedError, ModelNotInCatalogError
from lib.config.registry import PROVIDER_REGISTRY, ProviderMeta
from lib.config.resolver import ConfigResolver, ProviderModel, apply_duration_constraints
from lib.custom_provider import is_custom_provider, parse_provider_id
from lib.custom_provider.endpoint_resolution import resolve_endpoint_spec
from lib.custom_provider.endpoint_test.inputs import EndpointTestAssets, EndpointTestParameters
from lib.custom_provider.endpoint_test.trial_run import TrialRunTarget
from lib.db.repositories.builtin_provider_model_repo import BuiltinProviderModelRepository
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.infra.api_errors import ApiError, BadGatewayError, BadRequestError, NotFoundError
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.video_runtime.audio import BuiltinAudioSpec, CustomAudioSpec, assemble_audio, resolve_audio_spec_for_model
from lib.video_runtime.text import BuiltinTextSpec, CustomTextSpec, assemble_text, resolve_text_spec_for_model

logger = logging.getLogger(__name__)

TEXT_MODEL_TEST_PROMPT = "Reply with OK."
TEXT_MODEL_TEST_MAX_OUTPUT_TOKENS = 16
AUDIO_MODEL_TEST_TEXT = "OK"
DEFAULT_MODEL_TEST_TIMEOUT_SECONDS = 30.0

DEFAULT_IMAGE_TEST_PROMPT = "A simple red circle on a white background"
DEFAULT_VIDEO_TEST_PROMPT = "A calm blue sky with drifting clouds"

_DEFAULT_PROBE_VOICE_BY_ENDPOINT: Mapping[str, str] = {
    "openai-tts": "alloy",
    "gemini-tts": "Zephyr",
    "dashscope-tts": "Cherry",
    "dashscope-speech-synthesizer": "longanhuan_v3.1",
    "minimax-tts": "male-qn-qingse",
    "grok-tts": "eve",
    "ark-agent-plan-tts": "zh_female_vv_uranus_bigtts",
}

_TEST_PNG_SIZE = (512, 512)
_TEST_PNG_COLOR = (235, 240, 248)


@dataclass(frozen=True)
class ModelTestResult:
    """保存态单模型连接测试的结构化诊断结果。"""

    success: bool
    media_type: MediaType | None
    latency_ms: int | None
    error_code: ConnectivityErrorCode | None
    message: str
    truncated: bool = False
    response_preview: str | None = None
    api_call_id: int | None = None


def has_usable_builtin_credentials(meta: ProviderMeta, config: Mapping[str, str | None]) -> bool:
    """预置供应商凭证是否够装配用（与端点试跑保持同一口径）。"""
    groups = [
        group
        for group in (meta.credential_groups or [[key for key in meta.required_keys if key in meta.secret_keys]])
        if group
    ]
    return not groups or any(all(config.get(key) for key in group) for group in groups)


def _elapsed_ms(started: float) -> int:
    return max(1, int((time.perf_counter() - started) * 1000))


def classify_model_test_exception(
    exc: BaseException,
    *,
    media_type: Literal["text", "audio", "image", "video"] | None,
    _t: Callable[..., str],
) -> tuple[ConnectivityErrorCode, str]:
    """把模型连接测试异常映射为与凭证连通性一致的 ``ConnectivityErrorCode`` 与脱敏本地化提示。"""
    if isinstance(exc, ModelDiscontinuedError):
        return "unsupported", _t("model_test_model_discontinued")
    if isinstance(exc, ModelNotInCatalogError):
        return "unsupported", _t("model_test_unsupported_no_backend")

    if isinstance(exc, BadGatewayError):
        if exc.key == "ark_agent_plan_tts_access_denied":
            code = exc.params.get("code")
            if code == 401:
                return "auth_failed", _t("connectivity_error_auth_failed")
            return "permission_denied", _t("model_test_error_permission_denied")
        if exc.key == "ark_agent_plan_tts_unreachable":
            cause = exc.__cause__
            if cause is not None:
                err_code, msg = classify_probe_exception(cause, operation=None, _t=_t)
                if err_code in ("timeout", "network_error"):
                    return err_code, msg
            return "network_error", _t("connectivity_error_network")

    if isinstance(exc, ApiError):
        return "unknown", _t(exc.key, **exc.params)

    error_code, message = classify_probe_exception(exc, operation=None, _t=_t)
    if error_code == "permission_denied":
        return "permission_denied", _t("model_test_error_permission_denied")
    if error_code == "invalid_endpoint":
        return "invalid_endpoint", _t("model_test_error_invalid_endpoint")
    if error_code == "unknown":
        return "unknown", _t("model_test_failed", err_msg=safe_error_summary(exc))
    return error_code, message


def _make_audio_staging(staged_dirs: list[Path]) -> Path:
    staging = Path(tempfile.mkdtemp(prefix="arcreel-audio-test-"))
    staged_dirs.append(staging)
    return staging / "probe.wav"


def _cleanup_staging(staged_dirs: list[Path]) -> None:
    for staging in staged_dirs:
        shutil.rmtree(staging, ignore_errors=True)  # hard-delete: temp -- 音频连接测试的 mkdtemp 暂存


def _select_audio_probe_voice(
    endpoint: str,
    model_id: str,
    voices: list[object],
    *,
    custom_provider: bool,
) -> str | None:
    if voices:
        first_id = getattr(voices[0], "id", None)
        if isinstance(first_id, str) and first_id.strip():
            return first_id.strip()
    fallback = _DEFAULT_PROBE_VOICE_BY_ENDPOINT.get(endpoint)
    if not fallback:
        return None
    profile = endpoint_profile(endpoint, model_id, custom_provider=custom_provider)
    return fallback if profile.accepts_voice(fallback) else None


async def _probe_text_model(
    provider_id: str,
    model_id: str,
    resolver: ConfigResolver,
    ledger: Ledger,
    _t: Callable[..., str],
    *,
    timeout_seconds: float,
) -> ModelTestResult:
    try:
        spec = await resolve_text_spec_for_model(
            resolver, ProviderModel(provider_id, model_id), allow_default_fallback=False
        )
    except ModelDiscontinuedError:
        return ModelTestResult(
            success=False,
            media_type="text",
            latency_ms=None,
            error_code="unsupported",
            message=_t("model_test_model_discontinued"),
        )
    except ModelNotInCatalogError:
        return ModelTestResult(
            success=False,
            media_type="text",
            latency_ms=None,
            error_code="unsupported",
            message=_t("model_test_unsupported_no_backend"),
        )
    except ValueError as exc:
        if "disabled" in str(exc).lower():
            return ModelTestResult(
                success=False,
                media_type="text",
                latency_ms=None,
                error_code="invalid_config",
                message=_t("model_test_model_disabled"),
            )
        return ModelTestResult(
            success=False,
            media_type="text",
            latency_ms=None,
            error_code="invalid_config",
            message=_t("connectivity_error_invalid_config"),
        )

    if isinstance(spec, BuiltinTextSpec):
        meta = PROVIDER_REGISTRY.get(provider_id)
        if meta is not None and not has_usable_builtin_credentials(meta, spec.config.credentials):
            return ModelTestResult(
                success=False,
                media_type="text",
                latency_ms=None,
                error_code="invalid_config",
                message=_t("missing_credentials"),
            )
    else:
        if not (spec.connection.base_url or "").strip():
            return ModelTestResult(
                success=False,
                media_type="text",
                latency_ms=None,
                error_code="invalid_config",
                message=_t("endpoint_test_provider_base_url_required"),
            )

    started = time.perf_counter()
    try:
        backend = await assemble_text(spec)
        max_output = spec.snapshot.effective.get("max_output_tokens")
        registered_max = max_output if isinstance(max_output, int) else None
        generator = TextGenerator(
            backend,
            ledger,
            spec.snapshot.provider_id,
            purpose=CallPurpose.ENDPOINT_TRIAL,
            registered_max_output_tokens=registered_max,
            custom_model=isinstance(spec, CustomTextSpec),
        )
        result = await asyncio.wait_for(
            generator.generate(
                TextGenerationRequest(
                    prompt=TEXT_MODEL_TEST_PROMPT,
                    max_output_tokens=TEXT_MODEL_TEST_MAX_OUTPUT_TOKENS,
                    task_type="model_connection_test",
                ),
                require_complete=False,
            ),
            timeout=timeout_seconds,
        )
    except Exception as exc:
        elapsed = _elapsed_ms(started)
        error_code, message = classify_model_test_exception(exc, media_type="text", _t=_t)
        logger.warning(
            "文本模型连接测试失败 [%s/%s] code=%s elapsed_ms=%d: %s",
            provider_id,
            model_id,
            error_code,
            elapsed,
            safe_error_summary(exc),
        )
        return ModelTestResult(
            success=False,
            media_type="text",
            latency_ms=None if error_code == "invalid_config" else elapsed,
            error_code=error_code,
            message=message,
        )

    elapsed = _elapsed_ms(started)
    raw_preview = (result.text or "").strip()
    thinking_only_truncated = result.truncated and (not raw_preview or raw_preview.startswith("<think>"))
    if thinking_only_truncated:
        return ModelTestResult(
            success=True,
            media_type="text",
            latency_ms=elapsed,
            error_code=None,
            message=_t("model_test_text_ok_truncated"),
            truncated=True,
            response_preview=None,
        )
    preview = raw_preview[:120] or None
    return ModelTestResult(
        success=True,
        media_type="text",
        latency_ms=elapsed,
        error_code=None,
        message=_t("model_test_ok"),
        truncated=result.truncated,
        response_preview=preview,
    )


async def _probe_audio_model(
    provider_id: str,
    model_id: str,
    resolver: ConfigResolver,
    ledger: Ledger,
    _t: Callable[..., str],
    *,
    timeout_seconds: float,
) -> ModelTestResult:
    try:
        spec = await resolve_audio_spec_for_model(
            resolver, ProviderModel(provider_id, model_id), allow_default_fallback=False
        )
    except ModelDiscontinuedError:
        return ModelTestResult(
            success=False,
            media_type="audio",
            latency_ms=None,
            error_code="unsupported",
            message=_t("model_test_model_discontinued"),
        )
    except ModelNotInCatalogError:
        return ModelTestResult(
            success=False,
            media_type="audio",
            latency_ms=None,
            error_code="unsupported",
            message=_t("model_test_unsupported_no_backend"),
        )
    except ValueError as exc:
        if "disabled" in str(exc).lower():
            return ModelTestResult(
                success=False,
                media_type="audio",
                latency_ms=None,
                error_code="invalid_config",
                message=_t("model_test_model_disabled"),
            )
        return ModelTestResult(
            success=False,
            media_type="audio",
            latency_ms=None,
            error_code="unsupported",
            message=_t("model_test_unsupported_no_backend"),
        )

    if isinstance(spec, BuiltinAudioSpec):
        meta = PROVIDER_REGISTRY.get(provider_id)
        if meta is not None and not has_usable_builtin_credentials(meta, spec.config.credentials):
            return ModelTestResult(
                success=False,
                media_type="audio",
                latency_ms=None,
                error_code="invalid_config",
                message=_t("missing_credentials"),
            )
    else:
        if not (spec.connection.base_url or "").strip():
            return ModelTestResult(
                success=False,
                media_type="audio",
                latency_ms=None,
                error_code="invalid_config",
                message=_t("endpoint_test_provider_base_url_required"),
            )

    started = time.perf_counter()
    staged_dirs: list[Path] = []
    try:
        backend = await assemble_audio(spec)
        voice = _select_audio_probe_voice(
            spec.endpoint,
            model_id,
            list(backend.list_voices()),
            custom_provider=isinstance(spec, CustomAudioSpec),
        )
        if not voice:
            return ModelTestResult(
                success=False,
                media_type="audio",
                latency_ms=None,
                error_code="unsupported",
                message=_t("model_test_audio_no_voice"),
            )
        output_path = await run_sync_transaction(_make_audio_staging, staged_dirs)
        async with ledger.record(
            project_name="",
            call_type=CALL_TYPE_AUDIO,
            model=backend.model,
            provider=spec.provider_id,
            prompt=AUDIO_MODEL_TEST_TEXT,
            purpose=CallPurpose.ENDPOINT_TRIAL,
            inputs={"voice": voice},
        ) as call:
            request = AudioSynthesisRequest(
                text=AUDIO_MODEL_TEST_TEXT,
                output_path=output_path,
                voice=voice,
            )
            result = await asyncio.wait_for(backend.synthesize(request), timeout=timeout_seconds)
            file_ready = await run_noninterruptible_sync(
                lambda: output_path.is_file() and output_path.stat().st_size > 0
            )
            if not file_ready:
                raise RuntimeError("audio backend completed without a non-empty output file")
            call.success(result)
            api_call_id = call.call_id
    except Exception as exc:
        elapsed = _elapsed_ms(started)
        error_code, message = classify_model_test_exception(exc, media_type="audio", _t=_t)
        logger.warning(
            "音频模型连接测试失败 [%s/%s] code=%s elapsed_ms=%d: %s",
            provider_id,
            model_id,
            error_code,
            elapsed,
            safe_error_summary(exc),
        )
        return ModelTestResult(
            success=False,
            media_type="audio",
            latency_ms=None if error_code == "invalid_config" else elapsed,
            error_code=error_code,
            message=message,
        )
    finally:
        if staged_dirs:
            await run_noninterruptible_sync(_cleanup_staging, staged_dirs)

    return ModelTestResult(
        success=True,
        media_type="audio",
        latency_ms=_elapsed_ms(started),
        error_code=None,
        message=_t("model_test_ok"),
        api_call_id=api_call_id,
    )


async def run_saved_model_test(
    provider_id: str,
    model_id: str,
    session: AsyncSession,
    resolver: ConfigResolver,
    _t: Callable[..., str],
    *,
    ledger: Ledger | None = None,
    timeout_seconds: float = DEFAULT_MODEL_TEST_TIMEOUT_SECONDS,
) -> ModelTestResult:
    """对已保存的单个供应商模型执行连接测试。

    供应商或模型不存在时抛 :class:`NotFoundError`（404）；模型已下线、版本不满足、无可用测试后端或
    不支持此测试入口时返回 ``success=False`` + ``error_code="unsupported"``。
    """
    effective_ledger = ledger or Ledger(session_factory=getattr(resolver, "_session_factory", None))

    if is_custom_provider(provider_id):
        try:
            db_id = parse_provider_id(provider_id)
        except ValueError as exc:
            raise NotFoundError("provider_not_found") from exc
        repo = CustomProviderRepository(session)
        provider = await repo.get_provider(db_id)
        if provider is None:
            raise NotFoundError("provider_not_found")
        row = await repo.get_model_by_ids(db_id, model_id)
        if row is None:
            raise NotFoundError("provider_model_not_found", model=model_id)
        try:
            endpoint_spec = await resolve_endpoint_spec(row.endpoint, CustomEndpointRepository(session).get)
        except ValueError:
            return ModelTestResult(
                success=False,
                media_type=None,
                latency_ms=None,
                error_code="unsupported",
                message=_t("model_test_unsupported_endpoint", endpoint=row.endpoint),
            )
        if endpoint_spec.media_type not in MEDIA_TYPES:
            return ModelTestResult(
                success=False,
                media_type=None,
                latency_ms=None,
                error_code="unsupported",
                message=_t("model_test_unsupported_no_backend"),
            )
        media_type = cast("MediaType", endpoint_spec.media_type)
        if not row.is_enabled:
            return ModelTestResult(
                success=False,
                media_type=media_type,
                latency_ms=None,
                error_code="invalid_config",
                message=_t("model_test_model_disabled"),
            )
    else:
        if provider_id not in PROVIDER_REGISTRY:
            raise NotFoundError("provider_not_found")
        view = catalog.provider_model_view(provider_id, model_id)
        if view is None:
            gated = next((v for v in catalog.version_gated_models(provider_id) if v.model_id == model_id), None)
            if gated is not None:
                return ModelTestResult(
                    success=False,
                    media_type=cast("MediaType", gated.model.media_type),
                    latency_ms=None,
                    error_code="unsupported",
                    message=_t("model_test_version_gated", version=gated.min_app_version or ""),
                )
            raise NotFoundError("provider_model_not_found", model=model_id)
        media_type = cast("MediaType", view.model.media_type)
        if view.lifecycle.discontinued:
            return ModelTestResult(
                success=False,
                media_type=media_type,
                latency_ms=None,
                error_code="unsupported",
                message=_t("model_test_model_discontinued"),
            )
        state_row = await BuiltinProviderModelRepository(session).get(provider_id, model_id)
        if state_row is not None and not state_row.enabled:
            return ModelTestResult(
                success=False,
                media_type=media_type,
                latency_ms=None,
                error_code="invalid_config",
                message=_t("model_test_model_disabled"),
            )

    if media_type == "text":
        return await _probe_text_model(
            provider_id,
            model_id,
            resolver,
            effective_ledger,
            _t,
            timeout_seconds=timeout_seconds,
        )
    if media_type == "audio":
        return await _probe_audio_model(
            provider_id,
            model_id,
            resolver,
            effective_ledger,
            _t,
            timeout_seconds=timeout_seconds,
        )
    return ModelTestResult(
        success=False,
        media_type=media_type,
        latency_ms=None,
        error_code="unsupported",
        message=_t("model_test_use_trial_run"),
    )


@functools.lru_cache(maxsize=1)
def _minimal_test_png_bytes() -> bytes:
    """生成用于仅支持图生图/图生视频模型一键连通测试的极小有效 PNG 图片字节。"""
    buf = io.BytesIO()
    Image.new("RGB", _TEST_PNG_SIZE, _TEST_PNG_COLOR).save(buf, format="PNG")
    return buf.getvalue()


def _sorted_resolutions(resolutions: object) -> list[str]:
    if not isinstance(resolutions, (list, tuple)) or not resolutions:
        return []

    tiers = IMAGE_TIER_SHORT_EDGE | VIDEO_TIER_SHORT_EDGE

    def short_edge(value: str) -> float:
        label = value.strip().lower().removesuffix("p")
        return resolution_to_short_edge(label, tier_map=tiers, default_short=0) or float("inf")

    seen: set[str] = set()
    candidates: list[str] = []
    for r in resolutions:
        if isinstance(r, str) and r.strip() and r not in seen:
            seen.add(r)
            candidates.append(r)
    return sorted(candidates, key=short_edge)


def _default_aspect_ratio(target: TrialRunTarget, fallback: str) -> str:
    """派生一键测试默认比例：若 ComfyUI 端点绑定了 ``aspect_ratio`` 映射表，优先取所有目标共同支持的比例。"""
    definition = target.definition
    if not isinstance(definition, Mapping):
        return fallback
    bindings = definition.get("bindings")
    if not isinstance(bindings, Mapping):
        return fallback
    raw_targets = bindings.get("aspect_ratio")
    if not isinstance(raw_targets, list):
        return fallback

    common_order: list[str] | None = None
    for entry in raw_targets:
        if not isinstance(entry, Mapping):
            continue
        values = entry.get("values")
        if not isinstance(values, Mapping):
            continue
        mapped = [k for k, v in values.items() if isinstance(k, str) and k.strip() and v is not None]
        if common_order is None:
            common_order = mapped
        else:
            allowed = set(mapped)
            common_order = [k for k in common_order if k in allowed]
    if not common_order:
        return fallback
    if fallback in common_order:
        return fallback
    return common_order[0]


def build_default_trial_inputs(
    target: TrialRunTarget,
    assets: EndpointTestAssets,
) -> tuple[EndpointTestParameters, EndpointTestAssets]:
    """按保存态模型的生效能力快照派生最小默认测试参数（与必要时的最小测试参考图）。

    仅在调用方以 ``model_ref`` 发起一键连接测试且省略 ``parameters`` 时使用；
    所有能力档位均取自 ``target.snapshot``，不另起能力常量。
    """
    snapshot = target.snapshot
    effective = snapshot.effective if snapshot is not None else {}
    sorted_resolutions = _sorted_resolutions(effective.get("resolutions"))
    resolution = sorted_resolutions[0] if sorted_resolutions else (snapshot.default_resolution if snapshot else None)

    if target.media_type == "image":
        next_assets = assets
        has_refs = bool(assets.items("reference_images"))
        if effective.get("text_to_image") is False and effective.get("image_to_image") is True and not has_refs:
            png = AssetData("image/png", _minimal_test_png_bytes())
            by_source = dict(assets.by_source)
            filenames = dict(assets.filenames)
            by_source["reference_images"] = [png]
            filenames["reference_images"] = ["probe.png"]
            next_assets = EndpointTestAssets(by_source=by_source, filenames=filenames)
        params = EndpointTestParameters(
            model=target.model,
            prompt=DEFAULT_IMAGE_TEST_PROMPT,
            aspect_ratio=_default_aspect_ratio(target, "1:1"),
            resolution=resolution,
        )
        return params, next_assets

    has_start = assets.single("start_image") is not None
    has_end = assets.single("end_image") is not None
    has_refs = bool(assets.items("reference_images"))
    has_audio = bool(assets.items("reference_audio_files"))
    next_assets = assets

    if snapshot is not None:
        base_conditions = video_request_conditions(
            resolution=resolution,
            has_first_frame=has_start,
            has_last_frame=has_end,
            has_reference_images=has_refs,
            has_reference_audio=has_audio,
        )
        base_caps = snapshot_request_capabilities(snapshot, base_conditions, model=target.model)
        if not has_start and not has_refs and not base_caps.text_to_video:
            if base_caps.first_frame:
                png = AssetData("image/png", _minimal_test_png_bytes())
                by_source = dict(assets.by_source)
                filenames = dict(assets.filenames)
                by_source["start_image"] = png
                filenames["start_image"] = ["probe.png"]
                next_assets = EndpointTestAssets(by_source=by_source, filenames=filenames)
                has_start = True
            elif reference_image_limit(base_caps).accepts_input:
                png = AssetData("image/png", _minimal_test_png_bytes())
                by_source = dict(assets.by_source)
                filenames = dict(assets.filenames)
                by_source["reference_images"] = [png]
                filenames["reference_images"] = ["probe.png"]
                next_assets = EndpointTestAssets(by_source=by_source, filenames=filenames)
                has_refs = True

        candidate_resolutions: list[str | None] = list(sorted_resolutions) if sorted_resolutions else [resolution]
        chosen_resolution: str | None = resolution
        chosen_duration: int | None = None
        chosen_video_caps = None
        saw_supported_durations = False
        for candidate_res in candidate_resolutions:
            final_conditions = video_request_conditions(
                resolution=candidate_res,
                has_first_frame=has_start,
                has_last_frame=has_end,
                has_reference_images=has_refs,
                has_reference_audio=has_audio,
            )
            request_snapshot = snapshot.for_request(final_conditions)
            video_caps = snapshot_request_capabilities(snapshot, final_conditions, model=target.model)
            raw_durations = request_snapshot.effective.get("durations")
            supported_durations = (
                [d for d in raw_durations if isinstance(d, int) and d > 0]
                if isinstance(raw_durations, (list, tuple))
                else []
            )
            if not supported_durations:
                chosen_resolution = candidate_res
                chosen_duration = 5
                chosen_video_caps = video_caps
                break
            saw_supported_durations = True
            allowed = apply_duration_constraints(
                supported_durations,
                DurationConstraints(**request_snapshot.effective.get("duration_constraints", {})),
                resolution=candidate_res,
                uses_reference_images=has_refs,
                uses_end_frame=has_end,
            )
            if allowed:
                chosen_resolution = candidate_res
                chosen_duration = min(allowed)
                chosen_video_caps = video_caps
                break

        if chosen_duration is None or chosen_video_caps is None:
            if saw_supported_durations:
                raise BadRequestError("model_test_unsupported_no_backend").with_diagnostic(
                    {"error_code": "unsupported"}
                )
            chosen_duration = 5
            chosen_video_caps = base_caps

        resolution = chosen_resolution
        duration = chosen_duration
        audio_track = (
            chosen_video_caps.reference_route_audio_track
            if has_refs and chosen_video_caps.reference_route_audio_track is not None
            else chosen_video_caps.audio_track
        )
        generate_audio = audio_track == VideoAudioMode.ALWAYS_ON
    else:
        duration = 5
        generate_audio = False

    params = EndpointTestParameters(
        model=target.model,
        prompt=DEFAULT_VIDEO_TEST_PROMPT,
        duration_seconds=duration,
        aspect_ratio=_default_aspect_ratio(target, "16:9"),
        resolution=resolution,
        generate_audio=generate_audio,
    )
    return params, next_assets
