"""Project-bound material tools shared by both MCP transports."""

import asyncio
import io
import math
import shutil
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from PIL import Image, ImageDraw, ImageFont, ImageOps
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PositiveInt, model_validator

from lib.artifacts.version_manager import VersionManager
from lib.infra.api_errors import ApiError
from lib.infra.async_thread import run_sync_transaction
from lib.infra.media_probe import probe_media, probe_video_frame_times
from lib.material import global_materials, materials
from lib.material.global_library import ensure_global_material_file
from lib.material.sources import list_project_sources, save_target_version_as_material
from lib.material.work_files import ensure_work_file, hold_work_file
from lib.project.resource_paths import resource_of_path, resource_relative_path
from lib.video_review.contact_sheet import MAX_FRAMES_PER_SHEET, MAX_SHEET_EDGE, build_contact_sheets
from lib.video_review.signals import signals_for
from server.agent_toolset.declaration import BLOCKED, ToolDeclaration, ToolImage, ToolRisk
from server.services.media.material_upload import claim_upload
from server.services.project.end_frame import EndFrameError
from server.services.project.material_apply import apply_material_to_target
from server.services.runtime import (
    CallerContext,
    ProjectScope,
    ScriptFilename,
    Services,
    ToolOutcome,
    ToolRequest,
    tool_problem,
)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class ListMaterialsRequest(Input):
    scope: Literal["project", "global", "project_sources"] = "project"
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)
    media_type: materials.MediaType | None = None
    source_kind: materials.SourceKind | None = None
    source_category: str | None = None
    favorite: bool | None = None
    q: str | None = None
    since: AwareDatetime | None = None
    until: AwareDatetime | None = None
    sort: Literal["newest", "oldest", "updated", "name"] = "newest"

    @model_validator(mode="after")
    def valid_filters(self) -> Self:
        if self.scope == "project_sources":
            if self.favorite is not None or self.source_kind:
                raise ValueError("source_kind and favorite require owned materials")
        elif self.source_category is not None:
            raise ValueError("source_category requires project_sources")
        if self.since and self.until and self.since > self.until:
            raise ValueError("invalid date range")
        return self


async def list_materials(
    request: ToolRequest[ListMaterialsRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[dict]:
    args = request.value
    filters = args.model_dump(exclude={"scope"}, exclude_none=True)
    if args.scope == "global":
        page = await global_materials.list_global_materials(**filters)
    else:
        root = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
        if args.scope == "project_sources":
            page = await asyncio.to_thread(list_project_sources, root, **filters)
        else:
            page = await asyncio.to_thread(materials.list_project_materials, root, **filters)
    return ToolOutcome(value={"scope": args.scope, **page})


class Material(Input):
    kind: Literal["material"]
    scope: Literal["project", "global"] = "project"
    material_id: str = Field(min_length=1)


class Target(Input):
    kind: Literal["target"]
    resource_type: str = Field(
        description="资源类型，衍生图用 character_derivative 或 scene_derivative，资源 ID 为本体名/衍生名。"
    )
    resource_id: str = Field(min_length=1)
    version: PositiveInt | None = None


class ProjectPath(Input):
    kind: Literal["path"]
    relative_path: str = Field(min_length=1)


class InspectMediaRequest(Input):
    targets: list[Annotated[Material | Target | ProjectPath, Field(discriminator="kind")]] = Field(
        min_length=1, max_length=16
    )
    mode: Literal["auto", "full", "contact_sheet", "signals_only"] = "auto"
    timestamps_seconds: list[Annotated[float, Field(ge=0, allow_inf_nan=False)]] | None = Field(
        None, min_length=1, max_length=MAX_FRAMES_PER_SHEET
    )
    frames: int = Field(6, ge=1, le=MAX_FRAMES_PER_SHEET)
    detect_signals: bool = False


def _safe(root: Path, relative: str) -> Path:
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts or "\\" in relative or not rel.parts:
        raise ValueError("invalid media path")
    path = root / rel
    if path.resolve() != root.resolve() / rel or any((root / p).is_symlink() for p in [rel, *rel.parents]):
        raise ValueError("invalid media path")
    materials.media_type_for(path.suffix.lower())
    return path


def _storage_type(kind: str) -> str:
    if kind == "narration_audio":
        return "audio"
    return kind if kind.endswith("s") or kind == "audio" else kind + "s"


def _target_file(root: Path, target: Target) -> tuple[str, int | None]:
    kind, key = _storage_type(target.resource_type), target.resource_id
    rel = resource_relative_path(kind, key)
    if resource_of_path(rel) != (kind, key):
        raise ValueError("invalid resource")
    manager = VersionManager(root)
    info = manager.get_versions(kind, key)
    version = target.version or info.get("current_version")
    for row in info.get("versions", []):
        if row["version"] == version:
            return manager.resolve_snapshot_path(root, kind, row["file"]).relative_to(root).as_posix(), version
    if target.version:
        raise FileNotFoundError
    return rel, None


@asynccontextmanager
async def media_file(
    project: Path, data_root: Path, target: Material | Target | ProjectPath, row: dict[str, Any]
) -> AsyncGenerator[Path]:
    """定位媒体并登记工作文件租约，由调用方决定持有到单项检查还是整批评估结束。"""
    root = project
    ensure = ensure_work_file
    if isinstance(target, Target):
        rel, row["version"] = await asyncio.to_thread(_target_file, project, target)
    elif isinstance(target, ProjectPath):
        rel = target.relative_path
    elif target.scope == "global":
        root = data_root
        ensure = ensure_global_material_file
        rel = (await global_materials.get_global_material(target.material_id)).relative_path
    else:
        rel = (await asyncio.to_thread(materials.get_project_material, project, target.material_id)).relative_path

    path = await asyncio.to_thread(_safe, root, rel)
    row["media_type"] = materials.media_type_for(path.suffix.lower())
    with hold_work_file(path):
        await ensure(root, rel)
        yield path


def _image(path: Path, edge: int | None) -> tuple[Image.Image | None, dict]:
    with Image.open(path) as image:
        size = {"width": image.width, "height": image.height}
        if edge is None:
            return None, size
        image.thumbnail((edge, edge))
        return ImageOps.exif_transpose(image).convert("RGB"), size


def _jpeg(image: Image.Image) -> ToolImage:
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=88)
    return ToolImage(buffer.getvalue(), "image/jpeg")


def _sheet(tiles: list[tuple[int, Image.Image]]) -> ToolImage:
    cols = math.ceil(math.sqrt(len(tiles)))
    cell = min(460, MAX_SHEET_EDGE // cols)
    sheet = Image.new("RGB", (cols * cell, math.ceil(len(tiles) / cols) * cell), "#171717")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=21)
    for i, (index, image) in enumerate(tiles):
        x, y = i % cols * cell, i // cols * cell
        image.thumbnail((cell - 40, cell - 40))
        sheet.paste(image, (x + (cell - image.width) // 2, y + (cell - 36 - image.height) // 2))
        draw.text((x + 12, y + cell - 34), f"#{index}", font=font, fill="white")
    return _jpeg(sheet)


@dataclass
class Inspection:
    items: list[dict] = field(default_factory=list)
    images: list[ToolImage] = field(default_factory=list)


async def _video(path: Path, args: InspectMediaRequest, row: dict, result: Inspection) -> None:
    times = await probe_video_frame_times(path)
    signals = None
    if args.detect_signals or args.mode == "signals_only":
        try:
            signals, _ = await signals_for(path, times)
            row["signals"] = signals.to_json()
        except Exception as exc:
            signals = None
            row["signal_warning"] = f"Signal detection unavailable ({type(exc).__name__})"
    if args.mode == "signals_only":
        return
    sheets = await build_contact_sheets(
        path,
        unit_id=f"#{row['index']}",
        version=row.get("version") or 0,
        frames=args.frames,
        max_sheets=None if args.timestamps_seconds else 1,
        frame_times=times,
        signals=signals,
        timestamps_seconds=args.timestamps_seconds,
    )
    row["timestamps_seconds"] = [frame.time_seconds for sheet in sheets for frame in sheet.frames]
    result.images.extend(ToolImage(sheet.jpeg, "image/jpeg") for sheet in sheets)


async def inspect_media(
    request: ToolRequest[InspectMediaRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Inspection]:
    project = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    args = request.value
    result = Inspection()
    tiles: list[tuple[int, Image.Image]] = []
    first_image_position = 0
    hidden = None if caller.is_arcreel_agent else {"relative_path"}
    for i, target in enumerate(args.targets, 1):
        row: dict[str, Any] = {"index": i, "target": target.model_dump(exclude_none=True, exclude=hidden)}
        result.items.append(row)
        try:
            async with media_file(project, scope.data_root, target, row) as path:
                kind = row["media_type"]
                if kind == "image":
                    edge = 420 if args.mode == "contact_sheet" or tiles else (1280 if args.mode == "auto" else 1800)
                    image, size = await asyncio.to_thread(_image, path, None if args.mode == "signals_only" else edge)
                    row.update(size)
                    if image is not None and args.mode == "full":
                        result.images.append(await asyncio.to_thread(_jpeg, image))
                    elif image is not None:
                        if not tiles:
                            first_image_position = len(result.images)
                        tiles.append((i, image))
                else:
                    probe = await probe_media(path)
                    stream = probe.first_stream(kind)
                    if not stream:
                        raise ValueError("missing stream")
                    row.update(
                        duration_seconds=stream.duration_seconds,
                        width=stream.width,
                        height=stream.height,
                        has_audio=probe.first_stream("audio") is not None,
                    )
                    if kind == "video":
                        await _video(path, args, row, result)
            if caller.is_arcreel_agent and (
                isinstance(target, Target) or (isinstance(target, Material) and target.scope == "project")
            ):
                row["relative_path"] = path.relative_to(project).as_posix()
            row["status"] = "ok"
        except OSError, ValueError, RuntimeError, ApiError, Image.DecompressionBombError:
            row["status"] = "unreadable"
    if args.mode == "auto" and len(tiles) == 1:
        result.images.insert(first_image_position, await asyncio.to_thread(_jpeg, tiles[0][1]))
    elif tiles:
        result.images.append(await asyncio.to_thread(_sheet, tiles))
    return ToolOutcome(value=result)


class ImportMaterialRequest(Input):
    local_path: str | None = Field(None, min_length=1)
    upload_ticket: str | None = Field(None, pattern="^[a-f0-9]{32}$")
    name: str | None = Field(None, min_length=1, max_length=255)
    purpose: str | None = Field(None, max_length=512)

    @model_validator(mode="after")
    def exclusive(self) -> Self:
        if bool(self.local_path) == bool(self.upload_ticket):
            raise ValueError("choose one of local_path or upload_ticket")
        return self


async def import_material(
    request: ToolRequest[ImportMaterialRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[materials.MaterialRecord]:
    args = request.value
    project = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    cleanup = None
    try:
        if args.local_path and caller.is_arcreel_agent:
            source = Path(args.local_path)
            relative = source.relative_to(project) if source.is_absolute() else source
            path = await asyncio.to_thread(_safe, project, relative.as_posix())
            filename = path.name
            if not await asyncio.to_thread(path.is_file):
                raise ValueError("expected regular file")
        elif args.upload_ticket and caller.source == "mcp":
            path, filename = await run_sync_transaction(
                claim_upload,
                scope.data_root,
                scope.project_name,
                caller.user_id,
                caller.token_fingerprint,
                args.upload_ticket,
            )
            cleanup = path.parent
        else:
            return tool_problem("内嵌会话使用项目内 local_path，外部 MCP 使用 upload_ticket")
        return ToolOutcome(
            value=await materials.create_project_material_from_file(
                project,
                path,
                name=args.name or Path(filename).stem,
                source_kind="import",
                source_detail={"purpose": args.purpose, "original_filename": filename},
                created_by_user_id=caller.user_id,
            )
        )
    except ValueError, OSError, ApiError:
        return tool_problem("文件或上传票据无效，请检查项目、凭证、路径和媒体格式")
    finally:
        if cleanup:
            await run_sync_transaction(shutil.rmtree, cleanup, ignore_errors=True)


class ApplyTarget(Input):
    target_kind: Literal["asset_sheet", "storyboard", "end_frame", "style_reference"]
    asset_type: str | None = None
    asset_name: str | None = None
    derivative_name: str | None = Field(
        None, description="角色造型名或场景变体名，须搭配所属本体的 asset_type 和 asset_name。"
    )
    script_file: ScriptFilename | None = None
    unit_id: str | None = None


class ManageMaterialRequest(Input):
    action: Literal["adopt_global", "promote_to_global", "save_from_target", "apply_to_target", "rename", "favorite"]
    material_id: str | None = Field(None, min_length=1)
    name: str | None = Field(None, min_length=1, max_length=255)
    favorite: bool | None = None
    resource_type: str | None = Field(
        None, description="保存来源的资源类型，含 character_derivative 和 scene_derivative。"
    )
    resource_id: str | None = None
    version: PositiveInt | None = None
    target: ApplyTarget | None = None


async def manage_material(
    request: ToolRequest[ManageMaterialRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[Any]:
    args = request.value
    project = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)
    key = args.material_id
    try:
        if args.action == "save_from_target" and args.resource_type and args.resource_id and not key:
            return ToolOutcome(
                value=await save_target_version_as_material(
                    project, _storage_type(args.resource_type), args.resource_id, version=args.version, name=args.name
                )
            )
        if not key:
            return tool_problem("缺少素材 ID 或源目标")
        if args.action == "adopt_global":
            return ToolOutcome(
                value=await global_materials.adopt_global_to_project(scope.data_root, project, key, name=args.name)
            )
        if args.action == "promote_to_global":
            return ToolOutcome(
                value=await global_materials.promote_project_to_global(scope.data_root, project, key, name=args.name)
            )
        if args.action == "apply_to_target" and args.target:
            return ToolOutcome(value=await apply_material_to_target(project, key, **args.target.model_dump()))
        if args.action == "rename" and args.name:
            return ToolOutcome(
                value=await run_sync_transaction(materials.update_project_material, project, key, name=args.name)
            )
        if args.action == "favorite" and args.favorite is not None:
            return ToolOutcome(
                value=await run_sync_transaction(
                    materials.update_project_material, project, key, favorite=args.favorite
                )
            )
    except OSError, ValueError, ApiError, EndFrameError:
        return tool_problem("素材或目标不可用")
    return tool_problem("操作参数不完整")


MATERIAL_TOOLS = (
    ToolDeclaration(
        name="list_materials",
        description="分页查询项目素材、只读项目来源（source_category）或全局素材。自有素材支持收藏和创建时间过滤。",
        risk=ToolRisk.READ_ONLY,
        migration=BLOCKED,
        request_model=ListMaterialsRequest,
        domain_key="materials",
        handler=list_materials,
    ),
    ToolDeclaration(
        name="inspect_media",
        description=(
            "查看素材、目标版本或项目相对路径。仅查元数据和视频黑帧、冻结、切镜等信号时用 mode=signals_only，不返回图片。"
            "默认单图返回预览，多图合成编号联系表。用 mode=full 逐张查看，mode=contact_sheet 强制合并图片。"
            "视频默认返回一张时间戳联系表，detect_signals=true 可附带信号。"
            "内嵌会话可在宿主允许时用原生 Read 读取项目素材或目标的 relative_path。外部 /mcp 不返回文件路径。"
        ),
        risk=ToolRisk.READ_ONLY,
        migration=BLOCKED,
        request_model=InspectMediaRequest,
        domain_key="media",
        handler=inspect_media,
        projection=lambda v: {"items": v.items},
        images=lambda v: v.images,
    ),
    ToolDeclaration(
        name="import_material",
        description="内嵌会话传项目内 local_path。外部 MCP 用相同 Bearer 凭证向 /api/v1/projects/{project_name}/materials/upload-ticket 上传 multipart file，再传一次性 upload_ticket（10 分钟）。",
        risk=ToolRisk.EDIT,
        migration=BLOCKED,
        request_model=ImportMaterialRequest,
        domain_key="material",
        handler=import_material,
    ),
    ToolDeclaration(
        name="manage_material",
        description="采用全局素材、另存全局副本、保存正式目标版本、将项目素材应用到 target，或修改项目素材名称和收藏。",
        risk=ToolRisk.EDIT,
        migration=BLOCKED,
        request_model=ManageMaterialRequest,
        domain_key="material",
        handler=manage_material,
    ),
)
