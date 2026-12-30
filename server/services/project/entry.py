"""项目入口与源文写入服务：列出/创建项目、上传源文与编辑源文文本。"""

import asyncio
import contextlib
import tempfile
from collections.abc import Generator
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.agent.profile_manifest import ContentMode
from lib.catalog.errors import ModelNotInCatalogError
from lib.episode.episode_source_commands import (
    EpisodeSource,
    EpisodeSourceError,
    SourceEdit,
    SourceWindow,
    cut_episodes,
    read_episode_source,
    read_source_window,
    set_episode_source_text,
)
from lib.episode.source_kinds import SourceKind
from lib.i18n import _ as i18n_message
from lib.infra.api_errors import UnprocessableError
from lib.infra.async_thread import run_sync_transaction
from lib.script.source_loader import (
    ConflictError,
    CorruptFileError,
    FileSizeExceededError,
    SourceDecodeError,
    UnsupportedFormatError,
)
from lib.speech.narration_config import POST_PRODUCTION, TTS_GROUP_FIELDS, NarrationConfigError, NarrationDelivery
from lib.telemetry.project_events import record_project_event
from server.services.project.narration_settings import NarrationSettingsInput, new_project_narration_fields
from server.services.project.source_import import (
    SourceUploadRole,
    import_source,
    validate_source_filename,
)
from server.services.runtime import (
    CallerContext,
    NoArguments,
    PositiveEpisode,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    migration_gate,
    model_not_in_catalog_problem,
    unexpected_problem,
)

NARRATION_CONFIG_PROBLEMS = {
    "narration_tts_model_required": "设置项目配音覆盖时，请先传 audio_backend（provider/model）",
    "narration_tts_model_invalid": "audio_backend 不是可用的 TTS 模型，需为音频供应商下的 provider/model",
    "narration_tts_voice_required": "use_tts 需要非空的 narration_voice",
    "narration_tts_speed_invalid": "narration_speed 必须是正的有限数值或 null",
}


class CreateProjectToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(description="项目唯一标识，只能包含字母、数字和连字符；后续工具以它寻址项目")
    title: str = Field(default="", description="用户可见的项目标题")
    content_mode: ContentMode = Field(
        default="narration", description="内容模式：narration 说书解说、drama 剧集、ad 广告/短片"
    )
    generation_mode: Literal["storyboard", "reference_video"] = Field(
        default="storyboard", description="生成模式：storyboard 先出分镜图再生视频、reference_video 参考图直接生视频"
    )
    aspect_ratio: str = Field(default="9:16", description="画面比例，如 9:16、16:9")
    default_duration: int | None = Field(
        default=None, gt=0, description="默认单镜时长（秒）；缺省不写入，由视频模型能力决定；广告/短片项目不可用"
    )
    target_duration: int | None = Field(default=None, gt=0, description="成片目标时长（秒）；仅广告/短片项目可用")
    brief: str | None = Field(
        default=None, description="广告/短片首集原文（简报），创建后用 edit_source_text 按 revision 修改"
    )
    narration_delivery: NarrationDelivery = Field(
        default=POST_PRODUCTION,
        description=(
            "旁白交付方式：post_production 后期配音（画外音文字随字幕交付，创作者自行配音）、"
            "use_tts 由 ArcReel 生成 TTS 旁白配音；创建后用户可在项目设置里修改"
        ),
    )
    audio_backend: str | SkipJsonSchema[None] = Field(
        default=None,
        description="TTS 模型，形如 provider/model；省略配音设置时整组跟随全局",
    )
    narration_voice: str | SkipJsonSchema[None] = Field(
        default=None, description="旁白音色 id；选择模型后可指定音色，省略取该模型首个建议音色"
    )
    narration_direction: str | None = Field(default=None, description="可选的旁白演绎指导，仅支持该能力的模型可用")
    narration_speed: float | None = Field(
        default=None,
        description="配音语速倍率（正数）；项目覆盖中省略或传 null 表示使用供应商默认语速",
    )

    @model_validator(mode="after")
    def validate_mode_fields(self) -> CreateProjectToolRequest:
        if self.content_mode == "ad":
            if self.default_duration is not None:
                raise ValueError("广告/短片项目不持有 default_duration")
        elif self.target_duration is not None or self.brief is not None:
            raise ValueError("target_duration 与 brief 仅广告/短片项目可用")
        return self


class UploadSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str = Field(description="带 .txt 或 .md 扩展名的纯文件名（不含目录、不以点开头）")
    content: str = Field(description="源文件的文本内容")
    on_conflict: Literal["fail", "rename"] = "fail"
    role: SourceUploadRole = Field(
        default="whole_source",
        description=(
            "whole_source：登记为整本源文的文件，接在文件清单末尾，供分集规划切分；"
            "episode：登记为一集自带原文的集，接在播出顺序末尾，分配新集 ID"
        ),
    )
    source_kind: SourceKind | None = None


class ReadSourceWindowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    offset: int | None = Field(
        default=None, ge=0, strict=True, description="当前文件的绝对字符偏移。省略从未切分处开始，翻页传 next_cursor"
    )
    limit: int = Field(default=5000, ge=1, le=50000, strict=True, description="本次最多读取的 Unicode 码点数")
    revision: str | None = Field(default=None, min_length=1, description="翻页时传上次读到的 revision，防止串页")


class EpisodeCut(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    end: int = Field(gt=0, strict=True, description="当前文件内不含终点的绝对 Unicode 码点偏移，须严格递增")
    title: str = Field(default="", max_length=200)


class CutEpisodesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    revision: str = Field(min_length=1, description="read_source_window 返回的当前余段 revision")
    cuts: list[EpisodeCut] = Field(
        min_length=1, description="从 remaining_ranges[0].start 起连续切分，每集从上一集 end 开始"
    )


class GetEpisodeSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    episode_id: PositiveEpisode


class EditSourceTextRequest(SourceEdit):
    episode_id: PositiveEpisode


def _zh(key: str, **kwargs: Any) -> str:
    return i18n_message(key, "zh", **kwargs)


async def list_projects(
    _request: ToolRequest[NoArguments],
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[list[dict[str, Any]]]:
    def _list() -> list[dict[str, Any]]:
        result = []
        for name in sorted(services.projects.list_projects()):
            try:
                project = services.projects.load_project(name)
            except FileNotFoundError, ValueError:
                continue
            result.append(
                {
                    "name": name,
                    "title": project.get("title", ""),
                    "content_mode": project.get("content_mode"),
                    "generation_mode": project.get("generation_mode"),
                }
            )
        return result

    try:
        return ToolOutcome(value=await asyncio.to_thread(_list))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"list_projects 失败: {exc}"))


async def create_project(
    request: ToolRequest[CreateProjectToolRequest],
    caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    value = request.value
    try:
        narration = await new_project_narration_fields(
            NarrationSettingsInput(
                delivery=value.narration_delivery,
                audio_backend=value.audio_backend,
                narration_voice=value.narration_voice,
                narration_speed=value.narration_speed,
                narration_direction=value.narration_direction,
                provided=frozenset(value.model_fields_set & set(TTS_GROUP_FIELDS)),
            ),
            resolver=services.capabilities,
        )
    except NarrationConfigError as exc:
        return ToolOutcome(
            problem=ToolProblem("invalid_request", NARRATION_CONFIG_PROBLEMS.get(exc.code, i18n_message(exc.code)))
        )
    except ModelNotInCatalogError as exc:
        return ToolOutcome(problem=model_not_in_catalog_problem(exc))
    except UnprocessableError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", _zh(exc.key, **exc.params)))

    def _create() -> dict[str, Any]:
        name = services.projects.normalize_project_name(value.name)
        with services.projects.creating_project(name, content_mode=value.content_mode, publish=False):
            project = services.projects.create_project_metadata(
                name,
                value.title,
                content_mode=value.content_mode,
                aspect_ratio=value.aspect_ratio,
                default_duration=value.default_duration,
                extras={
                    "generation_mode": value.generation_mode,
                },
                target_duration=value.target_duration,
                brief=value.brief,
                narration=narration,
            )
        return {"name": name, "project": project}

    try:
        created = await run_sync_transaction(_create)
    except FileExistsError as exc:
        return ToolOutcome(problem=ToolProblem("project_exists", str(exc)))
    except ValueError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"create_project 失败: {exc}"))

    await record_project_event(
        "project_created",
        created["name"],
        metadata=created["project"],
        source=caller.source,
        content_type=value.content_mode,
        generation_method=value.generation_mode,
        narration_delivery=value.narration_delivery,
        source_type="brief" if value.brief else "manual",
    )
    return ToolOutcome(value=created)


async def upload_source(
    request: ToolRequest[UploadSourceRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    value = request.value

    @contextlib.contextmanager
    def _temporary_source() -> Generator[Path]:
        source_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=Path(value.filename).suffix, delete=False) as source:
                source_path = Path(source.name)
                source.write(value.content.encode("utf-8"))
                source.flush()
            yield source_path
        finally:
            if source_path is not None:
                source_path.unlink(missing_ok=True)

    def _import():
        if Path(value.filename).suffix.lower() not in {".txt", ".md"}:
            raise UnsupportedFormatError(ext=Path(value.filename).suffix)
        validate_source_filename(value.filename, value.role)
        with _temporary_source() as path:
            return import_source(
                services.projects,
                scope.project_name,
                path,
                value.filename,
                value.source_kind,
                value.on_conflict,
                value.role,
            )

    try:
        result = await run_sync_transaction(_import)
        if value.role == "episode":
            result["episode_id"] = result.pop("episode")
        return ToolOutcome(value=result)
    except EpisodeSourceError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
    except ValueError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", str(exc)))
    except UnsupportedFormatError as exc:
        return ToolOutcome(problem=ToolProblem("unsupported_format", str(exc)))
    except FileSizeExceededError as exc:
        return ToolOutcome(problem=ToolProblem("source_too_large", str(exc)))
    except (SourceDecodeError, CorruptFileError) as exc:
        return ToolOutcome(problem=ToolProblem("invalid_source", str(exc)))
    except ConflictError as exc:
        return ToolOutcome(problem=ToolProblem("source_conflict", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("upload_source", exc))


async def read_whole_source_window(
    request: ToolRequest[ReadSourceWindowRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[SourceWindow]:
    value = request.value
    try:
        return ToolOutcome(
            value=await asyncio.to_thread(
                read_source_window, services.projects, scope.project_name, value.offset, value.limit, value.revision
            )
        )
    except EpisodeSourceError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))


async def cut_source_episodes(
    request: ToolRequest[CutEpisodesRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[dict[str, Any]]:
    value = request.value
    try:
        ids, cursor, exhausted, _ = await run_sync_transaction(
            cut_episodes,
            services.projects,
            scope.project_name,
            value.revision,
            [(cut.end, {"title": cut.title.strip()}) for cut in value.cuts],
            absolute=True,
        )
        return ToolOutcome(value={"episode_ids": ids, "cursor": cursor, "source_exhausted": exhausted})
    except EpisodeSourceError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))


async def get_episode_source(
    request: ToolRequest[GetEpisodeSourceRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[EpisodeSource]:
    try:
        return ToolOutcome(
            value=await asyncio.to_thread(
                read_episode_source, services.projects, scope.project_name, request.value.episode_id
            )
        )
    except EpisodeSourceError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("get_episode_source", exc))


async def edit_source_text(
    request: ToolRequest[EditSourceTextRequest], scope: ProjectScope, caller: CallerContext, services: Services
) -> ToolOutcome[dict[str, Any]]:
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    try:
        result = await run_sync_transaction(
            set_episode_source_text, services.projects, scope.project_name, request.value.episode_id, request.value
        )
        return ToolOutcome(value=result.model_dump(exclude={"text"}))
    except EpisodeSourceError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("edit_source_text", exc))
