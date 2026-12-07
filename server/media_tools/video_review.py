"""Host-neutral read-only tool that renders contact sheets for video units so an Agent can look at them.

Each unit's chosen video version is read from its version snapshot. Its machine-check signals (black spans,
freeze spans, shot cuts) are computed lazily and cached per version (``lib.video_review.signals``); frames are
sampled around them and laid out by ``lib.video_review.contact_sheet``. The sheets travel back as image content
blocks after the JSON, which carries the signals too.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from lib.artifacts.version_manager import VersionManager
from lib.final_cut.basis import version_snapshot
from lib.infra.ffmpeg import FfmpegUnavailableError
from lib.infra.media_probe import MediaProbeError, probe_video_frame_times
from lib.project.project_manager import is_reference_video_project
from lib.video_review.contact_sheet import MAX_SHOT_FRAMES, ContactSheet, ContactSheetError, build_contact_sheets
from lib.video_review.signals import SignalDetectionError, VideoSignals, signals_for
from server.agent_toolset.declaration import ToolImage
from server.media_tools.context import tool_error, tool_problem
from server.media_tools.resource_versions import project_video_unit_ids
from server.tool_runtime import CallerContext, ProjectScope, Services, ToolOutcome, ToolRequest

_OPERATION = "inspect_video_units"

DEFAULT_UNITS_PER_PAGE = 4
MAX_UNITS_PER_PAGE = 16
MAX_FRAMES_PER_UNIT = MAX_SHOT_FRAMES
MAX_FRAMES_PER_CALL = 96
DEFAULT_FRAMES_PER_UNIT = 8
_EXTRACT_CONCURRENCY = 3
_SIGNALS_CACHE_DIR = Path(".cache") / "video_signals"

type UnitStatus = Literal["ok", "video_missing", "video_unreadable"]


class InspectVideoUnitsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    unit_ids: list[str] = Field(
        min_length=1,
        description="要看的视频单元 ID 列表：分镜图生视频为分镜 ID（如 E1S01），参考生视频为 unit_id（如 E1U1）",
    )
    version: StrictInt | None = Field(
        default=None,
        ge=1,
        description="视频版本号，对列表中每个视频单元都取这个版本；省略时取各单元的 current 版本",
    )
    frames: StrictInt = Field(
        default=DEFAULT_FRAMES_PER_UNIT,
        ge=1,
        le=MAX_FRAMES_PER_UNIT,
        description=(
            f"每个视频单元的帧数预算，默认 {DEFAULT_FRAMES_PER_UNIT}；"
            "镜头数超过预算时，每个镜头至少一帧优先，实际帧数提到镜头数（至多 "
            f"{MAX_FRAMES_PER_UNIT}）"
        ),
    )
    limit: StrictInt = Field(
        default=DEFAULT_UNITS_PER_PAGE,
        ge=1,
        le=MAX_UNITS_PER_PAGE,
        description=f"每页最多返回的视频单元数（默认 {DEFAULT_UNITS_PER_PAGE}，上限 {MAX_UNITS_PER_PAGE}），避免单次联系表过多撑爆上下文",
    )
    offset: StrictInt = Field(
        default=0,
        ge=0,
        description="分页起始偏移（从 0 开始）；续拉下一页时传入上一页返回的 pagination.next_offset",
    )


@dataclass(frozen=True, slots=True)
class InspectedUnit:
    unit_id: str
    version: int | None
    status: UnitStatus
    sheets: tuple[ContactSheet, ...] = ()
    signals: VideoSignals | None = None
    signals_cached: bool = False
    detail: str | None = None
    available_versions: tuple[int, ...] = ()

    @property
    def frame_count(self) -> int:
        return sum(len(sheet.frames) for sheet in self.sheets)


@dataclass(frozen=True, slots=True)
class InspectVideoUnitsResult:
    frame_budget_per_unit: int
    units: tuple[InspectedUnit, ...]
    total: int = 0
    offset: int = 0
    limit: int = DEFAULT_UNITS_PER_PAGE
    model_review: None = field(default=None)
    """预留给服务端原生视频 MLLM 审阅，恒为 None。"""

    @property
    def total_frames(self) -> int:
        return sum(unit.frame_count for unit in self.units)

    @property
    def has_more(self) -> bool:
        return self.offset + len(self.units) < self.total

    @property
    def next_offset(self) -> int | None:
        return self.offset + len(self.units) if self.has_more else None


def _snapshot_of(
    project_path: Path, versions: VersionManager, resource_type: str, unit_id: str, version: int
) -> Path | None:
    found = version_snapshot(project_path, versions, resource_type, unit_id, version)
    return found[0] if found is not None else None


def _available_versions(versions: VersionManager, resource_type: str, unit_id: str) -> list[int]:
    return [
        record["version"]
        for record in versions.get_versions(resource_type, unit_id).get("versions", [])
        if isinstance(record, Mapping) and isinstance(record.get("version"), int)
    ]


def _signals_cache_file(project_path: Path, resource_type: str, unit_id: str, version: int) -> Path:
    return project_path / _SIGNALS_CACHE_DIR / resource_type / f"{unit_id}_v{version}.json"


async def _inspect_unit(
    video: Path | None,
    *,
    cache_file: Path | None,
    unit_id: str,
    version: int | None,
    frames: int,
    limiter: asyncio.Semaphore,
) -> InspectedUnit:
    if video is None or version is None or cache_file is None:
        return InspectedUnit(unit_id=unit_id, version=version, status="video_missing")
    async with limiter:
        try:
            frame_times = await probe_video_frame_times(video)
            signals, cached = await signals_for(video, frame_times, cache_file=cache_file)
            sheets = await build_contact_sheets(
                video, unit_id=unit_id, version=version, frames=frames, frame_times=frame_times, signals=signals
            )
        except (MediaProbeError, ContactSheetError, SignalDetectionError) as exc:
            return InspectedUnit(unit_id=unit_id, version=version, status="video_unreadable", detail=str(exc))
    return InspectedUnit(
        unit_id=unit_id, version=version, status="ok", sheets=sheets, signals=signals, signals_cached=cached
    )


async def inspect_video_units(
    request: ToolRequest[InspectVideoUnitsRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[InspectVideoUnitsResult]:
    unit_ids = list(dict.fromkeys(request.value.unit_ids))
    offset = request.value.offset
    limit = request.value.limit
    try:

        def find_missing_units() -> tuple[dict[str, Any], list[str]]:
            project = services.projects.load_project(scope.project_name)
            known = project_video_unit_ids(services.projects, scope.project_name, project)
            return project, [unit_id for unit_id in unit_ids if unit_id not in known]

        project, missing = await asyncio.to_thread(find_missing_units)
        if missing:
            return tool_problem(
                f"视频单元不存在：{', '.join(missing)}", code="video_unit_not_found", params={"unit_ids": missing}
            )

        total = len(unit_ids)
        page_unit_ids = unit_ids[offset : offset + limit]
        if not page_unit_ids:
            return ToolOutcome(
                value=InspectVideoUnitsResult(
                    frame_budget_per_unit=request.value.frames,
                    units=(),
                    total=total,
                    offset=offset,
                    limit=limit,
                )
            )
        frames = min(request.value.frames, MAX_FRAMES_PER_CALL // len(page_unit_ids))

        resource_type = "reference_videos" if is_reference_video_project(project) else "videos"

        def resolve_versions() -> (
            tuple[Path, dict[str, list[int]], list[tuple[str, int | None, Path | None]]] | ToolOutcome[Any]
        ):
            project_path = services.projects.get_project_path(scope.project_name)
            versions = VersionManager(project_path)
            targets: list[tuple[str, int | None, Path | None]] = []
            available_by_unit: dict[str, list[int]] = {}
            for unit_id in page_unit_ids:
                version = request.value.version
                available = available_by_unit[unit_id] = _available_versions(versions, resource_type, unit_id)
                if version is None:
                    current = versions.get_current_version(resource_type, unit_id)
                    version = current if current > 0 else None
                elif version not in available:
                    return tool_problem(
                        f"视频单元「{unit_id}」没有版本 v{version}；现有版本：{', '.join(map(str, available)) or '无'}",
                        code="version_not_found",
                        params={"unit_id": unit_id, "available_versions": available},
                    )
                video = (
                    _snapshot_of(project_path, versions, resource_type, unit_id, version)
                    if version is not None
                    else None
                )
                targets.append((unit_id, version, video))
            return project_path, available_by_unit, targets

        resolved = await asyncio.to_thread(resolve_versions)
        if isinstance(resolved, ToolOutcome):
            return resolved
        project_path, available_by_unit, targets = resolved

        limiter = asyncio.Semaphore(_EXTRACT_CONCURRENCY)
        units = await asyncio.gather(
            *(
                _inspect_unit(
                    video,
                    cache_file=_signals_cache_file(project_path, resource_type, unit_id, version)
                    if version is not None
                    else None,
                    unit_id=unit_id,
                    version=version,
                    frames=frames,
                    limiter=limiter,
                )
                for unit_id, version, video in targets
            )
        )
        units = [replace(unit, available_versions=tuple(available_by_unit[unit.unit_id])) for unit in units]
        return ToolOutcome(
            value=InspectVideoUnitsResult(
                frame_budget_per_unit=frames,
                units=tuple(units),
                total=total,
                offset=offset,
                limit=limit,
            )
        )
    except FfmpegUnavailableError as exc:
        return tool_problem(f"随包 ffmpeg 不可用，无法出联系表：{exc}", code="ffmpeg_unavailable")
    except Exception as exc:
        return tool_error(_OPERATION, exc)


def _sheets_in_order(value: InspectVideoUnitsResult) -> list[ContactSheet]:
    return [sheet for unit in value.units for sheet in unit.sheets]


def _signals_projection(signals: VideoSignals) -> dict[str, Any]:
    return {
        "duration_seconds": signals.duration_seconds,
        "black": [{"start": span.start, "end": span.end} for span in signals.black],
        "freeze": [{"start": span.start, "end": span.end} for span in signals.freeze],
        "cuts": list(signals.cuts),
        "shots": len(signals.shots),
    }


def inspect_video_units_projection(value: InspectVideoUnitsResult) -> dict[str, Any]:
    image_number = 0
    units: list[dict[str, Any]] = []
    for unit in value.units:
        sheets: list[dict[str, Any]] = []
        for sheet in unit.sheets:
            image_number += 1
            sheets.append(
                {
                    "image": image_number,
                    "times": [round(frame.time_seconds, 3) for frame in sheet.frames],
                    "marked_frames": [
                        {"time": round(frame.time_seconds, 3), "tags": list(frame.tags)}
                        for frame in sheet.frames
                        if frame.tags
                    ],
                }
            )
        entry: dict[str, Any] = {
            "unit_id": unit.unit_id,
            "version": unit.version,
            "available_versions": list(unit.available_versions),
            "status": unit.status,
            "frame_count": unit.frame_count,
            "sheets": sheets,
        }
        if unit.signals is not None:
            entry["signals"] = _signals_projection(unit.signals)
        if unit.detail is not None:
            entry["detail"] = unit.detail
        units.append(entry)
    total = value.total or len(units)
    has_more = value.offset + len(units) < total
    next_offset = value.offset + len(units) if has_more else None
    return {
        "inspect_video_units": {
            "frame_budget_per_unit": value.frame_budget_per_unit,
            "total_frames": value.total_frames,
            "units": units,
            "pagination": {
                "total": total,
                "offset": value.offset,
                "limit": value.limit,
                "returned": len(units),
                "has_more": has_more,
                "next_offset": next_offset,
            },
            "model_review": value.model_review,
        }
    }


def inspect_video_units_images(value: InspectVideoUnitsResult) -> list[ToolImage]:
    return [ToolImage(data=sheet.jpeg, mime_type="image/jpeg") for sheet in _sheets_in_order(value)]


def inspect_video_units_summary(value: InspectVideoUnitsResult) -> str:
    sheets = len(_sheets_in_order(value))
    unseen = [unit.unit_id for unit in value.units if unit.status != "ok"]
    text = f"已为 {len(value.units) - len(unseen)} 个视频单元出 {sheets} 张联系表，共 {value.total_frames} 帧（每单元预算 {value.frame_budget_per_unit} 帧，镜头多的单元会超出预算），图片按 image 序号附在后面"
    if unseen:
        text = f"{text}；没有可看的画面：{', '.join(unseen)}"
    if value.has_more:
        text = f"{text}（当前页 offset={value.offset}、returned={len(value.units)}/{value.total}，下一页请传 offset={value.next_offset}）"
    return text


__all__ = [
    "DEFAULT_FRAMES_PER_UNIT",
    "DEFAULT_UNITS_PER_PAGE",
    "MAX_FRAMES_PER_CALL",
    "MAX_FRAMES_PER_UNIT",
    "MAX_UNITS_PER_PAGE",
    "InspectVideoUnitsRequest",
    "InspectVideoUnitsResult",
    "inspect_video_units",
    "inspect_video_units_images",
    "inspect_video_units_projection",
    "inspect_video_units_summary",
]
