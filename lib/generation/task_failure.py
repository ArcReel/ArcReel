"""Structured task-failure encoding for the generation worker.

The worker (lib layer) stores a machine-stable reason in ``Task.error_message``
instead of locale-locked text: a ``[code]`` token optionally followed by a JSON
object of parameters. The tasks API serialization path renders that reason via
the request Translator on read, so the same failed task shows zh/en/vi text per
``Accept-Language``.

Anything that is not a recognised ``[code]`` form — raw provider exception text
(``str(exc)``), or legacy rows written before this format — passes through
verbatim, so no stored reason is ever lost or mis-parsed.
"""

import json
import re
from collections.abc import Callable, Mapping
from typing import Any

from lib.backends.provider_assets import InputImageRejectionCode
from lib.custom_provider.comfyui.artifacts import expected_suffixes_text
from lib.i18n import render_generation_input_error, render_message
from lib.i18n.display_names import DisplayNames
from lib.infra.error_params import (
    is_validation_message,
    nested_detail_slots,
    params_budget,
    shrink_json_strings,
    shrinkable_copy,
)
from lib.infra.logging_utils import redact_provider_text, sanitize_diagnostic_payload

CAPABILITY_FAILURE_CODES: frozenset[str] = frozenset(
    {
        "audio_duration_out_of_range",
        "image_aspect_ratio_not_supported",
        "image_prompt_too_long",
        "image_seed_out_of_range",
        "image_capability_missing_i2i",
        "image_capability_missing_t2i",
        "image_dashscope_4k_t2i_only",
        "image_endpoint_mismatch_no_i2i",
        "image_endpoint_mismatch_no_t2i",
        "image_kling_api_key_required",
        "image_reference_image_aspect_ratio_out_of_range",
        "image_reference_image_format_unsupported",
        "image_reference_images_exceeded",
        "image_reference_images_total_size_exceeded",
        "image_reference_image_size_exceeded",
        "image_reference_image_too_small",
        "image_reference_images_unreadable",
        "image_resolution_not_supported",
        "image_seedream_edits_unavailable",
        "ref_payload_floor_exceeded",
        "upload_too_large",
        "video_capability_missing_t2v",
        "video_draft_resolution_unsupported",
        "video_draft_unsupported",
        "video_duration_invalid",
        "video_duration_not_supported",
        "video_end_image_requires_start_image",
        "video_end_image_unreadable",
        "video_first_frame_unsupported",
        "video_image_constraints_invalid",
        "video_kling_api_key_required",
        "video_last_frame_requires_pro",
        "video_last_frame_unsupported",
        "prompt_text_empty",
        "video_prompt_too_long",
        "video_weighted_prompt_too_long",
        "video_reference_image_dimensions_exceeded",
        "video_reference_images_exceeded",
        "video_reference_images_required",
        "video_reference_images_unreadable",
        "video_reference_images_unsupported",
        "video_reference_images_with_frames_unsupported",
        "video_reference_resolution_unsupported",
        "video_reference_audio_duration_exceeded",
        "video_reference_audio_exceeded",
        "video_reference_audio_format_unsupported",
        "video_reference_audio_slots_insufficient",
        "video_reference_audio_unreadable",
        "video_reference_audio_unsupported",
        "video_reference_route_audio_unsupported",
        "video_aspect_ratio_not_supported",
        "video_audio_switch_not_supported",
        "video_resolution_not_supported",
        "video_start_image_dimensions_exceeded",
        "video_start_image_format_unsupported",
        "video_start_image_too_large",
        "video_start_image_unreadable",
    }
)

REFERENCE_PROJECTION_FAILURE_CODES: frozenset[str] = frozenset(
    {
        "reference_asset_missing",
        "reference_asset_unregistered",
        "reference_capability_changed",
        "reference_capability_unavailable",
        "needs_replan",
        "reference_duration_confirmation_required",
        "reference_supported_durations_incompatible",
        "reference_supported_durations_invalid",
        "reference_supported_durations_missing",
        "video_audio_switch_not_supported",
        "video_capability_missing_i2v",
        "video_capability_missing_r2v",
        "video_capability_reference_unavailable",
    }
)

GENERATION_INPUT_FAILURE_CODES: frozenset[str] = frozenset(
    {
        "asset_description_required",
        "asset_original_missing",
        "derivative_description_required",
        "derivative_owner_sheet_missing",
        "reference_asset_missing",
        "reference_asset_unregistered",
        "script_prompt_pending",
    }
)

VIDEO_REQUEST_FACTS_FAILURE_CODES: frozenset[str] = frozenset(
    {
        "video_duration_end_frame_not_supported",
        "video_end_frame_durations_incompatible",
        "video_audio_switch_not_supported",
        "video_capability_unavailable",
        "video_supported_durations_incompatible",
        "video_supported_durations_invalid",
        "video_supported_durations_missing",
    }
)

PROVIDER_ASSET_FAILURE_CODES: frozenset[str] = frozenset(
    {
        "provider_asset_link_failed",
        "provider_asset_link_processing",
        *InputImageRejectionCode,
    }
)

FAILURE_CODE_KEYS: dict[str, str] = {
    "submit_ambiguous": "submit_ambiguous",
    "submit_gateway_ambiguous": "submit_gateway_ambiguous",
    "reasoning_effort_unsupported_with_allowed": "reasoning_effort_unsupported_with_allowed",
    "reasoning_effort_unsupported_none": "reasoning_effort_unsupported_none",
    "text_wait_timeout": "text_wait_timeout",
    "text_default_model_not_set": "text_default_model_not_set",
    "audio_default_model_not_set": "audio_default_model_not_set",
    "image_default_model_not_set": "image_default_model_not_set",
    "video_default_model_not_set": "video_default_model_not_set",
    "internal_server_error": "internal_server_error",
    **{code: code for code in CAPABILITY_FAILURE_CODES},
    **{code: code for code in REFERENCE_PROJECTION_FAILURE_CODES},
    **{code: code for code in GENERATION_INPUT_FAILURE_CODES},
    **{code: code for code in VIDEO_REQUEST_FACTS_FAILURE_CODES},
    **{code: code for code in PROVIDER_ASSET_FAILURE_CODES},
    "provider_unsupported_media": "task_fail_provider_unsupported_media",
    "narration_tts_direction_unsupported": "narration_tts_direction_unsupported",
    "narration_tts_voice_invalid": "narration_tts_voice_invalid",
    "narration_tts_voice_required": "narration_tts_voice_required",
    "narration_tts_speed_invalid": "narration_tts_speed_invalid",
    "narration_tts_speed_out_of_range": "narration_tts_speed_out_of_range",
    "ark_agent_plan_tts_access_denied": "ark_agent_plan_tts_access_denied",
    "ark_agent_plan_tts_failed": "ark_agent_plan_tts_failed",
    "ark_agent_plan_tts_incomplete": "ark_agent_plan_tts_incomplete",
    "ark_agent_plan_tts_unreachable": "ark_agent_plan_tts_unreachable",
    "model_not_in_provider_catalog": "model_not_in_provider_catalog",
    "external_image_supply_unavailable": "external_image_supply_unavailable",
    "object_storage_relocating": "object_storage_relocating",
    "model_not_selected": "model_not_selected",
    "model_discontinued": "model_discontinued",
    "file_not_found": "file_not_found",
    "vertex_json_invalid": "vertex_json_invalid",
    "vertex_json_missing_project_id": "vertex_json_missing_project_id",
    "provider_rejected": "task_fail_provider_rejected",
    "dispatch_provider_requeue_failed": "task_fail_dispatch_provider_requeue_failed",
    "project_deleted_during_task": "task_fail_project_deleted_during_task",
    "restart_lost_image": "task_fail_restart_lost_image",
    "restart_lost_audio": "task_fail_restart_lost_audio",
    "legacy_text_task_retired": "task_fail_legacy_text_task_retired",
    "restart_lost_text": "task_fail_restart_lost_text",
    "restart_lost_render": "task_fail_restart_lost_render",
    "restart_lost_no_job_id": "task_fail_restart_lost_no_job_id",
    "restart_lost_resume_no_job_id": "task_fail_restart_lost_resume_no_job_id",
    "resume_unsupported_provider": "task_fail_resume_unsupported_provider",
    "resume_unsupported_capacity_zero": "task_fail_resume_unsupported_capacity_zero",
    "resume_unsupported_detail": "task_fail_resume_unsupported_detail",
    "resume_expired_detail": "task_fail_resume_expired_detail",
    "resume_endpoint_changed_detail": "task_fail_resume_endpoint_changed_detail",
    "declarative_template_render_failed": "task_fail_declarative_template_render_failed",
    "declarative_response_extract_failed": "task_fail_declarative_response_extract_failed",
    "declarative_image_save_failed": "task_fail_declarative_image_save_failed",
    "comfyui_reference_audio_invalid": "task_fail_comfyui_reference_audio_invalid",
    "comfyui_aspect_ratio_unmapped": "task_fail_comfyui_aspect_ratio_unmapped",
    "comfyui_image_drop_unsupported": "task_fail_comfyui_image_drop_unsupported",
    "comfyui_upload_failed": "task_fail_comfyui_upload_failed",
    "comfyui_node_errors": "task_fail_comfyui_node_errors",
    "comfyui_job_lost": "task_fail_comfyui_job_lost",
    "comfyui_execution_error": "task_fail_comfyui_execution_error",
    "comfyui_interrupted": "task_fail_comfyui_interrupted",
    "comfyui_output_missing": "task_fail_comfyui_output_missing",
    "image_output_missing": "task_fail_image_output_missing",
    "image_output_format_unsupported": "task_fail_image_output_format_unsupported",
    "image_task_expired": "task_fail_image_task_expired",
    "comfyui_output_type_mismatch": "task_fail_comfyui_output_type_mismatch",
    "comfyui_output_container_mismatch": "task_fail_comfyui_output_container_mismatch",
    "artifact_download_failed": "task_fail_artifact_download_failed",
    "restart_lost_checkpoint_no_job_id": "task_fail_restart_lost_checkpoint_no_job_id",
    "execution_identity_unrecoverable": "task_fail_execution_identity_unrecoverable",
    "script_edit_error": "script_edit_error",
    "script_edit_items_not_list": "script_edit_items_not_list",
    "script_edit_unit_lists_invalid": "script_edit_unit_lists_invalid",
    "script_edit_generated_assets_invalid": "script_edit_generated_assets_invalid",
    "cascade_blocked_dependency": "task_fail_cascade_blocked_dependency",
}

_STRUCTURED_RE = re.compile(r"^\[(\w+)\](?:[ ](\{.*\}))?$", re.DOTALL)

CASCADE_FAILURE_CODE = "cascade_blocked_dependency"

_MAX_CASCADE_UNWRAP = 100


def encode_failure(code: str, /, **params: Any) -> str:
    """Encode a known failure code (+ params) into the stored machine string.

    ``[code]`` when there are no params, otherwise ``[code] {sorted-json}``.
    Raises ``KeyError`` for codes not declared in :data:`FAILURE_CODE_KEYS`, so a
    typo fails fast at the call site instead of silently storing an unrenderable
    reason.

    Param values are stringified when not JSON-native (``default=str``): capability
    codes carry whatever the caller rejected — e.g. ``video_duration_invalid`` echoes
    the raw payload value — and a failed task must still record a reason rather than
    have encoding raise inside the failure path.
    """
    if code not in FAILURE_CODE_KEYS:
        raise KeyError(f"unknown failure code: {code!r}")
    if params:
        # 级联原因已经是编码过的失败信封，按普通文本清洗可能破坏其中的 JSON。
        if code != CASCADE_FAILURE_CODE:
            params = sanitize_diagnostic_payload(params, redact_text=redact_provider_text)
        return f"[{code}] {json.dumps(params, ensure_ascii=False, sort_keys=True, default=str)}"
    return f"[{code}]"


def collapse_cascade_reason(reason: str) -> str:
    """把嵌套的级联原因折叠成最内层的根本原因，供级联编码前调用。

    逐层包裹会让串近指数增长：每一层都把上一层的整个信封重新编码进 JSON，转义使长度翻倍，
    七层左右就会撑破落库预算，裁剪只能从尾部切字符，把内层信封切在 JSON 中途——外层仍可解析，
    读侧却把残缺的内层当普通文本原样嵌进本地化文案里。

    中间层携带的只是「另一个同样被阻塞的任务 id」，用户能据以行动的是直接依赖与根本原因两项，
    前者由外层自己的 ``dependency_task_id`` 保留。折叠后串长与依赖链深度无关。
    """
    seen = 0
    while True:
        parsed = parse_failure(reason)
        if parsed is None or parsed[0] != CASCADE_FAILURE_CODE:
            return reason
        nested = parsed[1].get("reason")
        if not isinstance(nested, str):
            return reason
        reason = nested
        seen += 1
        if seen > _MAX_CASCADE_UNWRAP:
            return reason


def bound_reason(reason: str, limit: int) -> str:
    """把 ``reason`` 裁剪到 ``limit`` 字符内，供级联失败编码前调用。

    直接按字符截断合法的 ``[code] {params}`` 结构化串会切断 JSON 尾部，使
    :func:`render_failure` 无法解析、原文未翻译地泄露给界面（如 ``resume_expired_detail``
    的 ``detail`` 参数源自远端错误响应，可能长达上千字符）。这里优先裁剪结构化串里最长的
    字符串参数，保持重新编码后仍是合法的 ``[code] {params}``；非结构化文本或裁剪后仍超限
    时退回按原始字符裁剪。

    超长的非字符串参数先降级成自身的 JSON 文本再参与裁剪：容器值同样可能撑爆预算——
    ``video_duration_invalid`` 回显的是调用方拒绝的原始配置值，导入或手工编辑的
    ``project.json`` 能把它写成一个大数组——而 JSON 原生类型不经 ``default=str``，
    没有字符串参数可收窄时就会退到裸切片，把信封切在 JSON 中途。

    裁剪按重新编码后的实际长度迭代收敛，不用一次算准的差值：``"`` 与 ``\\`` 之类的字符经
    JSON 转义后占两列，超额长度与原始字符数不等长，一次估算会把本可收窄的参数误判成砍不动。
    """
    if len(reason) <= limit:
        return reason
    match = _STRUCTURED_RE.match(reason)
    if match is None:
        return reason[:limit]
    code = match.group(1)
    if code not in FAILURE_CODE_KEYS:
        return reason[:limit]
    raw_params = match.group(2)
    if not raw_params:
        return reason[:limit]
    try:
        parsed = json.loads(raw_params)
    except ValueError, RecursionError:
        return reason[:limit]
    if not isinstance(parsed, dict):
        return reason[:limit]
    params = shrinkable_copy(parsed)

    gaps = parsed.get("gaps")
    kept_gaps: dict[str, dict[str, Any]] = {}
    if (
        code in GENERATION_INPUT_FAILURE_CODES
        and isinstance(gaps, list)
        and all(
            isinstance(gap, dict)
            and isinstance(gap.get("code"), str)
            and gap["code"] in GENERATION_INPUT_FAILURE_CODES
            and isinstance(gap.get("name"), str)
            and gap.get("asset_type") in (None, "character", "scene", "prop", "product")
            for gap in gaps
        )
    ):
        for gap in gaps:
            kept_gaps.setdefault(gap["code"], {key: gap.get(key) for key in ("code", "asset_type", "name")})
        params["gaps"] = list(kept_gaps.values())
        omitted = parsed.get("gaps_omitted", 0)
        params["gaps_omitted"] = (omitted if isinstance(omitted, int) else 0) + len(gaps) - len(kept_gaps)

    shrinkable: list[tuple[dict[str, Any], str]] = [
        (params, key) for key, value in params.items() if isinstance(value, str)
    ]
    shrinkable.extend((gap, "name") for gap in kept_gaps.values())
    shrinkable.extend(nested_detail_slots(params))
    if not shrinkable:
        return reason[:limit]

    if not shrink_json_strings(params, shrinkable, params_budget(code, limit)):
        return reason[:limit]
    return encode_failure(code, **params)


_COMFYUI_ARTIFACT_MISMATCH_CODES = frozenset({"comfyui_output_type_mismatch", "comfyui_output_container_mismatch"})


def failure_message_key(code: str, params: Mapping[str, Any]) -> str:
    """已登记失败码的文案 key。``model_discontinued`` 按参数里有没有下线日期与后继，选用省去对应一句的文案。"""
    key = FAILURE_CODE_KEYS[code]
    if code == "model_discontinued":
        if not params.get("shutdown_date"):
            key += "_undated"
        if not params.get("successor"):
            key += "_no_successor"
    return key


def render_failure(error_message: str | None, translate: Callable[..., str], names: DisplayNames) -> str | None:
    """Render a stored failure reason for display via the request Translator.

    Recognised ``[code]`` / ``[code] {params}`` strings render to localized text; cascade
    reasons nest the upstream reason in their ``reason`` param and are expanded
    recursively, so it is localized too. Everything else (raw exception text, legacy rows,
    malformed payloads) passes through unchanged.

    Cascade nesting is self-limiting: each layer re-encodes the previous envelope into JSON,
    so escaping makes the string grow super-linearly and the write side caps it well before
    the depth could threaten the recursion limit.

    Provider and model IDs in the params render as display names from ``names``; the stored
    params keep the IDs.

    The two ComfyUI artifact-mismatch codes take their ``expected`` extension list from the
    stored ``media_type`` here rather than from the row: the list is a projection of a static
    whitelist, so every stored row — including those written before the text listed it —
    renders with the whitelist this build actually enforces.
    """
    if not error_message:
        return error_message
    parsed = parse_failure(error_message)
    if parsed is None:
        return error_message
    code, params = parsed
    if code == CASCADE_FAILURE_CODE:
        nested_reason = params.get("reason")
        if isinstance(nested_reason, str):
            params = {**params, "reason": render_failure(nested_reason, translate, names)}
    if code in {"declarative_template_render_failed", "declarative_response_extract_failed"}:
        detail = params.get("detail")
        if is_validation_message(detail):
            params = {**params, "detail": render_message(detail["key"], detail["params"], translate, names)}
    if code in _COMFYUI_ARTIFACT_MISMATCH_CODES:
        media_type = params.get("media_type")
        params = {**params, "expected": expected_suffixes_text(media_type if isinstance(media_type, str) else "")}
    return render_generation_input_error(failure_message_key(code, params), params, translate, names)


def parse_failure(error_message: str | None) -> tuple[str, dict[str, Any]] | None:
    """把已登记的 ``[code] {params}`` 拆成机器码与参数；原始/畸形原因返回 ``None``。"""
    if not error_message:
        return None
    match = _STRUCTURED_RE.match(error_message)
    if match is None:
        return None
    code = match.group(1)
    if code not in FAILURE_CODE_KEYS:
        return None
    raw_params = match.group(2)
    if not raw_params:
        return code, {}
    try:
        parsed = json.loads(raw_params)
    except ValueError, RecursionError:
        return None
    if not isinstance(parsed, dict):
        return None
    return code, parsed
