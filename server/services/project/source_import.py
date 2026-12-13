"""统一导入原文，首次导入后生成故事设定，生成失败不撤销原文。"""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from lib.backends.http_status_errors import TextWaitTimeout
from lib.backends.text_backends.base import TextOutputTruncatedError
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import NoAvailableProviderError
from lib.episode.episode_paths import episode_source_relpath
from lib.episode.episode_source_commands import (
    EpisodeSourceError,
    add_own_source_episode,
    claim_story,
    register_whole_source_file,
)
from lib.episode.episode_sources import (
    SOURCE_REMAINING_KEY,
    WHOLE_SOURCE_FILES_KEY,
    is_whole_source_file_path,
    whole_source_files,
)
from lib.episode.source_kinds import SourceKind
from lib.episode.source_trash import trash_source_file
from lib.generation.task_failure import failure_message_key
from lib.i18n import render_message
from lib.i18n.display_names import DisplayNames
from lib.project.project_manager import ProjectManager
from lib.project.project_store import OverviewInputsChangedError
from lib.script.source_loader import OnConflict, SourceLoader
from server.services.runtime import no_available_provider_problem, truncation_problem

logger = logging.getLogger(__name__)

SourceUploadRole = Literal["whole_source", "episode"]


def validate_source_filename(filename: str, role: SourceUploadRole) -> str:
    """先校验上传文件名，返回整本原文落盘时的规范文件名。"""
    if (
        not filename
        or "\x00" in filename
        or Path(filename).name != filename
        or "\\" in filename
        or filename.startswith(".")
    ):
        raise EpisodeSourceError("source_name_reserved", "文件名无效")
    normalized = f"{Path(filename).stem}.txt"
    if role == "whole_source" and not is_whole_source_file_path(f"source/{normalized}"):
        raise EpisodeSourceError("source_name_reserved", "请换一个文件名")
    return normalized


def _replacement_path(folder: Path, normalized: str, files: list[str]) -> str:
    """按文件系统实际身份沿用清单中的拼写，保证游标、原始上传件与清单指向同一份原文。"""
    rel = f"source/{normalized}"
    target = folder / normalized
    if target.is_file():
        for candidate in files:
            registered = folder.parent / candidate
            if candidate == rel or (registered.is_file() and target.samefile(registered)):
                return candidate
    return rel


def import_source(
    manager: ProjectManager,
    name: str,
    path: Path,
    filename: str,
    kind: SourceKind | None,
    on_conflict: OnConflict,
    role: SourceUploadRole,
) -> tuple[dict[str, Any], bool]:
    normalized = validate_source_filename(filename, role)
    if role == "episode":
        extracted = SourceLoader.extract(path, original_filename=filename)
        with manager.locked_source_registration(name) as (folder, project, undo):
            first = claim_story(project)
            episode = add_own_source_episode(folder.parent, project, extracted.text, undo=undo, source_kind=kind)
            rel = episode_source_relpath(episode)
            return {"episode": episode, "filename": Path(rel).name, "path": rel, "original_filename": filename}, first
    with manager.locked_source_registration(name) as (folder, project, undo):
        first = claim_story(project)
        if project.get("content_mode") == "ad":
            raise EpisodeSourceError("episode_manage_ad_episode_locked", "广告项目只有一集")
        load_filename = filename
        replaced = None
        if on_conflict == "replace":
            files = whole_source_files(project)
            replaced = _replacement_path(folder, normalized, files)
            cursor = project.get("split_position")
            if cursor and replaced in files and files.index(replaced) <= files.index(cursor["source_file"]):
                raise EpisodeSourceError("source_cut_conflict", "已切分的整本原文只供参考。")
            load_filename = f"{Path(replaced).stem}{Path(filename).suffix}"
            trash_source_file(folder.parent, replaced, undo)
            project.pop(SOURCE_REMAINING_KEY, None)
        result = SourceLoader.load(path, folder, original_filename=load_filename, on_conflict=on_conflict)
        # hard-delete: rollback -- 撤销本次写入，旧文件由回收站放回
        undo.callback(result.normalized_path.unlink, missing_ok=True)
        if result.raw_path is not None:
            # hard-delete: rollback -- 撤销原始上传件
            undo.callback(result.raw_path.unlink, missing_ok=True)
        rel = f"source/{result.normalized_path.name}"
        if not result.normalized_path.read_text(encoding="utf-8").strip():
            raise EpisodeSourceError("episode_source_empty", "原文不能为空")
        if replaced and replaced != rel:
            # 旧项目可能登记为 .TXT，加载器统一写成 .txt。原位修正，保留类型与切分顺序。
            for item in project[WHOLE_SOURCE_FILES_KEY]:
                if isinstance(item, dict) and item.get("source_file") == replaced:
                    item["source_file"] = rel
                    break
        register_whole_source_file(project, rel, source_kind=kind)
        return {
            "path": rel,
            "filename": result.normalized_path.name,
            "normalized": True,
            "original_kept": result.raw_path is not None,
            "original_filename": filename,
            "used_encoding": result.used_encoding,
            "chapter_count": result.chapter_count,
        }, first


async def generate_initial_overview(
    manager: ProjectManager, name: str, translate: Callable[..., str], names: DisplayNames | None = None
) -> dict[str, Any]:
    """原文已保存。Web 与工具只附上故事设定或本地化提示，不透出异常原文。"""
    params: dict[str, Any] = {}
    try:
        return {"overview": await manager.generate_overview(name, initial=True)}
    except OverviewInputsChangedError:
        key = "overview_inputs_changed"
    except (TextWaitTimeout, UnsupportedReasoningEffortError) as exc:
        key, params = exc.code, exc.params
    except ModelNotInCatalogError as exc:
        key, params = failure_message_key(exc.code, exc.params), exc.params
    except NoAvailableProviderError as exc:
        key = no_available_provider_problem(exc).code
    except TextOutputTruncatedError as exc:
        problem = truncation_problem(exc)
        key, params = problem.code, problem.params or {}
    except ValidationError:
        logger.exception("故事设定响应解析失败")
        key = "overview_ai_response_invalid"
    except Exception:
        logger.exception("导入原文后生成故事设定失败")
        key = "overview_generation_failed"

    message = render_message(key, params, translate, names) if names is not None else translate(key, **params)
    return {"overview": None, "overview_error": message}
