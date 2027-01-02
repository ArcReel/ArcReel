from collections.abc import Mapping
from dataclasses import fields
from types import EllipsisType
from typing import TYPE_CHECKING

from arcreel_catalog_core import VideoFacts
from arcreel_market_core.video_backend_contract import (
    ReferenceAudioMode,
    VideoAudioMode,
    VideoCapabilities,
    VideoDraftCapabilities,
    VideoRoute,
)
from lib.backends.input_limits import InputLimit
from lib.backends.providers import PROVIDER_KLING, video_audio_always_billed
from lib.capabilities.kernel import (
    AudioProtocol,
    CapabilitySnapshot,
    DraftProtocol,
    Endpoint,
    RequestConditions,
    inputs_conflict,
    resolve,
)

if TYPE_CHECKING:
    from arcreel_catalog_core import CatalogEntry

UNRECORDED_VIDEO_FACTS = VideoFacts()

FRAME_AUDIO_EXCLUSIONS = (
    frozenset({"first_frame", "reference_audio"}),
    frozenset({"last_frame", "reference_audio"}),
)


def entry_video_facts(entry: CatalogEntry | None) -> VideoFacts:
    """条目上的视频模型事实；对应不上条目或条目不是视频时全部未收录。"""
    if entry is not None and isinstance(entry.facts, VideoFacts):
        return entry.facts
    return UNRECORDED_VIDEO_FACTS


def reference_image_limit(caps: VideoCapabilities) -> InputLimit[int]:
    """一份视频能力（调用通道的声明或生效能力）的参考图上限。"""
    return InputLimit.from_json(caps.max_reference_images)


def reference_audio_count_limit(caps: VideoCapabilities) -> InputLimit[int]:
    """参考音频段数上限；参考音频模式为 ``NONE`` 时不接受。"""
    if caps.reference_audio_mode == ReferenceAudioMode.NONE:
        return InputLimit.unsupported()
    return InputLimit.from_json(caps.max_reference_audio_count)


def supports_reference_audio(caps: VideoCapabilities, inputs: frozenset[str]) -> bool:
    """当前画面输入能否与角色音频同传。逐图绑定不能把首帧当作角色参考图。"""
    return (
        reference_audio_count_limit(caps).accepts_input
        and ("first_frame" not in inputs or caps.first_frame)
        and ("last_frame" not in inputs or caps.last_frame)
        and ("reference_images" not in inputs or reference_image_limit(caps).accepts_input)
        and (not caps.reference_audio_per_image or "reference_images" in inputs)
        and not inputs_conflict(inputs | {"reference_audio"}, caps.exclusive_inputs)
    )


def video_route_for_resource_type(resource_type: str) -> VideoRoute:
    return "r2v" if resource_type == "reference_videos" else "i2v"


def billed_audio_for_request(
    provider: str | None, caps: VideoCapabilities | None, bucket: VideoRoute, requested: bool
) -> bool | None:
    if video_audio_always_billed(provider):
        return True
    return caps.audio_track_for_route(bucket).output_audio(requested) if caps is not None else None


def audio_protocol(mode: VideoAudioMode) -> AudioProtocol:
    return {
        VideoAudioMode.CONTROLLABLE: AudioProtocol.SWITCH,
        VideoAudioMode.ALWAYS_ON: AudioProtocol.NO_SWITCH,
        VideoAudioMode.ALWAYS_OFF: AudioProtocol.SILENT,
    }[mode]


def video_endpoint(channel: VideoCapabilities) -> Endpoint:
    slots = {k for k in ("text_to_video", "first_frame", "last_frame") if getattr(channel, k)}
    if channel.max_reference_images != 0:
        slots.add("reference_images")
    if channel.reference_audio_mode == ReferenceAudioMode.DIRECT:
        slots.add("reference_audio")
    defaults = {
        k: getattr(channel, k)
        for k in (
            "max_reference_images",
            "max_reference_audio_count",
            "max_reference_audio_total_seconds",
            "reference_audio_per_image",
            "max_prompt_chars",
            "first_frame_ratio_adaptive_only",
        )
    }
    draft = (
        DraftProtocol(
            trigger=channel.draft.trigger,
            can_upgrade=channel.draft.can_upgrade,
            draft_resolutions=channel.draft.draft_resolutions,
            upgrade_resolutions=channel.draft.upgrade_resolutions,
            default_ttl_hours=channel.draft.ttl_hours,
        )
        if channel.draft is not None and channel.draft.supported and channel.draft.trigger is not None
        else None
    )
    return Endpoint(
        "video",
        frozenset(slots),
        defaults=defaults,
        exclusive_inputs=channel.exclusive_inputs,
        audio=audio_protocol(channel.audio_track),
        reference_audio=audio_protocol(channel.reference_route_audio_track)
        if channel.reference_route_audio_track
        else None,
        draft=draft,
    )


def resolve_video_model(
    endpoint: Endpoint,
    facts: VideoFacts,
    overrides: object = None,
    *,
    model_id: str = "",
    provider_id: str = "",
    always_bill_audio: bool = False,
    default_resolution: str | None = None,
    official: bool = False,
    request: RequestConditions | None = None,
) -> CapabilitySnapshot:
    values = {f.name: getattr(facts, f.name) for f in fields(facts)}
    constraints = facts.duration_constraints
    values["duration_constraints"] = {
        "by_resolution": constraints.by_resolution,
        "with_reference_images": constraints.with_reference_images,
        "with_end_frame": constraints.with_end_frame,
    }
    if facts.draft is not None:
        values["draft"] = {
            "resolutions": facts.draft.resolutions,
            "upgrade_resolutions": facts.draft.upgrade_resolutions,
            "ttl_hours": facts.draft.ttl_hours,
        }
    else:
        values.pop("draft", None)
    legacy_primary_always_on = (
        provider_id == PROVIDER_KLING
        and isinstance(overrides, Mapping)
        and overrides.get("audio_track") == VideoAudioMode.ALWAYS_ON
    )
    return resolve(
        endpoint,
        facts=values,
        overrides=overrides,
        model_id=model_id,
        provider_id=provider_id,
        request=request,
        official=official,
        always_bill_audio=always_bill_audio,
        default_resolution=default_resolution,
        legacy_primary_always_on=legacy_primary_always_on,
    )


def projected_video_capabilities(snapshot: CapabilitySnapshot, *, base: bool = False) -> VideoCapabilities:
    values = snapshot.base if base else snapshot.effective

    primary = VideoAudioMode(snapshot.audio_track("i2v", base=base))
    reference = VideoAudioMode(snapshot.audio_track("r2v", base=base))
    explicit_reference = snapshot.endpoint.reference_audio is not None or (
        not base and "reference_route_has_audio_track" in snapshot.overrides
    )
    total_seconds = values["max_reference_audio_total_seconds"]
    draft_caps = (
        VideoDraftCapabilities(
            supported=snapshot.draft_capabilities.can_generate_draft,
            can_upgrade=snapshot.draft_capabilities.can_upgrade_draft,
            trigger=snapshot.draft_capabilities.trigger,
            draft_resolutions=snapshot.draft_capabilities.draft_resolutions,
            upgrade_resolutions=snapshot.draft_capabilities.upgrade_resolutions,
            ttl_hours=snapshot.draft_capabilities.ttl_hours,
        )
        if snapshot.draft_capabilities is not None
        else None
    )
    return VideoCapabilities(
        exclusive_inputs=snapshot.endpoint.exclusive_inputs,
        text_to_video=values["text_to_video"],
        first_frame=values["first_frame"],
        last_frame=values["last_frame"],
        max_reference_images=values["max_reference_images"],
        max_prompt_chars=values.get("max_prompt_chars"),
        reference_audio_mode=ReferenceAudioMode(values["reference_audio_mode"]),
        max_reference_audio_count=values["max_reference_audio_count"],
        max_reference_audio_total_seconds=float(total_seconds) if total_seconds is not None else None,
        reference_audio_per_image=values.get("reference_audio_per_image", False),
        first_frame_ratio_adaptive_only=values.get("first_frame_ratio_adaptive_only", False),
        resolutions=tuple(values["resolutions"]) if values.get("resolutions") else None,
        audio_track=primary,
        reference_route_audio_track=reference if explicit_reference or reference != primary else None,
        draft=draft_caps,
    )


class VideoEndpointCapabilities:
    @classmethod
    def describe_video_endpoint(cls, model: str, entry: CatalogEntry | None = None) -> Endpoint:
        raise NotImplementedError

    @classmethod
    def video_capabilities_for_model(
        cls, model: str, entry: CatalogEntry | EllipsisType | None = ...
    ) -> VideoCapabilities:
        description = (
            cls.describe_video_endpoint(model)
            if isinstance(entry, EllipsisType)
            else cls.describe_video_endpoint(model, entry)
        )
        return channel_projection(description)


def channel_projection(endpoint: Endpoint, request: RequestConditions | None = None) -> VideoCapabilities:
    facts: dict[str, object] = {"last_frame": True, "reference_audio": True}
    if endpoint.draft is not None and endpoint.draft.draft_resolutions:
        facts["draft"] = {
            "resolutions": endpoint.draft.draft_resolutions,
            "upgrade_resolutions": endpoint.draft.upgrade_resolutions,
            "ttl_hours": endpoint.draft.default_ttl_hours,
        }
    return projected_video_capabilities(resolve(endpoint, facts=facts, request=request))


def effective_video_capabilities(
    channel: VideoCapabilities, facts: VideoFacts, overrides: object = None
) -> VideoCapabilities:
    return projected_video_capabilities(resolve_video_model(video_endpoint(channel), facts, overrides))
