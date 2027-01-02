"""Material generation preview and submission share one resolved request."""

import asyncio
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from lib.config.resolver import ConfigResolver, project_image_quality, project_resolution
from lib.db import async_session_factory
from lib.generation.free_generation import reference_path
from lib.generation.generation_queue import get_generation_queue
from lib.generation.spec import GenerationSpec, ReferenceInput, TargetOverrides
from lib.generation.video_request_facts import (
    VideoRequestCostFacts,
    require_video_request_facts,
    snapshot_video_request_facts,
)
from lib.infra.api_errors import BadRequestError
from lib.project.project_manager import get_project_manager
from lib.video_runtime.image_resolution import ImageRuntime
from lib.video_runtime.resolution import VideoRuntime
from server.services.admission.cost_estimation import (
    estimate_image_batch_cost,
    quote_video_request,
    resolve_provider_billing_mode,
)
from server.services.runtime import CallerContext, Services


class FreeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    media_type: Literal["image", "video"]
    prompt: str = Field(min_length=1)
    model: str | None = Field(None, pattern=r"^[^/]+/.+$")
    aspect_ratio: str = Field("16:9", pattern=r"^[1-9]\d*:[1-9]\d*$")
    resolution: str | None = None
    duration_seconds: int | None = Field(None, ge=1)
    generate_audio: bool | None = None
    count: int = Field(1, ge=1, le=8, strict=True)
    client_request_id: str | None = Field(None, min_length=1, max_length=256)
    reference_inputs: tuple[ReferenceInput, ...] = ()


async def resolve(body: FreeRequest, project_name: str | None, services: Services | None = None):
    pm = services.projects if services else get_project_manager()
    sessions = services.sessions if services else async_session_factory
    project = await asyncio.to_thread(pm.load_project, project_name) if project_name else {}
    root = await asyncio.to_thread(pm.get_project_path, project_name) if project_name else None
    resolver = services.capabilities if services else ConfigResolver(sessions)
    slots = [r.slot for r in body.reference_inputs]
    start, end = slots.count("start_image"), slots.count("end_image")
    refs = slots.count("reference_image")
    if start > 1 or end > 1 or refs + start + end != len(slots) or (end and not start):
        raise BadRequestError("material_invalid")
    for ref in body.reference_inputs:
        await reference_path(ref, root)
    duration = audio = quality = None
    amount = currency = None
    billing_mode = "metered"
    if body.media_type == "image":
        settings = TargetOverrides(image_model=body.model, image_resolution=body.resolution).settings(project)
        lane: Literal["i2i", "t2i"] = "i2i" if slots else "t2i"
        snapshot = await ImageRuntime(resolver).read_bucket(settings, lane)
        resolution = (
            project_resolution(settings, snapshot.provider_id, snapshot.model_id) or snapshot.default_resolution
        )
        quality = project_image_quality(settings, snapshot.provider_id, snapshot.model_id)
        price = await estimate_image_batch_cost(
            settings,
            [lane],
            aspect_ratio=body.aspect_ratio,
            reference_count=len(slots),
            resolver=resolver,
            session_factory=sessions,
        )
        async with sessions() as session:
            billing_mode = await resolve_provider_billing_mode(session, snapshot.provider_id)
        if quote := price.lane_quotes.get(lane):
            amount, currency = quote
        references = tuple(r.model_copy(update={"role": "reference_image"}) for r in body.reference_inputs)
    else:
        settings = TargetOverrides(video_model=body.model, video_resolution=body.resolution).settings(project)
        bucket: Literal["r2v", "i2v"] = "r2v" if refs else "i2v"
        read = await VideoRuntime(resolver).read_bucket(settings, bucket if start or refs else None)
        if not start and not refs and not read.snapshot.effective.get("text_to_video"):
            raise BadRequestError("video_capability_missing_t2v")
        facts = require_video_request_facts(
            snapshot_video_request_facts(
                read.snapshot,
                settings,
                route="storyboard" if start else "reference_video",
                generation_type=bucket,
                uses_end_frame=bool(end),
                requested_audio=read.requested_audio if body.generate_audio is None else body.generate_audio,
            )
        )
        duration = body.duration_seconds or next(iter(facts.allowed_durations), 5)
        if facts.allowed_durations and duration not in facts.allowed_durations:
            raise BadRequestError("material_invalid")
        resolution, audio = facts.resolution, facts.generate_audio
        snapshot = facts.request_snapshot or read.snapshot
        references = body.reference_inputs
        video_quote = await quote_video_request(
            VideoRequestCostFacts(facts, duration, body.aspect_ratio, bool(start), refs), sessions
        )
        if video_quote:
            amount, currency = video_quote.amount, video_quote.currency
            billing_mode = video_quote.billing_mode
    spec = GenerationSpec(
        scope_kind="project" if project_name else "global",
        project_name=project_name,
        media_type=body.media_type,
        task_type="free_" + body.media_type,
        model=f"{snapshot.provider_id}/{snapshot.model_id}",
        resolution=resolution,
        quality=quality,
        aspect_ratio=body.aspect_ratio,
        duration_seconds=duration,
        generate_audio=audio,
        prompt=body.prompt,
        references=references,
        count=body.count,
    )
    limit = snapshot.reference_images.to_json()
    spec.check_references(limit)
    resolutions = list(snapshot.effective.get("resolutions") or ())
    if body.resolution and resolutions and body.resolution.lower() not in {str(r).lower() for r in resolutions}:
        raise BadRequestError("material_invalid")
    return spec, {
        "target_count": 1,
        "count_per_target": spec.count,
        "total_calls": spec.count,
        "billing_mode": billing_mode,
        "estimated_cost": amount * spec.count if billing_mode != "subscription" and amount is not None else None,
        "currency": currency,
        "model": spec.model,
        "resolved_params": spec.model_dump(mode="json"),
        "capabilities": {
            "max_reference_images": limit,
            "resolutions": resolutions,
            "durations": list(snapshot.effective.get("durations") or ()),
        },
    }


async def submit(
    body: FreeRequest,
    user_id: str,
    project_name: str | None,
    services: Services | None = None,
    caller: CallerContext | None = None,
):
    from contextlib import AsyncExitStack

    from lib.generation.generation_admission import admission_file_lock

    queue = services.queue if services else get_generation_queue()
    if body.client_request_id:
        existing = await queue.free_receipt(
            project_name=project_name, user_id=user_id, client_request_id=body.client_request_id
        )
        if existing:
            return existing
    material_ids = (
        sorted({r.material_id for r in body.reference_inputs if r.kind == "material" and r.material_id})
        if project_name
        else []
    )
    async with AsyncExitStack() as locks:
        if project_name:
            for mid in material_ids:
                await locks.enter_async_context(admission_file_lock("material", project_name, mid))
        spec, _ = await resolve(body, project_name, services)
        if caller:
            return await queue.submit_free(
                spec,
                user_id,
                body.client_request_id,
                source=caller.source,
                origin_session_id=caller.session_id,
                origin_tool_call_id=caller.tool_call_id,
                origin_input_command=caller.input_command,
            )
        return await queue.submit_free(spec, user_id, body.client_request_id)
