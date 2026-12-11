"""项目入口与源文写入服务：列出/创建项目、上传源文与编辑源文文本。"""

import asyncio
import contextlib
import tempfile
from collections.abc import Callable, Generator, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.json_schema import SkipJsonSchema

from lib.agent.profile_manifest import ContentMode
from lib.catalog.errors import ModelNotInCatalogError
from lib.episode.episode_ids import describe_episode_for_agent
from lib.episode.episode_ledger import is_derived_episode_name, normalize_source_text
from lib.episode.episode_paths import episode_source_path, episode_source_relpath
from lib.episode.episode_source_commands import (
    EpisodeSourceError,
    add_own_source_episode,
    set_episode_source_text,
)
from lib.episode.episode_sources import is_whole_source_file_path, whole_source_files
from lib.episode.source_file_changes import (
    SourceFileChangeError,
    SourceFileChangeOutcome,
    edit_whole_source_file,
    insert_whole_source_file,
    render_source_file_impact_text,
    replace_whole_source_file,
)
from lib.episode.source_kinds import SourceKind
from lib.episode.source_trash import trash_source_file
from lib.i18n import _ as i18n_message
from lib.infra.api_errors import UnprocessableError
from lib.infra.async_thread import run_sync_transaction
from lib.script.source_loader import (
    ConflictError,
    CorruptFileError,
    FileSizeExceededError,
    OnConflict,
    SourceDecodeError,
    SourceLoader,
    UnsupportedFormatError,
)
from lib.speech.narration_config import POST_PRODUCTION, NarrationConfigError, NarrationDelivery
from server.services.project.narration_settings import NarrationSettingsInput, new_project_narration_fields
from server.services.runtime import (
    CallerContext,
    NoArguments,
    ProjectScope,
    Services,
    ToolOutcome,
    ToolProblem,
    ToolRequest,
    migration_gate,
    model_not_in_catalog_problem,
    unexpected_problem,
)
from server.services.tasks.episode_activity import episode_has_active_tasks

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
    grid_storyboard: bool = Field(default=False, description="是否使用宫格分镜；广告/短片项目不支持")
    aspect_ratio: str = Field(default="9:16", description="画面比例，如 9:16、16:9")
    default_duration: int | None = Field(
        default=None, gt=0, description="默认单镜时长（秒）；缺省不写入，由视频模型能力决定；广告/短片项目不可用"
    )
    target_duration: int | None = Field(default=None, gt=0, description="成片目标时长（秒）；仅广告/短片项目可用")
    brief: str | None = Field(default=None, description="创作简报（卖点、受众等）；仅广告/短片项目可用")
    narration_delivery: NarrationDelivery = Field(
        default=POST_PRODUCTION,
        description=(
            "旁白交付方式：post_production 后期配音（画外音文字随字幕交付，创作者自行配音）、"
            "use_tts 由 ArcReel 生成 TTS 旁白配音；创建后用户可在项目设置里修改"
        ),
    )
    audio_backend: str | SkipJsonSchema[None] = Field(
        default=None,
        description="TTS 模型，形如 provider/model；省略配音三项时整组跟随全局",
    )
    narration_voice: str | SkipJsonSchema[None] = Field(
        default=None, description="旁白音色 id；选择模型后可指定音色，省略取该模型首个建议音色"
    )
    narration_speed: float | None = Field(
        default=None,
        description="配音语速倍率（正数）；项目覆盖中省略或传 null 表示使用供应商默认语速",
    )

    @model_validator(mode="after")
    def validate_mode_fields(self) -> CreateProjectToolRequest:
        if self.content_mode == "ad":
            if self.default_duration is not None:
                raise ValueError("广告/短片项目不持有 default_duration")
            if self.grid_storyboard:
                raise ValueError("广告/短片项目不支持宫格分镜")
        elif self.target_duration is not None or self.brief is not None:
            raise ValueError("target_duration 与 brief 仅广告/短片项目可用")
        return self


class UploadSourceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str = Field(description="带 .txt 或 .md 扩展名的纯文件名（不含目录、不以点开头）")
    content: str = Field(description="源文件的文本内容")
    on_conflict: OnConflict = Field(
        default="fail",
        description="source/ 下已有同名文件时的处理：fail 拒绝、replace 覆盖、rename 自动改名后写入；role=episode 时不适用",
    )
    role: Literal["whole_source", "episode"] = Field(
        default="whole_source",
        description=(
            "whole_source：登记为整本源文的文件，接在文件清单末尾，供分集规划切分；"
            "episode：登记为一集自带原文的集，接在播出顺序末尾，分配新集 ID，逐集直接做脚本规划"
        ),
    )
    source_kind: SourceKind | None = Field(
        default=None,
        description=(
            "源文件类型，只对剧情演绎项目生效，其他创作类型忽略：novel 小说（缺省），由 AI 改编；"
            "screenplay 用户写好的成品剧本，分集、台词与画外音照用作者原文。替换已登记的同名整本源文文件时保留它原有的类型"
        ),
    )
    revision: str | SkipJsonSchema[None] = Field(
        default=None,
        description=(
            "on_conflict=replace 覆盖已登记的整本源文文件、波及切出集时，上一次调用返回的受影响集清单的 revision；"
            "用户确认清单后原样带回才写入"
        ),
    )


class SourceReplacement(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    old_text: str = Field(min_length=1, description="要替换的原文片段，须在当前原文里恰好出现一次，逐字匹配")
    new_text: str = Field(description="替换成的文字；空串表示删掉这个片段")


class EditSourceTextRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str | SkipJsonSchema[None] = Field(
        default=None,
        description="要修改的整本源文文件名（source/ 下已登记的纯文件名，如 novel.txt）；与 episode_id 二选一",
    )
    episode_id: int | SkipJsonSchema[None] = Field(
        default=None,
        gt=0,
        description="要修改原文的集 ID，只接受自带原文或无原文的集；切出集的原文要改整本源文的文件。与 filename 二选一",
    )
    replacements: list[SourceReplacement] | SkipJsonSchema[None] = Field(
        default=None,
        min_length=1,
        description="按片段修改：依次在当前原文里替换；与 text 二选一",
    )
    text: str | SkipJsonSchema[None] = Field(default=None, description="整段改写后的完整原文；与 replacements 二选一")
    revision: str | SkipJsonSchema[None] = Field(
        default=None,
        description="修改整本源文的文件、波及切出集时，上一次调用返回的受影响集清单的 revision；用户确认清单后原样带回才写入",
    )

    @model_validator(mode="after")
    def _one_target_one_change(self) -> EditSourceTextRequest:
        if (self.filename is None) == (self.episode_id is None):
            raise ValueError("filename 与 episode_id 须且只能给一个")
        if (self.replacements is None) == (self.text is None):
            raise ValueError("replacements 与 text 须且只能给一个")
        return self


class SourceChangeResult(BaseModel):
    message: str
    confirmation_required: bool
    impact: dict[str, list[int]] | None = None
    revision: str | None = None


def _zh(key: str, **kwargs: Any) -> str:
    return i18n_message(key, "zh", **kwargs)


def _source_change_problem(exc: SourceFileChangeError) -> ToolProblem:
    return ToolProblem(exc.code, f"❌ {_zh(f'source_file_change_{exc.code}')}")


async def _run_source_file_change(
    scope: ProjectScope,
    services: Services,
    revision: str | None,
    command: Callable[[bool], SourceFileChangeOutcome],
) -> SourceFileChangeOutcome | ToolProblem:
    if revision is not None:
        preview = await run_sync_transaction(command, True)
        if preview.revision == revision:
            for episode in (*preview.impact.retired, *preview.impact.removed):
                if await episode_has_active_tasks(services.queue, scope.project_name, episode):
                    return ToolProblem(
                        "source_file_change_tasks_active", f"❌ {_zh('source_file_change_tasks_active')}"
                    )
    return await run_sync_transaction(command, False)


def _source_change_result(
    outcome: SourceFileChangeOutcome, project_before: Mapping[str, Any], rel: str
) -> SourceChangeResult:
    impact = outcome.impact.to_dict()
    text = render_source_file_impact_text(impact, project_before, _zh)
    if not outcome.applied:
        message = (
            f"⚠️ 改动 {rel} 会波及以下集，尚未写入：\n{text}\n"
            f'请把清单如实告知用户；用户确认后带 revision="{outcome.revision}" 原样重新调用。'
        )
        return SourceChangeResult(message=message, confirmation_required=True, impact=impact, revision=outcome.revision)
    message = f"✅ 已写入 {rel}。" + (f"\n分集账本已随之更新：\n{text}" if text else "")
    return SourceChangeResult(message=message, confirmation_required=False, impact=impact, revision=outcome.revision)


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
    _caller: CallerContext,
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
                provided=frozenset(value.model_fields_set & {"audio_backend", "narration_voice", "narration_speed"}),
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
                    "grid_storyboard": value.grid_storyboard,
                },
                target_duration=value.target_duration,
                brief=value.brief,
                narration=narration,
            )
        return {"name": name, "project": project}

    try:
        return ToolOutcome(value=await run_sync_transaction(_create))
    except FileExistsError as exc:
        return ToolOutcome(problem=ToolProblem("project_exists", str(exc)))
    except ValueError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=ToolProblem("internal_error", f"create_project 失败: {exc}"))


async def upload_source(
    request: ToolRequest[UploadSourceRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[dict[str, Any]]:
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    value = request.value

    def _validate() -> None:
        if Path(value.filename).name != value.filename or "\\" in value.filename or value.filename.startswith("."):
            raise ValueError("filename 必须是不含路径的非隐藏文件名")
        suffix = Path(value.filename).suffix.lower()
        if suffix not in {".txt", ".md"}:
            raise UnsupportedFormatError(ext=suffix)
        if not services.projects.project_exists(scope.project_name):
            raise FileNotFoundError(f"项目 '{scope.project_name}' 缺少 project.json")
        if value.role == "whole_source":
            normalized_name = f"{Path(value.filename).stem}.txt"
            if is_derived_episode_name(normalized_name):
                raise ValueError(
                    f"文件名 {value.filename} 与集文件 episode_N.txt 同名，整本源文的文件须改名后上传；"
                    "逐集原文用 role=episode 上传"
                )
            if not is_whole_source_file_path(f"source/{normalized_name}"):
                raise ValueError(
                    f"文件名 {value.filename} 不能作为整本源文登记（不能以 '.' 或 '_' 开头），请改名后重新上传"
                )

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
                source_path.unlink(missing_ok=True)  # hard-delete: temp -- Agent 上传源文件的临时文件

    def _upload_episode() -> dict[str, Any]:
        _validate()
        with _temporary_source() as source_path:
            extracted = SourceLoader.extract(source_path, original_filename=value.filename)
            project_dir = services.projects.get_project_path(scope.project_name)
            with services.projects.locked_source_registration(scope.project_name) as (_dir, project, undo):
                episode = add_own_source_episode(
                    project_dir, project, extracted.text, undo=undo, source_kind=value.source_kind
                )
                described = describe_episode_for_agent(project, episode)
        return {
            "episode_id": episode,
            "episode": described,
            "path": episode_source_relpath(episode),
            "original_filename": value.filename,
            "used_encoding": extracted.used_encoding,
            "chapter_count": extracted.chapter_count,
        }

    def _insert_whole_source(_dry_run: bool) -> tuple[SourceFileChangeOutcome, Any]:
        _validate()
        loaded: dict[str, Any] = {}
        with _temporary_source() as source_path:

            def _write(source_dir: Path, undo: contextlib.ExitStack) -> str:
                if value.on_conflict == "replace":
                    trash_source_file(source_dir.parent, f"source/{Path(value.filename).stem}.txt", undo)
                result = SourceLoader.load(
                    source_path, source_dir, original_filename=value.filename, on_conflict=value.on_conflict
                )
                # hard-delete: rollback -- 源文件写入失败时撤销本次写入
                undo.callback(result.normalized_path.unlink, missing_ok=True)
                if result.raw_path is not None:
                    # hard-delete: rollback -- 源文件写入失败时撤销本次写入
                    undo.callback(result.raw_path.unlink, missing_ok=True)
                loaded["result"] = result
                return f"source/{result.normalized_path.name}"

            outcome, _rel = insert_whole_source_file(
                services.projects, scope.project_name, _write, index=None, source_kind=value.source_kind
            )
        return outcome, loaded.get("result")

    def _replacement_text() -> str:
        _validate()
        with _temporary_source() as source_path:
            return SourceLoader.extract(source_path, original_filename=value.filename).text

    try:
        if value.role == "episode":
            return ToolOutcome(value={**await run_sync_transaction(_upload_episode), "confirmation_required": False})
        normalized_name = f"{Path(value.filename).stem}.txt"
        rel = f"source/{normalized_name}"
        project_before = await asyncio.to_thread(services.projects.load_project, scope.project_name)
        if value.on_conflict == "replace" and rel in whole_source_files(project_before):
            text = await asyncio.to_thread(_replacement_text)
            changed = await _run_source_file_change(
                scope,
                services,
                value.revision,
                lambda dry_run: replace_whole_source_file(
                    services.projects,
                    scope.project_name,
                    normalized_name,
                    text,
                    source_kind=value.source_kind,
                    revision=value.revision,
                    dry_run=dry_run,
                ),
            )
            if isinstance(changed, ToolProblem):
                return ToolOutcome(problem=changed)
            result = _source_change_result(changed, project_before, rel)
            return ToolOutcome(value={**result.model_dump(), "filename": normalized_name, "path": rel})
        _outcome, loaded = await run_sync_transaction(_insert_whole_source, False)
        return ToolOutcome(
            value={
                "confirmation_required": False,
                "filename": loaded.normalized_path.name,
                "path": f"source/{loaded.normalized_path.name}",
                "original_filename": loaded.original_filename,
                "original_kept": loaded.raw_path is not None,
                "used_encoding": loaded.used_encoding,
                "chapter_count": loaded.chapter_count,
            }
        )
    except FileNotFoundError as exc:
        return ToolOutcome(problem=ToolProblem("project_not_found", str(exc)))
    except SourceFileChangeError as exc:
        return ToolOutcome(problem=_source_change_problem(exc))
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
        return ToolOutcome(problem=ToolProblem("internal_error", f"upload_source 失败: {exc}"))


def _apply_replacements(current: str, replacements: Sequence[SourceReplacement]) -> str:
    text = current
    for item in replacements:
        count = text.count(item.old_text)
        if count != 1:
            where = "没有找到" if count == 0 else f"出现了 {count} 次"
            raise ValueError(f"片段「{item.old_text}」在当前原文里{where}，须恰好出现一次；请带上更多上下文")
        text = text.replace(item.old_text, item.new_text, 1)
    return text


async def edit_source_text(
    request: ToolRequest[EditSourceTextRequest],
    scope: ProjectScope,
    _caller: CallerContext,
    services: Services,
) -> ToolOutcome[SourceChangeResult]:
    if problem := await migration_gate(scope, services):
        return ToolOutcome(problem=problem)
    value = request.value
    project_dir = await asyncio.to_thread(services.projects.get_project_path, scope.project_name)

    def _new_text(path: Path) -> str:
        if value.text is not None:
            return value.text
        try:
            current = normalize_source_text(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError(f"读不到当前原文：{exc}") from exc
        return _apply_replacements(current, value.replacements or ())

    try:
        project_before = await asyncio.to_thread(services.projects.load_project, scope.project_name)
        if value.episode_id is not None:
            episode = value.episode_id
            path = episode_source_path(project_dir, episode)
            text = await asyncio.to_thread(_new_text, path)
            await run_sync_transaction(set_episode_source_text, services.projects, scope.project_name, episode, text)
            name = describe_episode_for_agent(project_before, episode)
            return ToolOutcome(
                value=SourceChangeResult(
                    message=f"✅ 已写入 {name} 的原文 {episode_source_relpath(episode)}。", confirmation_required=False
                )
            )
        filename = value.filename or ""
        if Path(filename).name != filename or "\\" in filename:
            raise ValueError("filename 必须是 source/ 下的纯文件名")
        rel = f"source/{filename}"
        if rel not in whole_source_files(project_before):
            raise SourceFileChangeError("source_file_not_found", f"整本源文里没有这个文件：{filename}")
        text = await asyncio.to_thread(_new_text, project_dir / rel)
        changed = await _run_source_file_change(
            scope,
            services,
            value.revision,
            lambda dry_run: edit_whole_source_file(
                services.projects, scope.project_name, filename, text, revision=value.revision, dry_run=dry_run
            ),
        )
        if isinstance(changed, ToolProblem):
            return ToolOutcome(problem=changed)
        return ToolOutcome(value=_source_change_result(changed, project_before, rel))
    except FileNotFoundError as exc:
        return ToolOutcome(problem=ToolProblem("project_not_found", str(exc)))
    except SourceFileChangeError as exc:
        return ToolOutcome(problem=_source_change_problem(exc))
    except EpisodeSourceError as exc:
        return ToolOutcome(problem=ToolProblem(exc.code, f"❌ 修改集原文失败：{exc}"))
    except ValueError as exc:
        return ToolOutcome(problem=ToolProblem("invalid_request", str(exc)))
    except Exception as exc:
        return ToolOutcome(problem=unexpected_problem("edit_source_text", exc))


__all__ = [
    "NARRATION_CONFIG_PROBLEMS",
    "CreateProjectToolRequest",
    "EditSourceTextRequest",
    "SourceChangeResult",
    "SourceReplacement",
    "UploadSourceRequest",
    "create_project",
    "edit_source_text",
    "list_projects",
    "upload_source",
]
