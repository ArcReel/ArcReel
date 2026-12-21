"""项目目录、元数据持久化、不可重入文件锁所有权与运行期容器。"""

import asyncio
import errno
import json
import logging
import os
import posixpath
import re
import secrets
import shutil
import threading
import time
import unicodedata
import weakref
from collections.abc import AsyncGenerator, Callable, Generator, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, ExitStack, asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, ClassVar, Literal, Self

import portalocker
from pydantic import BaseModel, Field, model_validator

from lib.agent.profile_manifest import ContentMode
from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.episode.episode_ids import raise_episode_id_high_water
from lib.episode.episode_paths import episode_script_relpath, episode_source_relpath
from lib.episode.episode_sources import (
    SOURCE_ORIGIN_FIELD,
    SOURCE_REMAINING_KEY,
    WHOLE_SOURCE_FILES_KEY,
    SourceOrigin,
    episode_source_origin,
    record_source_remaining,
    source_planning_inputs,
    whole_source_files,
)
from lib.episode.episode_target_duration import (
    EPISODE_TARGET_DURATION_FIELD,
    MAX_EPISODE_TARGET_DURATION,
    MIN_EPISODE_TARGET_DURATION,
    is_valid_episode_target_duration,
)
from lib.episode.source_kinds import project_overview_source_kind
from lib.infra.app_data_dir import get_app_data_dir_store
from lib.infra.async_thread import run_sync_transaction
from lib.infra.data_root_layout import PROJECT_FILENAME, PROJECT_NAME_PATTERN, DataRootLayout, list_project_dirs
from lib.infra.json_io import atomic_write_bytes, atomic_write_json
from lib.infra.path_safety import PathTraversalError, safe_join
from lib.infra.project_write_journal import history_recovery_required
from lib.infra.runtime_context import bind_runtime_containers, get_runtime_container, set_runtime_container
from lib.infra.schema_guards import is_int, is_str
from lib.project.agent_profile_sync import AgentProfileSync
from lib.project.asset_types import ensure_project_asset_namespace
from lib.project.project_change_hints import emit_project_change_hint
from lib.project.project_migration_failure import assert_project_dir_schema_compatible
from lib.project.project_schema import (
    CURRENT_PROJECT_SCHEMA_VERSION,
    STORYBOARD_BASIS_VERSION,
    parse_project_schema_version,
    project_dir_has_supported_schema,
)
from lib.project.source_language import project_source_language
from lib.project.task_project_claim import ensure_task_project_claim
from lib.speech.narration_config import (
    NARRATION_CONFIG_FIELDS,
    NARRATION_DELIVERY_FIELD,
    POST_PRODUCTION,
    validate_project_narration_config,
)

if TYPE_CHECKING:
    from lib.project.project_manager import ProjectManager

logger = logging.getLogger(__name__)

PROJECT_SLUG_SANITIZER = re.compile(r"[^a-zA-Z0-9]+")

VALID_GENERATION_MODES: frozenset[str] = frozenset({"storyboard", "reference_video"})
_DEFAULT_GENERATION_MODE = "storyboard"


class EmptySourceError(ValueError):
    """source 目录为空，无法生成概述；与「无可用文本供应商」等配置错误区分，避免路由层误判用户操作。"""


class OverviewInputsChangedError(RuntimeError):
    """首次生成故事设定期间，模型所用的项目输入已改变。"""


class ProjectOverview(BaseModel):
    """项目概述数据模型，用于 Gemini Structured Outputs"""

    synopsis: str = Field(description="故事梗概，200-300字，概括主线剧情")
    genre: str = Field(description="题材类型，如：古装宫斗、现代悬疑、玄幻修仙")
    theme: str = Field(description="核心主题，如：复仇与救赎、成长与蜕变")
    world_setting: str = Field(description="时代背景和世界观设定，100-200字")
    language: Literal["zh", "en", "vi", "ru"] = Field(description="源文的语言代码")

    @model_validator(mode="after")
    def _require_story_content(self) -> Self:
        if not any(
            str(getattr(self, field) or "").strip() for field in ("synopsis", "genre", "theme", "world_setting")
        ):
            raise ValueError("故事设定字段不能全部为空")
        return self


@contextmanager
def project_names_lock(layout: DataRootLayout) -> Generator[None]:
    """串行化同一数据根中新建与恢复的目录占名操作。"""
    path = layout.project_names_lock_path
    path.parent.mkdir(parents=True, exist_ok=True)
    with portalocker.Lock(path, flags=portalocker.LOCK_EX):
        yield


class ProjectStore(AgentProfileSync):
    """项目目录布局、project.json 元数据读写与不可重入文件锁所有权。"""

    SUBDIRS: ClassVar[list[str]] = [
        "source",
        "scripts",
        "drafts",
        "characters",
        "scenes",
        "props",
        "products",
        "storyboards",
        "videos",
        "audio",
        "subtitles",
        "presentations",
        "thumbnails",
        "output",
        "materials",
        "grids",
    ]

    PROJECT_FILE = PROJECT_FILENAME

    @staticmethod
    def normalize_project_name(name: str) -> str:
        """Validate and normalize a project identifier."""
        normalized = str(name).strip()
        if not normalized:
            raise ValueError("项目标识不能为空")
        if not PROJECT_NAME_PATTERN.fullmatch(normalized):
            raise ValueError("项目标识仅允许英文字母、数字和中划线")
        return normalized

    @staticmethod
    def _slugify_project_title(title: str) -> str:
        """Build a filesystem-safe slug prefix from the project title.

        CJK 标题经 NFKD + ascii ignore 后会丢光汉字;若结果不包含任何字母
        （纯空 / 仅夹在标题里的孤立数字,如「第1集」→ "1"),退化为中性
        前缀 ``proj``,避免产生 ``1-<hex>`` 这种看似有意义实则误导的 slug。

        注意 truncate 必须在 letter 校验之前:像 ``"1-2345...23abc"``(>24 字符,
        字母在尾部) 截前 24 后会只剩数字,这种结果同样应塌成 ``proj``。
        """
        ascii_text = unicodedata.normalize("NFKD", str(title).strip()).encode("ascii", "ignore").decode("ascii")
        slug = PROJECT_SLUG_SANITIZER.sub("-", ascii_text).strip("-_").lower()[:24]
        if not slug or not any(c.isalpha() for c in slug):
            return "proj"
        return slug

    def generate_project_name(self, title: str | None = None) -> str:
        """Generate a unique internal project identifier."""
        prefix = self._slugify_project_title(title or "")
        while True:
            candidate = f"{prefix}-{secrets.token_hex(4)}"
            if not (self.projects_dir / candidate).exists():
                return candidate

    @classmethod
    def for_project_dir(cls, project_dir: str | Path) -> Self:
        """由一个项目目录构造其所在数据根的 ProjectManager（数据根经布局模块推导）。"""
        return cls(DataRootLayout.for_project_dir(Path(project_dir)).root)

    def __init__(
        self,
        data_root: str | Path,
        *,
        script_reader: Callable[[Path], dict] | None = None,
        script_writer: Callable[[Path, dict], None] | None = None,
        ensure_dir: bool = True,
    ):
        """
        初始化项目管理器

        Args:
            data_root: 数据根；项目目录等位置由数据根布局给出
            script_reader: 剧本 JSON 读取 seam；缺省时从文件系统读取。
            script_writer: 剧本 JSON 原子写入 seam；缺省时使用 atomic_write_json。
            ensure_dir: 是否在构造时立即创建 projects 目录；延迟按需构造的运行期容器传 False，避免事件循环阻塞。
        """
        self.layout = DataRootLayout(Path(data_root))
        self.data_root = self.layout.root
        self.projects_dir = self.layout.projects_dir
        if ensure_dir:
            self.projects_dir.mkdir(parents=True, exist_ok=True)
        self._script_reader = script_reader
        self._script_writer = script_writer
        self._overview_locks_guard = threading.Lock()
        self._overview_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
            weakref.WeakKeyDictionary()
        )

    def _overview_lock(self, project_name: str) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._overview_locks_guard:
            per_project = self._overview_locks.setdefault(loop, {})
            lock = per_project.get(project_name)
            if lock is None:
                lock = asyncio.Lock()
                per_project[project_name] = lock
            return lock

    def list_projects(self) -> list[str]:
        """列出所有项目（判定见 ``list_project_dirs``）。"""
        return [d.name for d in list_project_dirs(self.projects_dir)]

    def get_global_assets_root(self) -> Path:
        """返回全局资产根目录，并确保 character/scene/prop 子目录存在。"""
        root = self.layout.global_assets_dir
        root.mkdir(parents=True, exist_ok=True)
        for sub in ("character", "scene", "prop"):
            (root / sub).mkdir(exist_ok=True)
        return root

    def create_project(
        self,
        name: str,
        content_mode: ContentMode = "narration",
        *,
        publish: bool = True,
    ) -> Path:
        """
        创建新项目

        Args:
            name: 项目标识（全局唯一，用于 URL 和文件系统）
            content_mode: 创作类型（narration / drama），影响 profile 物化时选哪份变体
            publish: 是否立即写入最小 project.json；组合创建流程应在完整元数据就绪后再发布

        Returns:
            项目目录路径
        """
        with self.creating_project(name, content_mode, publish=publish) as project_dir:
            return project_dir

    @contextmanager
    def creating_project(
        self,
        name: str,
        content_mode: ContentMode = "narration",
        *,
        publish: bool = True,
    ) -> Generator[Path]:
        """持有项目名锁直到初始化及调用方的元数据发布完成。"""
        name = self.normalize_project_name(name)
        project_dir = self.projects_dir / name

        with project_names_lock(self.layout):
            self.projects_dir.mkdir(parents=True, exist_ok=True)
            try:
                project_dir.mkdir()
            except FileExistsError as exc:
                raise FileExistsError(f"项目 '{name}' 已存在") from exc

            try:
                for subdir in self.SUBDIRS:
                    (project_dir / subdir).mkdir(exist_ok=True)
                if publish:
                    atomic_write_json(
                        project_dir / self.PROJECT_FILE,
                        {
                            "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                            "content_mode": content_mode,
                        },
                    )
                self.sync_agent_profile(project_dir, content_mode=content_mode)
                yield project_dir
            except Exception:
                self.delete_project_directory(name)
                raise

    _DELETE_RETRYABLE_ERRNOS = (errno.ENOTEMPTY, errno.EACCES)

    def delete_project_directory(self, name: str) -> None:
        """硬删除项目目录，只用于撤销刚建出的项目；容忍并发扫描与删除操作竞态产生的临时性错误。

        创作者删除项目走已删除项目（``lib.project.deleted_projects``），不经这里。
        """
        project_dir = self.get_project_path(name)
        attempts = 5
        for attempt in range(attempts):
            try:
                shutil.rmtree(project_dir)
                return
            except FileNotFoundError:
                if not project_dir.exists():
                    return
                if attempt == attempts - 1:
                    raise
            except OSError as exc:
                if exc.errno not in self._DELETE_RETRYABLE_ERRNOS or attempt == attempts - 1:
                    raise
                time.sleep(0.05)

    def remove_project_directory_residue(self, name: str) -> None:
        """删除同名项目目录里只剩空目录的残余。

        项目删除后仍在执行的任务，可能经 ``mkdir(parents=True)`` 按旧名补建出空的子目录。目录下
        有 project.json 时不动，那是同名新建或导入的项目；只删空目录，任何文件都原样保留。
        """
        project_dir = safe_join(self.projects_dir, self.normalize_project_name(name))
        if (project_dir / self.PROJECT_FILE).exists():
            return
        for directory, _subdirs, _files in os.walk(project_dir, topdown=False):
            try:
                os.rmdir(directory)
            except OSError:
                continue

    def get_project_path(self, name: str) -> Path:
        """获取项目路径（含路径遍历防护）。

        在执行任务的上下文里，项目已在任务执行期间删除时抛 ``ProjectDeletedDuringTaskError``：
        同名目录此时可能已属于新建或导入的另一个项目。
        """
        name = self.normalize_project_name(name)
        ensure_task_project_claim(name)
        try:
            project_dir = safe_join(self.projects_dir, name)
        except PathTraversalError as exc:
            raise ValueError(f"非法项目名称: '{name}'") from exc
        if not project_dir.exists():
            raise FileNotFoundError(f"项目 '{name}' 不存在")
        if history_recovery_required(project_dir) and project_dir_has_supported_schema(project_dir):
            with project_metadata_lock(project_dir):
                pass
        return project_dir

    @staticmethod
    def _safe_subpath(base_dir: Path, filename: str) -> str:
        """校验 filename 拼接后不逃出 base_dir，返回规范化的绝对路径字符串。"""
        try:
            return str(safe_join(base_dir, filename))
        except PathTraversalError as exc:
            raise ValueError(f"非法文件名: '{filename}'") from exc

    def get_project_status(self, name: str) -> dict[str, Any]:
        """
        获取项目状态

        Returns:
            包含各阶段完成情况的字典
        """
        project_dir = self.get_project_path(name)

        status = {
            "name": name,
            "path": str(project_dir),
            "source_files": [],
            "scripts": [],
            "characters": [],
            "scenes": [],
            "props": [],
            "products": [],
            "storyboards": [],
            "videos": [],
            "outputs": [],
            "current_stage": "empty",
        }

        for subdir in self.SUBDIRS:
            subdir_path = project_dir / subdir
            if subdir_path.exists():
                files = list(subdir_path.glob("*"))
                if subdir == "source":
                    status["source_files"] = [f.name for f in files if f.is_file()]
                elif subdir == "scripts":
                    status["scripts"] = [f.name for f in files if f.suffix == ".json"]
                elif subdir == "characters":
                    status["characters"] = [f.name for f in files if f.suffix in [".png", ".jpg", ".jpeg"]]
                elif subdir == "scenes":
                    status["scenes"] = [f.name for f in files if f.suffix in [".png", ".jpg", ".jpeg"]]
                elif subdir == "props":
                    status["props"] = [f.name for f in files if f.suffix in [".png", ".jpg", ".jpeg"]]
                elif subdir == "products":
                    status["products"] = [f.name for f in files if f.suffix in [".png", ".jpg", ".jpeg"]]
                elif subdir == "storyboards":
                    status["storyboards"] = [f.name for f in files if f.suffix in [".png", ".jpg", ".jpeg"]]
                elif subdir == "videos":
                    status["videos"] = [f.name for f in files if f.suffix in [".mp4", ".webm"]]
                elif subdir == "output":
                    status["outputs"] = [f.name for f in files if f.suffix in [".mp4", ".webm"]]

        if status["outputs"]:
            status["current_stage"] = "completed"
        elif status["videos"]:
            status["current_stage"] = "videos_generated"
        elif status["storyboards"]:
            status["current_stage"] = "storyboards_generated"
        elif status["characters"]:
            status["current_stage"] = "characters_generated"
        elif status["scripts"]:
            status["current_stage"] = "script_created"
        elif status["source_files"]:
            status["current_stage"] = "source_ready"
        else:
            status["current_stage"] = "empty"

        return status

    @staticmethod
    def normalize_script_filename(script_filename: str) -> str:
        """剥离 `scripts/` 前缀并折叠 `./` 片段，归一到与 `_script_lock`/`_safe_subpath` 一致的身份。

        `episode_1.json`、`scripts/episode_1.json`、`./episode_1.json`、`./scripts/episode_1.json`
        是指向同一剧本的合法别名——`_safe_subpath` 底层按真实路径解析，均共享同一把文件锁；调用方
        需要跨调用比较或做 key（如按剧本分组的并发标记）时应先过这里，避免几种写法各自生成一份
        身份、互相看不见对方。须先折叠路径片段再剥前缀——顺序反过来的话，`./scripts/x.json` 先剥
        前缀不命中（前缀前面还有 `./`），折叠后才变回 `scripts/x.json`，会被 `load_script`/
        `_script_lock` 当成不含前缀的裸文件名再次拼接 `scripts/` 目录，产生 `scripts/scripts/x.json`
        双重前缀。保留 `..` 片段原样交给 `_safe_subpath` 拒绝，这里不做越界判断。
        """
        normalized = posixpath.normpath(script_filename).removeprefix("scripts/")
        return "" if normalized == "." else normalized

    @contextmanager
    def locked_project_snapshot(self, project_name: str):
        """Yield current project metadata under its canonical write lock."""

        with self._project_lock(project_name):
            project = self._read_project_raw_unlocked(project_name)
            yield project

    def _read_project_raw_unlocked(self, project_name: str) -> dict:
        """裸读 project.json（不取锁、不迁移）。仅供已持 `_project_lock` 的复核调用。"""
        project_file = self._get_project_file_path(project_name)
        with open(project_file, encoding="utf-8") as f:
            return json.load(f)

    def get_source_path(self, project_name: str, filename: str) -> Path:
        """获取源文件路径"""
        return self.get_project_path(project_name) / "source" / filename

    def get_storyboard_path(self, project_name: str, filename: str) -> Path:
        """获取分镜图片路径"""
        return self.get_project_path(project_name) / "storyboards" / filename

    def get_video_path(self, project_name: str, filename: str) -> Path:
        """获取视频路径"""
        return self.get_project_path(project_name) / "videos" / filename

    def get_output_path(self, project_name: str, filename: str) -> Path:
        """获取输出路径"""
        return self.get_project_path(project_name) / "output" / filename

    def _get_project_file_path(self, project_name: str) -> Path:
        """获取项目元数据文件路径"""
        return self.get_project_path(project_name) / self.PROJECT_FILE

    def project_exists(self, project_name: str) -> bool:
        """检查项目元数据文件是否存在"""
        try:
            return self._get_project_file_path(project_name).exists()
        except FileNotFoundError:
            return False

    def load_project(self, project_name: str) -> dict:
        """
        加载项目元数据：不取锁、不迁移、不写盘，返回 project.json 的内存快照

        Args:
            project_name: 项目名称

        Returns:
            项目元数据字典
        """
        project_file = self._get_project_file_path(project_name)

        if not project_file.exists():
            raise FileNotFoundError(f"项目元数据文件不存在: {project_file}")

        with open(project_file, encoding="utf-8") as f:
            return json.load(f)

    @contextmanager
    def _project_lock(self, project_name: str):
        """通过隐藏 lock file 获取项目文件的排他锁。

        使用独立的 .project.json.lock 而非数据文件本身，避免 os.replace
        更换 inode 后锁失效的问题。
        """
        project_file = self._get_project_file_path(project_name)
        assert_project_dir_schema_compatible(project_file.parent, allow_missing=True, project_name=project_name)
        with project_metadata_lock(project_file.parent):
            yield

    @contextmanager
    def locked_source_mutation(self, project_name: str) -> Generator[Path]:
        """Serialize source-file mutations with project transactions.

        Source writers must use this context so a source-file change and its matching
        project.json commit observe one immutable source snapshot.
        """
        project_path = self.get_project_path(project_name)
        with self._project_lock(project_name):
            source_dir = project_path / "source"
            if source_dir.is_symlink() or source_dir.is_junction():
                raise ValueError("source 目录不得是符号链接或 junction")
            source_dir.mkdir(parents=True, exist_ok=True)
            yield source_dir

    @contextmanager
    def locked_source_registration(self, project_name: str) -> Generator[tuple[Path, dict, ExitStack]]:
        """:meth:`locked_source_mutation` 的登记变体：源文文件与 project.json 的登记在同一把项目锁内改。

        产出 ``(source_dir, project, undo)``；块内就地修改 ``project``（整本源文清单、分集账本），块正常
        退出时先按盘上源文重记源文是否还有未规划的原文，``project`` 有变化时写回 ``project.json``。调用方
        每改一处盘上文件，就把它的撤销回调登记进 ``undo``；块内抛错或写回 ``project.json`` 失败时不写回，
        并在锁内按登记的逆序执行这些回调。
        """
        project_file = self._get_project_file_path(project_name)
        changed = False
        with self.locked_source_mutation(project_name) as source_dir:
            project = self._read_project_raw_unlocked(project_name)
            before = json.dumps(project, sort_keys=True, ensure_ascii=False)
            planning_before = source_planning_inputs(project)
            undo = ExitStack()
            try:
                yield source_dir, project, undo
                if planning_before != source_planning_inputs(project) or SOURCE_REMAINING_KEY not in project:
                    record_source_remaining(source_dir.parent, project)
                if json.dumps(project, sort_keys=True, ensure_ascii=False) != before:
                    self._apply_project_mutation_unlocked(project_name, project, lambda _project: None)
                    atomic_write_json(project_file, project)
                    changed = True
            except BaseException:
                try:
                    undo.close()
                except Exception:
                    logger.exception("撤销源文改动失败: %s", project_name)
                raise
            undo.pop_all()
        if changed:
            emit_project_change_hint(project_name, changed_paths=[self.PROJECT_FILE])

    def model_rename_lock(self) -> AbstractAsyncContextManager[None]:
        """串行化模型改名和现有项目移出，保证下次改名前能恢复所有待清理的项目日志。"""
        return self.async_file_lock(self.layout.runtime_dir / "model-rename")

    @asynccontextmanager
    async def async_file_lock(
        self,
        path: Path,
    ) -> AsyncGenerator[None]:
        """Cancellation-safe async counterpart of :meth:`file_lock`."""
        lock_path = path.parent / f".{path.name}.lock"

        handles: list[BinaryIO] = []

        def _open_lock_file() -> BinaryIO:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = lock_path.open("a+b")
            handles.append(handle)
            return handle

        try:
            handle = await run_sync_transaction(_open_lock_file)
        except BaseException:
            for opened in handles:
                opened.close()
            raise
        acquired = False
        try:
            while not acquired:
                try:
                    portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
                    acquired = True
                except portalocker.AlreadyLocked:
                    await asyncio.sleep(0.05)
            yield
        finally:
            try:
                if acquired:
                    portalocker.unlock(handle)
            finally:
                handle.close()

    @contextmanager
    def file_lock(self, path: Path, *, blocking: bool = True):
        """通过隐藏 lock file 获取任意文件的排他锁，公开供跨模块共享同一把互斥。

        lock 文件命名为 `.{basename}.lock`（以 `.` 开头），位于该文件所在目录，
        与 `_project_lock` / `_script_lock` 同一约定，自动被目录 glob 过滤排除。
        供同一份文件存在多个读-改-写入口
        且需要相互串行化时使用——各入口对同一 real path 取本锁即可互斥，不必
        知道彼此的存在。
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.parent / f".{path.name}.lock"
        if not blocking:
            with lock_path.open("a+b") as handle:
                portalocker.lock(handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
                try:
                    yield
                finally:
                    portalocker.unlock(handle)
            return
        lock_path.touch(exist_ok=True)
        with portalocker.Lock(lock_path, flags=portalocker.LOCK_EX):
            yield

    @contextmanager
    def _script_lock(self, project_name: str, script_filename: str):
        """通过隐藏 lock file 获取剧本文件的排他锁。

        **关键**：用 `_safe_subpath` 规范化 filename 再派生 lock key，避免
        `./episode_1.json` 与 `episode_1.json` 解析到同一个 real path 却拿到
        不同锁、从而绕过互斥的别名问题。
        """
        project_dir = self.get_project_path(project_name)
        assert_project_dir_schema_compatible(project_dir, allow_missing=True, project_name=project_name)
        scripts_dir = project_dir / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        script_filename = self.normalize_script_filename(script_filename)
        real = Path(self._safe_subpath(scripts_dir, script_filename))
        with self.file_lock(real):
            yield

    def save_project(self, project_name: str, project: dict) -> Path:
        """
        保存项目元数据

        Args:
            project_name: 项目名称
            project: 项目元数据字典

        Returns:
            保存的文件路径
        """
        project_file = self._get_project_file_path(project_name)
        assert_project_dir_schema_compatible(project_file.parent, allow_missing=True, project_name=project_name)

        self._migrate_legacy_resolution_on_save(project)
        self._touch_metadata(project)

        with self._project_lock(project_name):
            if self._requires_unique_asset_namespace(project):
                ensure_project_asset_namespace(project)
            atomic_write_json(project_file, project)

        emit_project_change_hint(
            project_name,
            changed_paths=[self.PROJECT_FILE],
        )

        return project_file

    def update_project(
        self,
        project_name: str,
        mutate_fn: Callable[[dict], None],
        *,
        on_commit: Callable[[Path], None] | None = None,
        formal_paths: Sequence[Path] | Callable[[], Sequence[Path]] = (),
    ) -> dict:
        """原子性地更新 project.json：加文件锁 → 读 → 修改 → 原子写回。

        避免并发任务（如同时生成多张角色图片）之间的 lost-update 竞态。
        返回写回后的项目元数据 dict，调用方无需再 load_project 一次。

        Args:
            project_name: 项目名称
            mutate_fn: 接收 project dict 并就地修改的回调函数

        Returns:
            写回后的项目元数据字典（与 load_project 返回结构一致）
        """
        project_file = self._get_project_file_path(project_name)

        with self._project_lock(project_name), ExitStack() as transaction:
            if on_commit is not None or formal_paths:
                paths = formal_paths() if callable(formal_paths) else formal_paths
                transaction.enter_context(formal_write_transaction(project_file, *paths))
            project = self.update_project_locked(project_name, mutate_fn)
            if on_commit is not None:
                on_commit(project_file)

        emit_project_change_hint(
            project_name,
            changed_paths=[self.PROJECT_FILE],
        )

        return project

    def update_project_locked(self, project_name: str, mutate_fn: Callable[[dict], None]) -> dict:
        """:meth:`update_project` 的锁内一步：调用方已持有项目锁（不可重入），如恢复流水线的落地规则。

        读、改、规整后原子写回并返回写回的项目元数据；不做失败回滚，也不发变更提示。
        """
        assert_project_dir_schema_compatible(
            self.get_project_path(project_name), allow_missing=True, project_name=project_name
        )
        project = self._read_project_raw_unlocked(project_name)
        self._apply_project_mutation_unlocked(project_name, project, mutate_fn)
        atomic_write_json(self._get_project_file_path(project_name), project)
        return project

    def _apply_project_mutation_unlocked(
        self, project_name: str, project: dict, mutate_fn: Callable[[dict], None]
    ) -> None:
        """Apply one mutation plus the canonical save-time normalizations.

        The caller owns the project lock and is responsible for the durable
        write. Keeping this sequence shared lets compound file transactions
        make their final existence decision and project mutation under one
        lock without re-entering :meth:`update_project`.
        """

        if self._requires_unique_asset_namespace(project):
            ensure_project_asset_namespace(project)
        raise_episode_id_high_water(project)
        planning_inputs = source_planning_inputs(project)
        mutate_fn(project)
        if source_planning_inputs(project) != planning_inputs:
            record_source_remaining(self.get_project_path(project_name), project)
        if self._requires_unique_asset_namespace(project):
            ensure_project_asset_namespace(project)
        self._migrate_legacy_resolution_on_save(project)
        self._touch_metadata(project)

    def update_project_with_file_copies(
        self,
        project_name: str,
        mutate_fn: Callable[[dict], None],
        copies: list[tuple[Path, Path]],
        *,
        on_commit: Callable[[Path], None] | None = None,
    ) -> dict:
        """在项目锁内把文件复制、project.json 与可选 sidecar hook 作为一个事务提交。"""

        return self._update_project_with_files(
            project_name,
            mutate_fn,
            copies=copies,
            on_commit=on_commit,
        )

    def _update_project_with_files(
        self,
        project_name: str,
        mutate_fn: Callable[[dict], None],
        *,
        copies: list[tuple[Path, Path]] | None = None,
        writes: list[tuple[bytes, Path]] | None = None,
        on_commit: Callable[[Path], None] | None = None,
    ) -> dict:
        """在项目锁内把文件变更与 project.json 写回作为一个可回滚事务提交。

        ``mutate_fn`` 可在锁内完成最终名称规划并向两个列表追加操作。回调抛错时不会安装
        任何文件；所有复制/字节写入先完成暂存，再逐个替换目标。安装或 JSON 写回失败时按
        相反顺序恢复，恢复失败仅记录日志并保留原始异常；提交成功后清理备份。全部目标必须
        互不重复，避免同一事务内操作顺序产生歧义。
        """
        project_file = self._get_project_file_path(project_name)
        copies = copies if copies is not None else []
        writes = writes if writes is not None else []

        token = secrets.token_hex(8)
        staged: list[tuple[Path, Path]] = []
        installed: list[tuple[Path, Path | None]] = []
        committed = False
        with self._project_lock(project_name), ExitStack() as transaction:
            if on_commit is not None:
                transaction.enter_context(formal_write_transaction(project_file))
            try:
                with open(project_file, encoding="utf-8") as f:
                    project = json.load(f)
                if self._requires_unique_asset_namespace(project):
                    ensure_project_asset_namespace(project)
                mutate_fn(project)
                if self._requires_unique_asset_namespace(project):
                    ensure_project_asset_namespace(project)
                self._migrate_legacy_resolution_on_save(project)
                self._touch_metadata(project)

                replacement_destinations = [destination for _source, destination in copies] + [
                    destination for _content, destination in writes
                ]
                if len(set(replacement_destinations)) != len(replacement_destinations):
                    raise ValueError("项目文件事务包含重复目标路径")
                for index, (source, destination) in enumerate(copies):
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    temporary = destination.with_name(f".{destination.name}.{token}-{index}.tmp")
                    shutil.copyfile(source, temporary)
                    staged.append((temporary, destination))
                for offset, (content, destination) in enumerate(writes, start=len(staged)):
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    temporary = destination.with_name(f".{destination.name}.{token}-{offset}.tmp")
                    atomic_write_bytes(temporary, content)
                    staged.append((temporary, destination))

                for index, (temporary, destination) in enumerate(staged):
                    backup: Path | None = None
                    if destination.exists() or destination.is_symlink():
                        backup = destination.with_name(f".{destination.name}.{token}-{index}.bak")
                        os.replace(destination, backup)
                    installed.append((destination, backup))
                    os.replace(temporary, destination)

                atomic_write_json(project_file, project)
                if on_commit is not None:
                    on_commit(project_file)
                committed = True
            except BaseException:
                for destination, backup in reversed(installed):
                    try:
                        if destination.exists() or destination.is_symlink():
                            destination.unlink()
                        if backup is not None:
                            os.replace(backup, destination)
                    except OSError:
                        logger.exception("恢复项目文件事务失败: %s", destination)
                raise
            finally:
                for temporary, _destination in staged:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        logger.warning("清理项目文件事务暂存失败: %s", temporary)
                if committed:
                    for _destination, backup in installed:
                        if backup is None:
                            continue
                        try:
                            backup.unlink(missing_ok=True)
                        except OSError:
                            logger.warning("清理项目文件事务备份失败: %s", backup)

        emit_project_change_hint(
            project_name,
            changed_paths=[self.PROJECT_FILE],
        )
        return project

    @staticmethod
    def _touch_metadata(project: dict) -> None:
        """每次写 project.json 前的收尾：刷新更新时间，并让历史最高号覆盖账本里的集 ID。"""
        raise_episode_id_high_water(project)
        now = datetime.now(UTC).isoformat()
        if "metadata" not in project:
            project["metadata"] = {"created_at": now, "updated_at": now}
        else:
            project["metadata"]["updated_at"] = now

    @staticmethod
    def _requires_unique_asset_namespace(project: dict) -> bool:
        """schema v6 起禁止普通业务写继续操作已损坏的资产名称空间。"""
        return parse_project_schema_version(project) >= 6

    @staticmethod
    def _migrate_legacy_resolution_on_save(project: dict) -> None:
        """若 project.model_settings 含 resolution，清除 video_model_settings 中命中的 legacy 条目。

        规则：对每个 new model_settings key（形如 "<provider>/<model>"），若其 resolution 已设置，
        则从 video_model_settings[<model>] 中移除 resolution 字段；如该条目变空则删除该 key；
        legacy dict 变空时整体删除 video_model_settings。
        """
        model_settings = project.get("model_settings") or {}
        legacy = project.get("video_model_settings") or {}
        if not model_settings or not legacy:
            return
        for composite_key, entry in model_settings.items():
            if "/" not in composite_key:
                continue
            _, model_id = composite_key.split("/", 1)
            if not entry.get("resolution"):
                continue
            legacy_entry = legacy.get(model_id)
            if not legacy_entry:
                continue
            legacy_entry.pop("resolution", None)
            if not legacy_entry:
                legacy.pop(model_id, None)
        if not legacy:
            project.pop("video_model_settings", None)

    AD_SINGLE_EPISODE: ClassVar[dict[str, str | int]] = {
        "episode": 1,
        "title": "",
        "script_file": episode_script_relpath(1),
        SOURCE_ORIGIN_FIELD: SourceOrigin.NONE.value,
    }

    AD_DEFAULT_TARGET_DURATION = 60

    def create_project_metadata(
        self,
        project_name: str,
        title: str | None = None,
        style: str | None = None,
        content_mode: str | None = "narration",
        aspect_ratio: str | None = "9:16",
        default_duration: int | None = None,
        episode_target_duration: int | None = None,
        style_template_id: str | None = None,
        extras: dict | None = None,
        target_duration: int | None = None,
        brief: str | None = None,
        narration: Mapping[str, object] | None = None,
    ) -> dict:
        """
        创建新的项目元数据文件

        `extras` 用于写入可选的模型/后端等字段（如 video_backend / image_provider_t2i /
        image_provider_i2i / text_backend_{script,overview,style}）。调用方负责剔除空值，
        本方法只按字面写入 extras 中已有的键——退役的单字段 image_backend 不在写入范围
        （解析链不读取、写边界已拒绝），调用方不应再传入。

        `target_duration` / `brief` 仅 content_mode=ad 可用；ad 项目不持有
        `default_duration` 与 `episode_target_duration`，且 episodes 恒为第 1 集单条。

        `episode_target_duration` 为单集目标时长（秒），取值区间见
        `lib.episode.episode_target_duration`；软偏好，用于折算分集目标体量，不做阻断。

        `narration` 是旁白交付配置字段（交付方式与可选的项目配音覆盖，见 `lib.speech.narration_config`）。
        """
        project_name = self.normalize_project_name(project_name)
        project_title = str(title).strip() if title is not None else ""
        resolved_mode = content_mode or "narration"

        if resolved_mode == "ad":
            if default_duration is not None:
                raise ValueError("广告/短片项目不持有 default_duration（分镜时长按 target_duration 预算逐个分镜规划）")
            if episode_target_duration is not None:
                raise ValueError("广告/短片项目不持有 episode_target_duration（整集体量按 target_duration 预算规划）")
            if target_duration is not None and not is_int(target_duration, minimum=1):
                raise ValueError(f"target_duration 必须为正整数秒，当前为 {target_duration!r}")
            if brief is not None and not is_str(brief):
                raise ValueError(f"brief 必须是字符串，当前为 {brief!r}")
        else:
            if target_duration is not None:
                raise ValueError("target_duration 仅广告/短片项目（content_mode=ad）可用")
            if brief is not None:
                raise ValueError("brief 仅广告/短片项目（content_mode=ad）可用")

        from lib.project.project_migrations import CURRENT_SCHEMA_VERSION

        project = {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "storyboard_basis_version": STORYBOARD_BASIS_VERSION,
            "title": project_title,
            "content_mode": resolved_mode,
            "aspect_ratio": aspect_ratio or "9:16",
            "style": style or "",
            "episodes": [],
            WHOLE_SOURCE_FILES_KEY: [],
            "characters": {},
            "scenes": {},
            "props": {},
            NARRATION_DELIVERY_FIELD: POST_PRODUCTION,
            "metadata": {
                "created_at": datetime.now(UTC).isoformat(),
                "updated_at": datetime.now(UTC).isoformat(),
            },
        }
        if narration is not None:
            unknown = set(narration) - set(NARRATION_CONFIG_FIELDS)
            if unknown:
                raise ValueError(f"narration 只接受旁白交付配置字段，收到: {sorted(unknown)}")
            project.update(narration)
            validate_project_narration_config(project)
        if resolved_mode == "ad":
            project["target_duration"] = (
                target_duration if target_duration is not None else self.AD_DEFAULT_TARGET_DURATION
            )
            project["episodes"] = [dict(self.AD_SINGLE_EPISODE)]
        if default_duration is not None:
            project["default_duration"] = default_duration
        if episode_target_duration is not None:
            if not is_valid_episode_target_duration(episode_target_duration):
                raise ValueError(
                    f"episode_target_duration 必须是 {MIN_EPISODE_TARGET_DURATION}–"
                    f"{MAX_EPISODE_TARGET_DURATION} 秒的整数，当前为 {episode_target_duration!r}"
                )
            project[EPISODE_TARGET_DURATION_FIELD] = episode_target_duration
        if style_template_id is not None:
            project["style_template_id"] = style_template_id
        if extras:
            if "image_backend" in extras:
                raise ValueError("image_backend 已废弃，请改用 image_provider_t2i / image_provider_i2i")
            reserved = set(project) | {
                "default_duration",
                EPISODE_TARGET_DURATION_FIELD,
                "style_template_id",
                "target_duration",
                "brief",
            }
            forbidden = reserved & set(extras)
            if forbidden:
                raise ValueError(f"extras 不允许覆盖核心字段: {sorted(forbidden)}")
            project.update(extras)

        generation_mode = project.setdefault("generation_mode", _DEFAULT_GENERATION_MODE)
        if not isinstance(generation_mode, str) or generation_mode not in VALID_GENERATION_MODES:
            raise ValueError(f"generation_mode 值无效: {generation_mode!r}，必须是 {sorted(VALID_GENERATION_MODES)}")
        from lib.artifacts.version_manager import VersionManager

        versions = VersionManager(self.get_project_path(project_name))
        if not versions.sqlite.is_enabled():
            versions.enable_sqlite_history()
        with ExitStack() as undo:
            if brief and brief.strip():
                from lib.episode.episode_source_commands import write_episode_source_file
                from lib.episode.source_kinds import DEFAULT_SOURCE_KIND
                from lib.episode.source_text import normalize_source_text

                write_episode_source_file(
                    self.get_project_path(project_name),
                    1,
                    normalize_source_text(brief),
                    archive_existing=True,
                    undo=undo,
                )
                project["episodes"][0].update(source_origin="own", source_kind=DEFAULT_SOURCE_KIND)
            self.save_project(project_name, project)
            undo.pop_all()
        return project

    def sync_project_status(self, project_name: str) -> dict:
        """
        [已废弃] 同步项目状态

        此方法已废弃。status、progress、item_count 等统计字段
        由项目摘要读时计算，不存储在 JSON 文件中。

        保留此方法仅为向后兼容，实际不执行任何写入操作。

        Args:
            project_name: 项目名称

        Returns:
            项目元数据（不含统计字段，统计字段由项目摘要注入）
        """
        import warnings

        warnings.warn(
            "sync_project_status() 已废弃。status 等统计字段现由项目摘要读时计算。",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.load_project(project_name)

    _LEGACY_ASSET_FIELDS = frozenset({"type", "importance"})

    def _read_source_files(self, project_name: str, project: dict, max_chars: int = 50000) -> str:
        """有分集原文时只读本集文件。切分前读已导入的整本，避免混入升级副本。"""
        from lib.script.source_loader.errors import SourceDecodeError

        project_dir = self.get_project_path(project_name)
        files = [
            episode_source_relpath(entry["episode"])
            for entry in project.get("episodes", [])
            if episode_source_origin(entry) is SourceOrigin.OWN
        ] or whole_source_files(project)
        contents = []
        total_chars = 0
        for rel in files:
            file_path = project_dir / rel
            if not file_path.is_file() or file_path.is_symlink():
                continue
            raw = file_path.read_bytes()
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SourceDecodeError(
                    filename=file_path.name,
                    tried_encodings=["utf-8"],
                ) from exc

            if not content.strip():
                continue
            remaining = max_chars - total_chars
            if remaining <= 0:
                break
            if len(content) > remaining:
                content = content[:remaining]
            contents.append(f"--- {file_path.name} ---\n{content}")
            total_chars += len(content)

        return "\n\n".join(contents)

    async def generate_overview(self, project_name: str) -> dict:
        return (await self.generate_overview_receipt(project_name))["overview"]

    async def generate_overview_receipt(self, project_name: str) -> dict:
        """生成故事设定，从同一份项目快照返回设定与更新时间。

        首次导入时优先保留已有设定。若尚无设定且模型输入已变化，
        抛出 OverviewInputsChangedError，不写入过期设定或推断语言。
        """
        from lib.backends.providers import CallPurpose
        from lib.backends.text_backends.base import TextGenerationRequest, TextTaskType
        from lib.backends.text_generator import TextGenerator
        from lib.prompts.prompt_builders_script import build_overview_prompt

        def has_story(project: dict) -> bool:
            story = project.get("overview") or {}
            return any(str(story.get(key) or "").strip() for key in ("synopsis", "genre", "theme", "world_setting"))

        def receipt(project: dict) -> dict:
            return {"overview": project["overview"], "updated_at": project["metadata"]["updated_at"]}

        def inputs(project: dict):
            return (
                self._read_source_files(project_name, project),
                project_overview_source_kind(project),
                project_source_language(project),
            )

        def snapshot():
            with self.locked_source_mutation(project_name):
                project = self.load_project(project_name)
                return project, None if has_story(project) else inputs(project)

        async with self._overview_lock(project_name):
            original, baseline = await asyncio.to_thread(snapshot)
            if baseline is None:
                return receipt(original)
            source_content, source_kind, target_language = baseline
            if not source_content:
                raise EmptySourceError("source 目录为空，无法生成概述")

            generator = await TextGenerator.create(
                TextTaskType.OVERVIEW, project_name, purpose=CallPurpose.PROJECT_OVERVIEW
            )

            prompt = build_overview_prompt(source_content, source_kind=source_kind, target_language=target_language)

            result = await generator.generate(
                TextGenerationRequest(
                    prompt=prompt,
                    response_schema=ProjectOverview,
                ),
                project_name=project_name,
            )
            response_text = result.text

            overview = ProjectOverview.model_validate_json(response_text)
            overview_dict = overview.model_dump()
            overview_dict["generated_at"] = datetime.now(UTC).isoformat()

            def _mutate(project: dict) -> None:
                if has_story(project):
                    return
                if inputs(project) != baseline:
                    raise OverviewInputsChangedError
                project["overview"] = overview_dict
                if target_language is None and project_source_language(project) is None:
                    project["source_language"] = overview_dict["language"]

            from lib.infra.async_thread import run_noninterruptible_sync

            saved = await run_noninterruptible_sync(self.update_project, project_name, _mutate)
            return receipt(saved)


def _default_project_manager_factory(data_root: Path) -> ProjectManager:
    from lib.project.project_manager import ProjectManager

    return ProjectManager(data_root, ensure_dir=False)


class ProjectManagerStore:
    """显式生命周期容器：按当前数据根懒构造并缓存 ProjectManager，可组合进 LibRuntimeScope。"""

    def __init__(
        self,
        manager: ProjectManager | None = None,
        *,
        factory: Callable[[Path], ProjectManager] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._fixed = manager
        self._factory = factory
        self._cached_root: Path | None = None
        self._cached_manager: ProjectManager | None = None

    def get(self) -> ProjectManager:
        with self._lock:
            if self._fixed is not None:
                return self._fixed
            root = get_app_data_dir_store().resolve(create=False)
            if self._cached_manager is not None and self._cached_root == root:
                return self._cached_manager
            factory = self._factory or _default_project_manager_factory
            manager = factory(root)
            self._cached_root = root
            self._cached_manager = manager
            return manager

    def clear(self) -> None:
        with self._lock:
            self._cached_root = None
            self._cached_manager = None


_PROJECT_MANAGER_STORE_SLOT = "project_manager_store"


def get_project_manager_store() -> ProjectManagerStore:
    """Return the active :class:`ProjectManagerStore` in the current execution context."""
    return get_runtime_container(_PROJECT_MANAGER_STORE_SLOT, ProjectManagerStore)


def set_project_manager_store(store: ProjectManagerStore) -> ProjectManagerStore:
    """Install *store* in the current runtime context and return the previous one."""
    return set_runtime_container(_PROJECT_MANAGER_STORE_SLOT, store, ProjectManagerStore)


@contextmanager
def bind_project_manager(
    target: ProjectManager | ProjectManagerStore | None = None,
) -> Generator[ProjectManagerStore]:
    """在当前执行上下文内绑定显式 ProjectManager 或 ProjectManagerStore，退出时恢复原绑定。"""
    if target is None:
        store = ProjectManagerStore()
    elif isinstance(target, ProjectManagerStore):
        store = target
    else:
        store = ProjectManagerStore(target)
    with bind_runtime_containers({_PROJECT_MANAGER_STORE_SLOT: store}):
        yield store


def get_project_manager() -> ProjectManager:
    """返回当前作用域活跃的 ProjectManager 实例。"""
    return get_project_manager_store().get()
