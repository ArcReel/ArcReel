"""Free generation uses the worker's existing provider, checkpoint and settlement contracts."""

import asyncio
import shutil
import tempfile
from collections.abc import Awaitable
from contextlib import ExitStack, asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from arcreel_market_core.video_backend_contract import DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS, VideoGenerationRequest
from lib.artifacts.visual_artifact_provenance import VisualReference
from lib.backends.image_backends.base import ImageGenerationRequest, ReferenceImage
from lib.backends.providers import CallPurpose
from lib.backends.video_backends.registry import backend_metered_usage
from lib.billing.ledger import Ledger
from lib.config.resolver import ConfigResolver, ProviderModel
from lib.db import async_session_factory
from lib.generation.generation_queue import get_generation_queue
from lib.generation.result_sink import MaterialSink, ResultSink
from lib.generation.spec import GenerationSpec, ReferenceInput
from lib.generation.video_resume import cleanup_video_staging
from lib.infra.path_safety import safe_join
from lib.material.global_library import ensure_global_material_file
from lib.material.global_materials import get_global_material
from lib.material.materials import get_project_material
from lib.material.sources import list_project_sources
from lib.material.work_files import ensure_work_file, hold_work_file
from lib.project.project_manager import get_project_manager
from lib.script.reference_video.execution_checkpoint import FreeVideoSubmissionCheckpoint, free_staging_path
from lib.video_runtime.assembly import assemble_video
from lib.video_runtime.image_assembly import assemble_image
from lib.video_runtime.image_resolution import ImageRuntime
from lib.video_runtime.resolution import VideoRuntime


async def reference_path(ref: ReferenceInput, project: Path | None, stage: Path | None = None) -> Path:
    global_ref = ref.kind == "global_material" or project is None
    root = get_project_manager().data_root if global_ref else project
    assert root is not None
    if ref.material_id or ref.kind in ("material", "global_material"):
        key = ref.material_id or ref.locator or ""
        record = (
            await get_global_material(key) if global_ref else await asyncio.to_thread(get_project_material, root, key)
        )
        if record.media_type != "image":
            raise ValueError("expected an image")
        rel = record.relative_path
    else:
        if global_ref or not ref.locator:
            raise ValueError("expected a project source")
        sources = await asyncio.to_thread(list_project_sources, root, media_type="image", limit=2**31)
        rel = ref.locator
        if not any(entry["relative_path"] == rel for entry in sources["items"]):
            raise ValueError("unknown project source")
    path = await asyncio.to_thread(safe_join, root, rel)
    if stage is None:
        return path
    with hold_work_file(path):
        if global_ref:
            await ensure_global_material_file(root, rel)
        else:
            await ensure_work_file(root, rel)
        dest = stage.with_suffix(path.suffix)
        await asyncio.to_thread(shutil.copyfile, path, dest)
        return dest


async def storyboard_extra_slots(project: Path, references: list[ReferenceInput]) -> tuple[VisualReference, ...]:
    """分镜图在自身冻结阶段统一快照，预览与执行都用原始路径去重。"""
    slots = []
    for ref in references:
        path = await reference_path(ref, project)
        slots.append(VisualReference(path, "source", "material", ref.material_id or ref.locator, kind="original"))
    return tuple(slots)


@asynccontextmanager
async def hold_storyboard_extra_slots(project: Path, references: list[ReferenceInput]):
    """执行分镜生成前物化并持有远端全局素材，直到冻结快照完成。"""
    slots: list[VisualReference] = []
    data_root = get_project_manager().data_root
    with ExitStack() as stack:
        for ref in references:
            path = await reference_path(ref, project)
            if ref.kind == "global_material":
                assert data_root is not None
                stack.enter_context(hold_work_file(path))
                await ensure_global_material_file(data_root, path.relative_to(data_root).as_posix())
            slots.append(VisualReference(path, "source", "material", ref.material_id or ref.locator, kind="original"))
        yield tuple(slots)


formal_references: ContextVar[tuple[Path, ...]] = ContextVar("formal_references", default=())


@asynccontextmanager
async def stage_formal_references(project_name: str):
    """Hold immutable, task-local copies through the provider call."""
    from lib.generation.spec import generation_options

    refs = generation_options.get().get("reference_inputs")
    if not refs:
        yield
        return
    root = await asyncio.to_thread(get_project_manager().get_project_path, project_name)
    directory = await asyncio.to_thread(tempfile.TemporaryDirectory, prefix="arcreel-refs-")
    try:
        paths = []
        for i, ref in enumerate(refs):
            paths.append(
                await reference_path(ReferenceInput.model_validate(ref), root, Path(str(directory.name)) / f"ref-{i}")
            )
        with formal_references.set(tuple(paths)):
            yield
    finally:
        await asyncio.to_thread(directory.cleanup)


async def execute_free(task: dict[str, Any], *, job_id: str | None = None) -> dict[str, Any]:
    cp = FreeVideoSubmissionCheckpoint.load(task) if job_id else None
    spec = cp.spec if cp else GenerationSpec.model_validate(task["payload"]["spec"])
    if (spec.scope_kind, spec.project_name, spec.task_type) != (
        task["scope_kind"],
        task["project_name"],
        task["task_type"],
    ):
        raise ValueError("free generation scope mismatch")
    pm = get_project_manager()
    project = await asyncio.to_thread(pm.get_project_path, spec.project_name) if spec.project_name else None
    sink: ResultSink[Awaitable[dict[str, Any]]] = MaterialSink(project or pm.data_root, spec, task)
    stage = await asyncio.to_thread(free_staging_path, task)
    await asyncio.to_thread(stage.mkdir, parents=True, exist_ok=True)
    try:
        paths: dict[str, list[Path]] = {}
        if not cp:
            for i, ref in enumerate(spec.references):
                paths.setdefault(ref.slot, []).append(await reference_path(ref, project, stage / f"ref-{i}"))
        output = stage / ("output.png" if spec.media_type == "image" else "output.mp4")
        await _generate(spec, task, paths, output, cp, job_id)
        return await sink.publish(output)
    finally:
        if spec.media_type == "video":
            await cleanup_video_staging(task)
        else:
            await asyncio.to_thread(shutil.rmtree, stage, ignore_errors=True)


async def _generate(
    spec: GenerationSpec,
    task: dict[str, Any],
    paths: dict[str, list[Path]],
    output: Path,
    cp: FreeVideoSubmissionCheckpoint | None,
    job_id: str | None,
) -> None:
    resolver = ConfigResolver(async_session_factory)
    task_id = task["task_id"]
    ledger = Ledger()
    refs = paths.get("reference_image", [])

    def record():
        return ledger.record(
            project_name=spec.project_name,
            scope_kind=spec.scope_kind,
            user_id=task["user_id"],
            provider=spec.provider_id,
            model=spec.model_id,
            call_type=spec.media_type,
            task_id=task_id,
            purpose=CallPurpose.GENERATION_TASK,
            prompt=spec.prompt,
            resolution=spec.resolution,
            duration_seconds=spec.duration_seconds,
            generate_audio=spec.generate_audio,
            aspect_ratio=spec.aspect_ratio,
        )

    if spec.media_type == "image":
        target = await ImageRuntime(resolver).resolve(
            None, {"image_provider": spec.provider_id, "image_model": spec.model_id}, bucket="i2i" if refs else "t2i"
        )
        backend = await assemble_image(target.spec)
        from lib.backends.image_capabilities import gate_image_request

        await gate_image_request(
            backend,
            provider_id=spec.provider_id,
            reference_count=len(refs),
            reference_paths=refs,
            snapshot=target.snapshot,
        )
        async with record() as call:
            call.success(
                await backend.generate(
                    ImageGenerationRequest(
                        prompt=spec.prompt,
                        output_path=output,
                        reference_images=[ReferenceImage(str(p)) for p in refs],
                        aspect_ratio=spec.aspect_ratio,
                        image_size=spec.resolution,
                        quality=spec.quality,
                        project_name=spec.project_name,
                        task_id=task_id,
                    )
                )
            )
        return
    runtime = VideoRuntime(resolver)
    identity = ProviderModel(spec.provider_id, spec.model_id)
    video = (
        await runtime.submitted(identity, cp.endpoint_guard, job_id=job_id)
        if cp and job_id
        else await runtime.materialized(identity)
    )
    video_backend = await assemble_video(video.spec)
    request = VideoGenerationRequest(
        prompt=spec.prompt,
        output_path=output,
        aspect_ratio=spec.aspect_ratio,
        duration_seconds=spec.duration_seconds or 5,
        resolution=spec.resolution,
        generate_audio=bool(spec.generate_audio),
        billed_audio=spec.generate_audio,
        start_image=next(iter(paths.get("start_image", [])), None),
        end_image=next(iter(paths.get("end_image", [])), None),
        reference_images=refs or None,
        project_name=spec.project_name,
        task_id=task_id,
        poll_timeout_seconds=task.get("video_poll_timeout_seconds", DEFAULT_VIDEO_POLL_TIMEOUT_SECONDS),
        submitted_base_url=task.get("submitted_base_url"),
    )
    if job_id:
        from dataclasses import replace

        from lib.backends.video_frame_slots import snapshot_request_capabilities, video_request_conditions

        call_id = await ledger.pending_call_id_for_task(task_id)
        result = await video_backend.resume_video(job_id, request)
        if call_id is not None:
            ref_count = sum(1 for ref in spec.references if ref.slot == "reference_image")
            has_start = any(ref.slot == "start_image" for ref in spec.references)
            has_end = any(ref.slot == "end_image" for ref in spec.references)
            conditions = video_request_conditions(
                resolution=spec.resolution,
                has_first_frame=has_start,
                has_last_frame=has_end,
                has_reference_images=ref_count > 0,
            )
            metering_request = replace(
                request,
                start_image=Path("start") if has_start else None,
                end_image=Path("end") if has_end else None,
                reference_images=[Path(f"ref-{i}") for i in range(ref_count)] or None,
                video_capabilities=snapshot_request_capabilities(video.snapshot, conditions, model=spec.model_id),
            )
            await ledger.resume_success(
                call_id=call_id, result=result, usage=backend_metered_usage(video_backend, metering_request, result)
            )
        return
    from lib.backends.video_frame_slots import (
        gate_video_request,
        snapshot_request_capabilities,
        video_request_conditions,
    )

    conditions = video_request_conditions(
        resolution=spec.resolution,
        has_first_frame=bool(request.start_image),
        has_last_frame=bool(request.end_image),
        has_reference_images=bool(refs),
    )
    request.video_capabilities = snapshot_request_capabilities(video.snapshot, conditions, model=spec.model_id)
    gate_video_request(
        caps=request.video_capabilities,
        provider=spec.provider_id,
        model=spec.model_id,
        prompt=spec.prompt,
        has_image=bool(paths),
        has_first_frame=bool(request.start_image),
        end_image=request.end_image,
        reference_images=refs,
    )
    checkpoint = FreeVideoSubmissionCheckpoint(
        task_id=task_id,
        scope_kind=spec.scope_kind,
        project_name=spec.project_name,
        provider_id=spec.provider_id,
        provider_model_id=spec.model_id,
        endpoint_guard=video.endpoint_guard,
        spec=spec,
    )
    await get_generation_queue().persist_execution_checkpoint(checkpoint)
    async with record() as call:
        result = await video_backend.generate(request)
        call.success(result, usage=backend_metered_usage(video_backend, request, result))
