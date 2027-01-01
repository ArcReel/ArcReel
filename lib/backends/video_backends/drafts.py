"""内置视频通道共用的样片转正片轮询参数与过期信号。"""

from arcreel_market_core.video_backend_contract import VideoDraftUpgradeRequest, VideoGenerationRequest


def upgrade_poll_request(
    request: VideoDraftUpgradeRequest, resolution: str, *, billed_audio: bool | None = None
) -> VideoGenerationRequest:
    """沿用提交时的任务、端点与回调，轮询正片时不传素材或样片标志。"""
    return VideoGenerationRequest(
        prompt="",
        output_path=request.output_path,
        aspect_ratio=request.aspect_ratio,
        duration_seconds=request.duration_seconds,
        resolution=resolution,
        generate_audio=request.generate_audio,
        poll_timeout_seconds=request.poll_timeout_seconds,
        project_name=request.project_name,
        task_id=request.task_id,
        on_provider_resubmit_unsafe=request.on_provider_resubmit_unsafe,
        on_provider_response=request.on_provider_response,
        execution_endpoint=request.execution_endpoint,
        submitted_base_url=request.submitted_base_url,
        service_tier=request.service_tier,
        billed_audio=billed_audio,
    )


_DRAFT_EXPIRY_MARKERS = ("expired", "not found", "not_found", "not exist", "deleted", "过期", "不存在", "失效")


def is_draft_expired(exc: BaseException, *, extra_markers: tuple[str, ...] = ()) -> bool:
    text = getattr(getattr(exc, "response", None), "text", None)
    message = f"{exc} {text}".lower() if isinstance(text, str) else str(exc).lower()
    return ("draft" in message or "样片" in message) and any(
        token in message for token in (*_DRAFT_EXPIRY_MARKERS, *extra_markers)
    )
