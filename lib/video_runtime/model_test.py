"""保存态单模型连接测试。

所有模态共用 ``lib.backends.connectivity.ConnectivityErrorCode`` 错误码体系与脱敏/摘要规则：
- 文本模型严格走正式的 ``resolve_text_spec_for_model`` + ``assemble_text`` + ``TextGenerator`` + ``Ledger`` 链路，
  按协议传递极小输出预算（16 token，兼容 OpenAI Chat / Responses / Anthropic / Gemini / Grok）；思考模型在
  最小输出预算内达到输出上限但 HTTP 成功正常返回时，判定连通成功并给出清晰说明；
- 音频模型走正式的 ``resolve_audio_spec_for_model`` + ``assemble_audio`` + ``Ledger`` 链路，以极短文本探测；
- 图片/视频模型的一键测试走 ``TrialRunManager`` 与 ``model_ref``（默认最小测试参数派生见
  ``lib.custom_provider.endpoint_test.default_inputs``）；
- 确无测试后端、已下线或版本不满足的模型返回结构化 ``unsupported`` 与清晰原因。
"""

import asyncio
import logging
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession

from arcreel_catalog_core import MEDIA_TYPES, MediaType
from lib.backends.audio_backends.base import (
    AudioBackend,
    AudioSynthesisRequest,
    DesignedVoice,
    PresetVoice,
    PromptDrivenAudio,
    VoiceSource,
    VoiceSourceKind,
)
from lib.backends.connectivity import (
    ConnectivityErrorCode,
    classify_probe_exception,
    safe_error_summary,
)
from lib.backends.decision_backends import BinaryQuestion, DecisionRequest
from lib.backends.gemini_shared import VertexCredentialsError
from lib.backends.providers import CALL_TYPE_AUDIO, CallPurpose
from lib.backends.text_backends.base import TextGenerationRequest
from lib.backends.text_generator import TextGenerator
from lib.billing.ledger import Ledger
from lib.catalog import query as catalog
from lib.catalog.errors import ModelDiscontinuedError, ModelNotInCatalogError
from lib.config.registry import PROVIDER_REGISTRY, ProviderMeta
from lib.config.resolver import ConfigResolver, ProviderModel
from lib.custom_provider import is_custom_provider, parse_provider_id
from lib.custom_provider.default_models import model_lifecycle
from lib.custom_provider.endpoint_resolution import resolve_endpoint_spec
from lib.db.repositories.builtin_provider_model_repo import BuiltinProviderModelRepository
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.infra.api_errors import ApiError, BadGatewayError, NotFoundError
from lib.infra.async_thread import run_noninterruptible_sync, run_sync_transaction
from lib.video_runtime.audio import BuiltinAudioSpec, assemble_audio, resolve_audio_spec_for_model
from lib.video_runtime.decision import decision_backends
from lib.video_runtime.text import BuiltinTextSpec, CustomTextSpec, assemble_text, resolve_text_spec_for_model

logger = logging.getLogger(__name__)

TEXT_MODEL_TEST_PROMPT = "Reply with OK."
TEXT_MODEL_TEST_MAX_OUTPUT_TOKENS = 16
AUDIO_MODEL_TEST_TEXT = "OK"
DEFAULT_MODEL_TEST_TIMEOUT_SECONDS = 30.0

_DEFAULT_PROBE_VOICE_BY_ENDPOINT: Mapping[str, str] = {
    "openai-tts": "alloy",
    "gemini-tts": "Zephyr",
    "dashscope-tts": "Cherry",
    "dashscope-speech-synthesizer": "longanhuan_v3.1",
    "minimax-tts": "male-qn-qingse",
    "grok-tts": "eve",
    "ark-agent-plan-tts": "zh_female_vv_uranus_bigtts",
}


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
    _t: Callable[..., str],
) -> tuple[ConnectivityErrorCode, str]:
    """把模型连接测试异常映射为与凭证连通性一致的 ``ConnectivityErrorCode`` 与脱敏本地化提示。"""
    if isinstance(exc, ModelDiscontinuedError):
        return "unsupported", _t("model_test_model_discontinued")
    if isinstance(exc, ModelNotInCatalogError):
        return "unsupported", _t("model_test_unsupported_no_backend")
    if isinstance(exc, VertexCredentialsError):
        return "invalid_config", _t(exc.code, **exc.params)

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
        shutil.rmtree(staging, ignore_errors=True)


async def _audio_probe_source(backend: AudioBackend, endpoint: str) -> VoiceSource | None:
    profile = backend.audio_capabilities()
    kinds = profile.supported_voice_sources
    if VoiceSourceKind.PROMPT_ONLY in kinds:
        return PromptDrivenAudio()
    if VoiceSourceKind.PRESET in kinds:
        voices = await backend.list_voices()
        voice = voices[0].id if voices else _DEFAULT_PROBE_VOICE_BY_ENDPOINT.get(endpoint)
        if voice and profile.accepts_voice(voice):
            return PresetVoice(voice)
    if VoiceSourceKind.DESIGN in kinds:
        return DesignedVoice("A calm, clear adult narrator.")
    return None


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
        spec = await resolve_text_spec_for_model(resolver, ProviderModel(provider_id, model_id))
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
        error_code, message = classify_model_test_exception(exc, _t=_t)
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
        source = await asyncio.wait_for(_audio_probe_source(backend, spec.endpoint), timeout=timeout_seconds)
        if source is None:
            return ModelTestResult(
                success=False,
                media_type="audio",
                latency_ms=None,
                error_code="unsupported",
                message=_t("model_test_audio_no_voice"),
            )
        output_path = await run_sync_transaction(_make_audio_staging, staged_dirs)
        async with ledger.record(
            project_name=None,
            scope_kind="endpoint_trial",
            call_type=CALL_TYPE_AUDIO,
            model=backend.model,
            provider=spec.provider_id,
            prompt=AUDIO_MODEL_TEST_TEXT,
            purpose=CallPurpose.ENDPOINT_TRIAL,
            inputs={"voice": source.voice_id} if isinstance(source, PresetVoice) else {"voice_source": source.kind},
        ) as call:
            request = AudioSynthesisRequest(
                text=AUDIO_MODEL_TEST_TEXT,
                output_path=output_path,
                voice_source=source,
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
        error_code, message = classify_model_test_exception(exc, _t=_t)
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
        if media_type == "decision":
            if model_lifecycle(row, media_type).discontinued:
                return ModelTestResult(False, media_type, None, "unsupported", _t("model_test_model_discontinued"))
            if not (provider.base_url or "").strip():
                return ModelTestResult(
                    False, media_type, None, "invalid_config", _t("endpoint_test_provider_base_url_required")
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

    if media_type == "decision":
        backends = await decision_backends(session)
        backend = next(
            (b for t, b in backends.items() if t.provider_id == provider_id and t.model_id == model_id), None
        )
        if backend is None:
            return ModelTestResult(False, media_type, None, "invalid_config", _t("missing_credentials"))
        if "binary" not in backend.facts.question_kinds:
            return ModelTestResult(False, media_type, None, "unsupported", _t("model_test_binary_required"))
        probe = DecisionRequest((), "2 + 2 = 4", {"ok": BinaryQuestion("Is this equation correct?")})
        started = time.perf_counter()
        try:
            response = await asyncio.wait_for(
                backend.decide(probe, ledger=effective_ledger, purpose=CallPurpose.ENDPOINT_TRIAL),
                timeout=timeout_seconds,
            )
        except Exception as exc:
            code, message = classify_model_test_exception(exc, _t=_t)
            return ModelTestResult(False, media_type, _elapsed_ms(started), code, message)
        if response.blocked_reason or "ok" not in response.answers:
            return ModelTestResult(
                False, media_type, _elapsed_ms(started), "invalid_endpoint", _t("connectivity_error_invalid_response")
            )
        return ModelTestResult(True, media_type, _elapsed_ms(started), None, _t("model_test_ok"))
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
