"""按保存态模型的生效能力快照派生一键媒体测试连接的最小默认参数与占位参考图。

仅在 ``POST /api/v1/custom-endpoints/trial-runs`` 以 ``model_ref`` 发起一键连接测试且省略
``parameters`` 时使用；所有能力档位均取自 ``target.snapshot``，不另起能力常量。
"""

from __future__ import annotations

import functools
import io
from collections.abc import Mapping

from PIL import Image

from arcreel_catalog_core import DurationConstraints
from arcreel_market_core.aspect_size import IMAGE_TIER_SHORT_EDGE, VIDEO_TIER_SHORT_EDGE, resolution_to_short_edge
from arcreel_market_core.endpoint_definition import AssetData
from arcreel_market_core.video_backend_contract import VideoAudioMode
from lib.backends.video_frame_slots import (
    reference_image_limit,
    snapshot_request_capabilities,
    video_request_conditions,
)
from lib.config.resolver import apply_duration_constraints
from lib.infra.api_errors import BadRequestError

from .inputs import EndpointTestAssets, EndpointTestParameters
from .trial_run import TrialRunTarget

DEFAULT_IMAGE_TEST_PROMPT = "A simple red circle on a white background"
DEFAULT_VIDEO_TEST_PROMPT = "A calm blue sky with drifting clouds"

_TEST_PNG_SIZE = (512, 512)
_TEST_PNG_COLOR = (235, 240, 248)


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
    """按保存态模型的生效能力快照派生最小默认测试参数（与必要时的最小测试参考图）。"""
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
