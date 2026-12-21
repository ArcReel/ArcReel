"""分集账本、剧本读写与锁内所有权传递。"""

import copy
import json
import logging
import re
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeGuard
from uuid import uuid4

from lib.artifacts.artifact_manifest import ArtifactBasisDescriptor
from lib.artifacts.formal_write import formal_write_transaction
from lib.config.model_setting_keys import PROJECT_MODEL_SETTING_KEYS
from lib.episode.episode_paths import episode_script_filename, episode_source_path
from lib.episode.episode_sources import SOURCE_ORIGIN_FIELD, SourceOrigin, episode_entry, episode_source_origin
from lib.episode.source_text import normalize_source_text
from lib.infra.content_digest import canonical_json_digest
from lib.infra.data_root_layout import PROJECT_NAME_PATTERN, is_project_dir
from lib.infra.json_io import atomic_write_bytes, atomic_write_json, load_json, load_json_or_none
from lib.infra.project_write_journal import active_journal
from lib.infra.validation_messages import default_translate
from lib.project.asset_types import ensure_project_asset_namespace, resolve_asset_key
from lib.project.project_change_hints import emit_project_change_hint
from lib.project.project_migration_failure import assert_project_dir_schema_compatible
from lib.project.project_store import ProjectStore
from lib.project.revision_store import RevisionStore
from lib.project.script_entry_cleanup import archive_script_overwrite, trash_entries
from lib.script.item_ids import (
    ItemIdIssuer,
    episode_item_id_high_water,
    max_item_number,
    raise_item_id_high_water,
)
from lib.script.reference_video.duration_migration import migrate_script_unit_durations
from lib.script.script_document import build_blank_script
from lib.script.script_editor import ScriptEditError, resolve_items
from lib.script.script_history import HistoryConflict, ScriptChange, record_script_change, script_revision
from lib.script.script_models import get_generated_assets
from lib.script.source_anchors import link_source, remap_source

logger = logging.getLogger(__name__)


class _Unset:
    """哨兵：区分「未传 before」（写盘统一入口自行读盘取改前）与「显式传 None」（无改前）。"""


_UNSET = _Unset()


class ModelReferenceUpdateError(Exception):
    def __init__(self, project_name: str) -> None:
        super().__init__(project_name)
        self.project_name = project_name


class ScriptWriteConflict(Exception):
    """A formal script changed after an optimistic-concurrency baseline was captured."""

    def __init__(self, *, expected: int | None, actual: int | None, current_content: dict[str, Any] | None):
        super().__init__(f"script changed: expected {expected}, actual {actual}")
        self.expected = expected
        self.actual = actual
        self.current_content = current_content


def find_episode(project: Mapping[str, Any], episode: int | None) -> dict[str, Any] | None:
    """返回 project.json ``episodes[]`` 中 ``episode == N`` 的条目，缺失则 None。

    ``episode`` 为 None（集号未知）时不匹配任何条目。
    """
    if episode is None:
        return None
    for ep in project.get("episodes") or []:
        if isinstance(ep, dict) and ep.get("episode") == episode:
            return ep
    return None


def resolve_episode_script_binding(
    project: Mapping[str, Any],
    episode: int,
    expected_script_file: str,
    *,
    require_indexed: bool = False,
) -> str | None:
    """Return the live binding when it still denotes the expected episode script.

    Legacy projects without an ``episodes`` index use the submitted script as
    their binding unless ``require_indexed`` is true. Indexed projects must
    retain a matching normalized binding; a missing episode or a concurrent
    rebind returns ``None``.
    """

    entry = find_episode(project, episode)
    current_binding = entry.get("script_file") if isinstance(entry, dict) else None
    if current_binding is None and not require_indexed and not (project.get("episodes") or []):
        return expected_script_file
    if isinstance(current_binding, str) and (
        ProjectStore.normalize_script_filename(current_binding)
        == ProjectStore.normalize_script_filename(expected_script_file)
    ):
        return current_binding
    return None


def is_episode_number(value: object) -> TypeGuard[int]:
    """这个值是不是一个集号。

    集号是正整数。project.json 与剧本 JSON 都可能是裸读进来的，没过结构校验：``True`` 既是
    ``int`` 又等于 ``1``，``0`` 与负数则不对应任何一集。按 ``isinstance`` 或只比大小都会让这些
    值一路冒充集号写进账本。集号的判据只此一处，读账本、写盘校验与集元数据同步共用。
    """

    return type(value) is int and value >= 1


def is_reference_video_project(project: Mapping[str, Any]) -> bool:
    """项目是否使用参考生视频。

    project.json 的 ``generation_mode`` 是该判定的唯一真相源：模式创建即定、之后不可变，
    整个项目按同一生成模式生成；广告/短片的剧本骨架也不携带剧本级 ``generation_mode`` 戳
    ，只看剧本判不出参考生视频。
    """
    return project.get("generation_mode") == "reference_video"


def _resolve_items_or_warn(script: dict, *, script_filename: str | None = None) -> list[Any]:
    """读取路径的脏数据降级：基于 `resolve_items` 判别三种剧本结构，
    脏数据（键存在但值非 list）下 log warning + 返回 []。

    与写入路径（`update_scene_asset` / `batch_update_scene_assets`）共用 `resolve_items` 判别
    保证三种剧本结构的读写判别一致，避免参考生视频静默落到 drama 兜底返回 []。
    写入侧应该 fail-loud（让 ScriptEditError 上冒，worker 显式失败，
    上层 API 5xx 告知数据损坏）；读取侧在脏数据下返回 [] 不阻塞 UI 渲染，但 warning 给运维
    可观测信号去人工修复，不让降级变隐形。
    """
    try:
        items, _id_field, _kind = resolve_items(script)
        return items
    except ScriptEditError as e:
        logger.warning(
            "剧本 %s 数据损坏（%s），读取降级为空列表——请人工修复",
            script_filename or "<unknown>",
            e,
        )
        return []


class EpisodeScriptReboundError(RuntimeError):
    """加锁前后 episode→script_file 绑定发生变化（并发 PATCH 改绑），调用方应重试。"""


class ProjectScriptStore(ProjectStore):
    """分集账本同步、剧本加锁读写与场景资产回写。"""

    def save_script(
        self,
        project_name: str,
        script: dict,
        filename: str,
        *,
        validate: bool = True,
        new_script_version: bool = False,
        artifact_basis: ArtifactBasisDescriptor | None = None,
        expected_revision: int | _Unset | None = _UNSET,
        project_update: Callable[[dict[str, Any]], None] | None = None,
    ) -> Path:
        """
        保存分镜剧本

        Args:
            project_name: 项目名称
            script: 剧本字典
            filename: 剧本文件名；只接受规范名 `episode_N.json`（可带 `scripts/` 前缀），
                其余文件名在写盘一致性校验处拒绝
            validate: 是否做「不更坏」结构校验（默认 True，fail-safe）。直连保存不持有
                改前剧本，由写盘统一入口按需读盘取改前（已存在则不更坏，全新保存则严格校验）。
            new_script_version: 按整份新剧本发号。已有正式文件时保存本次覆盖移除的文件。
            artifact_basis: 生成调用开始前冻结的剧本来源 basis；普通编辑不传，按提交时现值解析。
            expected_revision: 可选的正式剧本内容基线；在剧本锁内不匹配时拒绝写入。
            project_update: 与剧本、集索引同一写事务内对 project.json 的额外修改；仅带集号的剧本可用。

        Returns:
            保存的文件路径
        """
        filename = self.normalize_script_filename(filename)
        episode = script.get("episode")

        with self._script_lock(project_name, filename):
            project_path = self.get_project_path(project_name)
            script_path = Path(self._safe_subpath(project_path / "scripts", filename))
            before_script = self._load_script_or_none(script_path)
            if not isinstance(expected_revision, _Unset):
                actual_revision = script_revision(before_script) if before_script else None
                if actual_revision != expected_revision:
                    raise ScriptWriteConflict(
                        expected=expected_revision,
                        actual=actual_revision,
                        current_content=before_script,
                    )
            prepare_on_commit: Callable[[], Callable[[Path], None] | None] | None = None
            if type(episode) is int and episode > 0 and self.project_exists(project_name):
                from lib.artifacts.artifact_activation import prepare_episode_script_manifest_commit

                project_file = self._get_project_file_path(project_name)
                items, id_field, script_kind = resolve_items(script)
                previous_resource_ids: tuple[str, ...] = ()
                previous_kind = script_kind
                if before_script is not None:
                    try:
                        previous_items, previous_id_field, previous_kind = resolve_items(before_script)
                    except ScriptEditError:
                        pass
                    else:
                        previous_resource_ids = tuple(
                            resource_id
                            for item in previous_items
                            if isinstance(item, Mapping)
                            and isinstance((resource_id := item.get(previous_id_field)), str)
                            and resource_id
                        )

                def _prepare_manifest_commit() -> Callable[[Path], None] | None:
                    if new_script_version:
                        from lib.project.item_id_history import issue_landing_item_ids

                        issue_landing_item_ids(
                            self.get_project_path(project_name), self._read_project_raw_unlocked(project_name), script
                        )
                    resource_ids = tuple(
                        resource_id
                        for item in items
                        if isinstance(item, Mapping)
                        and isinstance((resource_id := item.get(id_field)), str)
                        and resource_id
                    )
                    remaining = set(resource_ids)
                    removed_ids = tuple(dict.fromkeys(rid for rid in previous_resource_ids if rid not in remaining))
                    manifest_commit = prepare_episode_script_manifest_commit(
                        project_path,
                        episode=episode,
                        artifact_path=f"scripts/{filename}",
                        resource_ids=resource_ids,
                        removed_resource_ids=removed_ids,
                        basis=artifact_basis,
                    )
                    before_files = {
                        rel: path.read_bytes()
                        for rel, path in ((f"scripts/{filename}", script_path), (self.PROJECT_FILE, project_file))
                        if path.is_file()
                    }

                    def _register_manifest(_script_path: Path) -> None:
                        if new_script_version and f"scripts/{filename}" in before_files:
                            archive_script_overwrite(
                                project_path, episode, filename, removed_ids, before_files, manifest_commit
                            )
                            return
                        trash_entries(
                            project_path,
                            episode=episode,
                            script_file=filename,
                            entries=dict.fromkeys(removed_ids, previous_kind),
                            before=before_files,
                            removed=previous_resource_ids,
                            then=manifest_commit,
                        )

                    return _register_manifest

                prepare_on_commit = _prepare_manifest_commit

            return self._commit_script_unlocked(
                project_name,
                script,
                filename,
                validate=validate,
                before=before_script,
                prepare_on_commit=prepare_on_commit,
                project_update=project_update,
            )

    def _commit_script_unlocked(
        self,
        project_name: str,
        script: dict,
        filename: str,
        *,
        validate: bool,
        before: dict | _Unset | None = _UNSET,
        on_commit: Callable[[Path], None] | None = None,
        prepare_on_commit: Callable[[], Callable[[Path], None] | None] | None = None,
        project_update: Callable[[dict[str, Any]], None] | None = None,
    ) -> Path:
        """Commit a script, its project index, and an optional sidecar hook together.

        The caller holds the canonical script lock.  An episode index, or a
        ``prepare_on_commit`` callback, also keeps the project lock through the
        formal write and hook so rollback cannot overwrite a concurrent project
        edit. The prepare callback runs only after that lock is held, so a
        schema-dependent sidecar plan cannot race with project activation.
        """

        if on_commit is not None and prepare_on_commit is not None:
            raise ValueError("on_commit and prepare_on_commit are mutually exclusive")

        scripts_dir = self.get_project_path(project_name) / "scripts"
        output_path = Path(self._safe_subpath(scripts_dir, filename))
        project_file = self._get_project_file_path(project_name)
        sync_project = project_file.is_file() and isinstance(script.get("episode"), int)
        lock_project = project_file.is_file() and (sync_project or prepare_on_commit is not None)
        if project_update is not None and not sync_project:
            raise ValueError("project_update requires an episode script of an existing project")

        if lock_project:
            with self._project_lock(project_name):
                prepared_on_commit = prepare_on_commit() if prepare_on_commit is not None else on_commit
                transaction_paths = (output_path, project_file) if sync_project else (output_path,)
                with formal_write_transaction(*transaction_paths):
                    output = self._write_script_unlocked(
                        project_name,
                        script,
                        filename,
                        sync_project=False,
                        validate=validate,
                        before=before,
                        emit_change=False,
                    )
                    if sync_project:
                        project = self._read_project_raw_unlocked(project_name)
                        if self._requires_unique_asset_namespace(project):
                            ensure_project_asset_namespace(project)
                        self._apply_episode_sync(project, script, filename)
                        if project_update is not None:
                            project_update(project)
                        self._migrate_legacy_resolution_on_save(project)
                        self._touch_metadata(project)
                        if self._requires_unique_asset_namespace(project):
                            ensure_project_asset_namespace(project)
                        atomic_write_json(project_file, project)
                    if prepared_on_commit is not None:
                        prepared_on_commit(output)
            changed_paths = [f"scripts/{output_path.name}", *([self.PROJECT_FILE] if sync_project else [])]
        else:
            prepared_on_commit = prepare_on_commit() if prepare_on_commit is not None else on_commit
            with formal_write_transaction(output_path):
                output = self._write_script_unlocked(
                    project_name,
                    script,
                    filename,
                    sync_project=False,
                    validate=validate,
                    before=before,
                    emit_change=False,
                )
                if prepared_on_commit is not None:
                    prepared_on_commit(output)
            changed_paths = [f"scripts/{output_path.name}"]

        emit_project_change_hint(project_name, changed_paths=changed_paths)
        return output

    def _write_script_unlocked(
        self,
        project_name: str,
        script: dict,
        filename: str,
        sync_project: bool = True,
        *,
        validate: bool = True,
        before: dict | _Unset | None = _UNSET,
        emit_change: bool = True,
        change: ScriptChange | None = None,
    ) -> Path:
        """剧本写盘主体：校验 + 更新元数据 + 原子写 + 同步 project.json。

        **不获取 `_script_lock`**——调用方必须已持有该锁（见 `save_script` / `locked_script`），
        否则会丧失并发保护。独立抽出是为了避免 `locked_script` 复用 `save_script` 时二次获取
        同一把 flock 造成同进程自死锁（与 `update_project` 内联 `atomic_write_json` 而不复用
        `save_project` 同理）。filename 须已去除 `scripts/` 前缀且非 None。

        `sync_project=False` 时跳过 `sync_episode_from_script`：该同步会经 `update_project`
        再次获取 `_project_lock`，故已持有项目锁的调用方（见 `locked_episode_script`）须传 False
        以免同进程自死锁。仅写脚本内容、不改 episode 元数据的场景跳过同步无副作用。

        `validate=True`（默认，fail-safe）时按「不更坏」语义做结构校验：仅当待写数据把一个
        原本合法的剧本改成非法时才 `raise ScriptStructureValidationError`，改前就已非法的旧
        剧本照常放行。读-改-写流程（`locked_script` 一族）已持有改前剧本，应作 `before` 传入
        以零额外读盘；直连保存不传 `before`，由本函数按需读盘取改前（无改前则按严格校验）。
        资产回写等只动 `generated_assets` 的热路径传 `validate=False` 整体豁免。
        """
        scripts_dir = self.get_project_path(project_name) / "scripts"
        real = self._safe_subpath(scripts_dir, filename)
        output_path = Path(real)

        before_script = self._load_script_or_none(output_path) if isinstance(before, _Unset) else before
        if validate:
            self._guard_no_worse(before_script, script)

        self.require_filename_episode_consistency(script, filename)

        now = datetime.now(UTC).isoformat()
        metadata = script.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
            script["metadata"] = metadata
        metadata.setdefault("created_at", now)
        metadata.setdefault("status", "draft")
        metadata["updated_at"] = now

        episode = script.get("episode")
        if validate and is_episode_number(episode):
            path = episode_source_path(scripts_dir.parent, episode)
            if not path.parent.is_symlink() and not path.is_symlink() and path.is_file():
                project = self._read_project_raw_unlocked(project_name)
                if episode_source_origin(episode_entry(project, episode) or {}) is SourceOrigin.OWN:
                    text = normalize_source_text(path.read_text(encoding="utf-8"))
                    digest = metadata["revision_source_digest"] = canonical_json_digest(text)
                    restored = change.restored_source_digests if change else {}
                    link_source(
                        script, text, before_script, stale_ids={i for i, old in restored.items() if old != digest}
                    )
        record_script_change(scripts_dir.parent, before_script, script, change)
        self._persist_script_json(output_path, script)

        if sync_project and self.project_exists(project_name) and isinstance(script.get("episode"), int):
            self.sync_episode_from_script(project_name, filename)

        if emit_change:
            emit_project_change_hint(
                project_name,
                changed_paths=[f"scripts/{output_path.name}"],
            )

        return output_path

    @contextmanager
    def locked_script(
        self,
        project_name: str,
        script_filename: str,
        *,
        validate: bool = True,
        on_commit: Callable[[Path], None] | None = None,
        prepare_on_commit: Callable[[dict], Callable[[Path], None] | None] | None = None,
    ):
        """在单一 `_script_lock` 内完成剧本的 load → mutate → save 读-改-写。

        yield 出剧本字典供调用方就地修改；正常退出时写回，with 体内抛异常（如目标 scene/unit
        未找到）则跳过写回、照常释放锁。与 `update_project` 对称，消除"读改写之间被并发写覆盖"
        的 lost-update 竞态。

        `validate=True`（默认）时在 yield 前快照「改前」剧本，写回走「不更坏」结构校验（零额外
        读盘）。只动 `generated_assets` 的资产回写热路径传 `validate=False` 整体豁免。
        ``prepare_on_commit`` 在项目锁内接收修改后的剧本，并返回正式写入后的同步 hook。
        """
        norm = self.normalize_script_filename(script_filename)
        with self._script_lock(project_name, norm):
            script, _migrated = self._read_script_unlocked(project_name, norm)
            before = copy.deepcopy(script)
            yield script
            self._commit_script_unlocked(
                project_name,
                script,
                norm,
                validate=validate,
                before=before,
                on_commit=on_commit,
                prepare_on_commit=(lambda: prepare_on_commit(script)) if prepare_on_commit is not None else None,
            )

    def script_lock(self, project_name: str, script_filename: str) -> AbstractContextManager[None]:
        """剧本的排他锁（不可重入），供要在项目锁之外先取剧本锁、再在锁内调用 :meth:`update_script_locked` 的调用方。"""
        return self._script_lock(project_name, script_filename)

    def update_script_locked(self, project_name: str, script_filename: str, mutate_fn: Callable[[dict], None]) -> dict:
        """调用方依次持剧本锁与项目锁（如恢复流水线的落地规则）：读-改-写剧本并同步集索引，返回写回的剧本。

        写回经「不更坏」结构校验；与 :meth:`update_project_locked` 一样不做失败回滚，也不发变更提示。
        """
        assert_project_dir_schema_compatible(
            self.get_project_path(project_name), allow_missing=True, project_name=project_name
        )
        norm = self.normalize_script_filename(script_filename)
        script, _migrated = self._read_script_unlocked(project_name, norm)
        before = copy.deepcopy(script)
        mutate_fn(script)
        self._write_script_unlocked(
            project_name, script, norm, sync_project=False, validate=True, before=before, emit_change=False
        )
        project = self._read_project_raw_unlocked(project_name)
        if isinstance(script.get("episode"), int):
            self._apply_episode_sync(project, script, norm)
        self._touch_metadata(project)
        atomic_write_json(self._get_project_file_path(project_name), project)
        return script

    @contextmanager
    def locked_project_script_snapshot(self, project_name: str, script_filename: str):
        """Yield a read-only project/script snapshot under the canonical write locks.

        Artifact selection must compare execution-frozen inputs with one coherent
        current snapshot, but a read-only comparison must not rewrite the script
        or touch project metadata.  The lock order mirrors
        :meth:`locked_episode_script` (script, then project), so callers can keep
        the comparison and a guarded downstream commit serialized with both
        source edit paths.
        """

        norm = self.normalize_script_filename(script_filename)
        with self._script_lock(project_name, norm), self._project_lock(project_name):
            project = self._read_project_raw_unlocked(project_name)
            script, _migrated = self._read_script_unlocked(project_name, norm)
            yield project, script

    def remap_source_locked(self, name: str, episode: int, edits: list[tuple[str, str]], undo: ExitStack) -> bool:
        """持剧本锁、项目锁同步派生的原文坐标。原文编辑不产生可单独撤销的剧本修订。"""
        root = self.get_project_path(name)
        path = Path(self._safe_subpath(root / "scripts", episode_script_filename(episode)))
        if not path.is_file():
            return False
        raw = path.read_bytes()
        try:
            script = json.loads(raw)
            if not isinstance(script, dict):
                raise ValueError("剧本必须是对象")
            items, _, _ = resolve_items(script)
            if any(not isinstance(item, dict) for item in items):
                raise ValueError("镜头必须是对象")
            original = copy.deepcopy(script)
            for old, new in edits:
                remap_source(script, old, new)
        except (ValueError, TypeError, LookupError, AttributeError, RecursionError) as exc:
            logger.warning("剧本 %s 损坏，跳过原文坐标更新: %s", path.name, exc)
            return False
        if original == script:
            return False
        undo.callback(atomic_write_bytes, path, raw, journal=False)
        self._persist_script_json(path, script)
        return True

    def complete_writing_locked(self, project_name: str, filename: str, script: dict, completed: dict) -> None:
        """调用者持脚本锁和项目锁。撤销读取前一版快照，须与正式稿同步收尾，不增加修订。"""
        root = self.get_project_path(project_name)
        path = Path(self._safe_subpath(root / "scripts", filename))
        store = RevisionStore(root, "script", str(script["episode"]))
        with store.locked_latest_path(script_revision(script)) as snapshot_path:
            snapshot = load_json(snapshot_path)
            if snapshot["metadata"]["writing"] != script["metadata"]["writing"]:
                raise HistoryConflict
            snapshot["metadata"]["writing"] = completed
            script = {**script, "metadata": {**script["metadata"], "writing": completed}}
            with formal_write_transaction(path, snapshot_path):
                atomic_write_json(snapshot_path, snapshot)
                self._persist_script_json(path, script)

    @contextmanager
    def locked_episode_script(
        self,
        project_name: str,
        resolve_script_file: Callable[[dict], str],
        *,
        validate: bool = True,
        emit_change: bool = True,
        change: ScriptChange | None = None,
        on_commit: Callable[[Path], None] | None = None,
        create_episode: int | None = None,
    ):
        """统一「脚本锁 → 项目锁」顺序下，解析 episode→script_file 并对剧本做读-改-写。

        `resolve_script_file(project) -> script_file`：调用方提供的解析器，从 project.json
        找到目标 episode、做校验、返回其绑定的脚本文件名（可自行抛异常，如 404/409）。

        解析候选 → 加锁 → 复核绑定 → 写入全程在持 `_project_lock` 的临界区内完成，消除
        「锁外读 script_file 后被并发 PATCH 改绑、写入落到旧脚本」的 TOCTOU。锁获取顺序与
        worker 回写（`locked_script` → sync）保持一致的 脚本锁 → 项目锁，避免 ABBA 死锁。

        写脚本经 `sync_project=False` 跳过 `_write_script_unlocked` 内会二次取项目锁的 sync
        （避免同进程自死锁）；改在已持有的项目锁内联完成集元数据同步与 project.json 写回，
        与旧 `locked_script` → sync 路径行为一致（刷新 episodes 元数据与 `updated_at`）。

        若加锁前后绑定指向了不同脚本（并发改绑），抛 `EpisodeScriptReboundError` 让调用方重试。
        指定 `create_episode` 时只允许新建，空稿仅在内存中供首批编辑，提交时没有改前版本。

        ``on_commit`` 在脚本与 project 索引写入后、锁释放前执行，供同一领域提交追加 Artifact
        Manifest 等最后一步。提交前逐字快照两份 JSON；脚本、project 或 hook 任一步失败都在同一
        临界区原子恢复旧字节。hook 必须把自身写入设计为「成功后不再抛错」，否则它已经落下的
        外部状态无法由本方法推断如何撤销。
        """
        candidate = resolve_script_file(self.load_project(project_name))
        norm = self.normalize_script_filename(candidate)
        with self._script_lock(project_name, norm), self._project_lock(project_name):
            project = self._read_project_raw_unlocked(project_name)
            if self._requires_unique_asset_namespace(project):
                ensure_project_asset_namespace(project)
            current = resolve_script_file(project)
            cur_norm = self.normalize_script_filename(current)
            if cur_norm != norm:
                raise EpisodeScriptReboundError(f"episode script binding changed: {norm} -> {cur_norm}")
            script_path = Path(self._safe_subpath(self.get_project_path(project_name) / "scripts", norm))
            project_path = self._get_project_file_path(project_name)
            if create_episode is not None:
                if script_path.exists():
                    raise EpisodeScriptReboundError(f"episode script already exists: {norm}")
                script = build_blank_script(project, create_episode)
                before = None
            else:
                script, _migrated = self._read_script_unlocked(project_name, norm)
                before = copy.deepcopy(script)
            yield script
            revision_paths = ()
            if change is not None and active_journal(project_path.parent) is None:
                store = RevisionStore(project_path.parent, "script", str(script["episode"]))
                revision_paths = store.append_rollback_paths(script_revision(before) if before is not None else 0)
            with formal_write_transaction(script_path, project_path, *revision_paths):
                self._write_script_unlocked(
                    project_name,
                    script,
                    norm,
                    sync_project=False,
                    validate=validate,
                    before=before,
                    change=change,
                    emit_change=False,
                )
                if isinstance(script.get("episode"), int):
                    self._apply_episode_sync(project, script, norm)
                self._migrate_legacy_resolution_on_save(project)
                self._touch_metadata(project)
                if self._requires_unique_asset_namespace(project):
                    ensure_project_asset_namespace(project)
                atomic_write_json(project_path, project)
                if on_commit is not None:
                    on_commit(script_path)
            if emit_change:
                emit_project_change_hint(
                    project_name,
                    changed_paths=[f"scripts/{script_path.name}", self.PROJECT_FILE],
                )

    @staticmethod
    def filename_episode(script_filename: str) -> int | None:
        """文件名隐含的集号（`episode[-_\\s]*N`，忽略大小写）；文件名不含集号时返回 None。

        `episode_0.json` 这种非正数解析结果一律按「不含集号」处理：0 不对应任何一集，认它作归属
        会让集元数据同步往账本里新建一条 `episode: 0`。
        """
        base_name = ProjectStore.normalize_script_filename(script_filename)
        filename_match = re.search(r"episode[-_\s]*(\d+)", base_name, re.IGNORECASE)
        if filename_match is None:
            return None
        episode = int(filename_match.group(1))
        return episode if is_episode_number(episode) else None

    @staticmethod
    def canonical_script_episode(script_filename: str) -> int | None:
        """这份剧本归属哪一集：文件名正是规范名 `episode_N.json` 时为第 N 集，其余一律认不出。

        归属只看文件名，与账本绑定无关：`script_file` 自 v15 起只能是该集的规范路径
        （已从项目结构中规范化），`episode_1_old.json`、
        `custom.json` 这类文件不属于任何一集。
        """
        base_name = ProjectStore.normalize_script_filename(script_filename)
        episode = ProjectScriptStore.filename_episode(base_name)
        if episode is None or base_name != episode_script_filename(episode):
            return None
        return episode

    @staticmethod
    def require_filename_episode_consistency(script: dict, script_filename: str) -> None:
        """校验文件名是某一集的规范名，且脚本内 `episode` 字段与之一致；否则 raise ValueError。

        非规范名的剧本不属于任何一集，一律拒绝，不按脚本内 `episode` 写盘或登记为集绑定。
        脚本内无 `episode` int 时只要求文件名是规范名。
        """
        base_name = ProjectStore.normalize_script_filename(script_filename)
        owner_episode = ProjectScriptStore.canonical_script_episode(base_name)
        if owner_episode is None:
            raise ValueError(
                f"脚本 {base_name} 的文件名不是规范名（应为 episode_N.json），拒绝操作以避免污染 project.json"
            )
        script_episode = script.get("episode")
        if not is_episode_number(script_episode):
            return
        if script_episode != owner_episode:
            raise ValueError(
                f"脚本 {base_name} 内部 episode={script_episode} 与它归属的 "
                f"episode={owner_episode} 不一致，拒绝操作以避免污染 project.json"
            )

    def _persist_script_json(self, path: Path, script: dict) -> None:
        """剧本 JSON 落盘的单一出口：缺省原子写，注入了 ``script_writer`` 时改走注入实现。"""
        if self._script_writer is None:
            atomic_write_json(path, script)
        else:
            self._script_writer(path, script)

    def _load_script_or_none(self, path: Path) -> dict | None:
        """裸读剧本 JSON 取「改前」快照；剧本不存在或损坏时返回 None（→ 按严格校验处理）。

        与 ``_read_script_unlocked`` 共用 ``script_reader`` seam，改前快照与正式读取取自同一
        来源。注入的 reader 以 ``OSError``（不存在或不可读）或 ``ValueError``（内容损坏）表达
        取不到剧本，本函数据此归一为 None；其余异常照常上抛。
        """
        if self._script_reader is None:
            loaded = load_json_or_none(path)
        else:
            try:
                loaded = self._script_reader(path)
            except OSError, ValueError:
                return None
        return loaded if isinstance(loaded, dict) else None

    @staticmethod
    def _guard_no_worse(before: dict | None, after: dict) -> None:
        """「不更坏」守卫：仅当待写数据引入新结构错误时拒绝。

        改后合法 → 放行；改后非法时：改前合法或无改前 → 拒绝（`raise`）；改前已非法 → 放行
        （不为历史遗留背锅）。校验器经函数内延迟 import，打破 project_manager → 校验器 →
        data_validator → project_manager 的导入环。
        """
        from lib.script.script_structure_validator import (
            ScriptStructureValidationError,
            validate_script_structure,
        )

        after_result = validate_script_structure(after)
        if after_result.valid:
            return
        if before is not None and not validate_script_structure(before).valid:
            return
        raise ScriptStructureValidationError(after_result)

    @staticmethod
    def resolve_episode_from_script(script: dict, script_filename: str) -> int:
        """从剧本解析集号。

        优先使用 script 顶层 `episode` 字段（真相源），fallback 到文件名正则
        `episode[-_\\s]*(\\d+)`（支持下划线/空格/连字符分隔）；两者都无则抛 ValueError。

        用于替代调用方重复传入 `--episode` CLI 参数造成的错配风险。

        `bool` 是 `int` 的子类，故显式排除：剧本 `episode: true`（脏数据）当作字段缺失走文件名，
        不静默当成第 1 集。
        """
        ep = script.get("episode")
        if isinstance(ep, int) and not isinstance(ep, bool):
            return ep
        match = re.search(r"episode[-_\s]*(\d+)", script_filename, re.IGNORECASE)
        if match:
            return int(match.group(1))
        raise ValueError(f"无法确定集号：剧本缺少 episode 字段且文件名 {script_filename} 不含 episodeN 模式")

    def sync_episode_from_script(self, project_name: str, script_filename: str) -> dict:
        """
        从剧本文件同步集数信息到 project.json

        Agent 写入剧本后必须调用此方法以确保 WebUI 能正确显示剧集列表。

        Args:
            project_name: 项目名称
            script_filename: 剧本文件名（如 episode_1.json）

        Returns:
            更新后的 project 字典

        Raises:
            ValueError: 当文件名不是规范名 `episode_N.json`，或文件名的集号与脚本内
                `episode` 字段不一致时抛出，避免错误的脚本数据覆盖真实集号条目
                （例如 episode_10.json 内部错写为 episode=1，会覆盖第 1 集）。
        """
        script, _migrated = self._read_script_unlocked(project_name, script_filename)
        return self.update_project_reconciling_episode_bindings(
            project_name, lambda project: self._apply_episode_sync(project, script, script_filename)
        )

    def _apply_episode_sync(self, project: dict, script: dict, script_filename: str) -> None:
        """把剧本的集号/标题/script_file 同步进 `project`（就地修改，不取锁、不写盘）。

        供 `sync_episode_from_script`（在 `update_project` 锁内）与 `locked_episode_script`
        （在已持 `_project_lock` 的临界区内）共用，避免重复实现集元数据同步逻辑。
        """
        base_name = self.normalize_script_filename(script_filename)
        self.require_filename_episode_consistency(script, base_name)

        script_episode = script.get("episode")
        episode_num = script_episode if is_episode_number(script_episode) else self.canonical_script_episode(base_name)
        episode_title = script.get("title", "")
        script_file = f"scripts/{base_name}"

        episodes = project.setdefault("episodes", [])
        episode_entry: dict[str, Any] | None = next((ep for ep in episodes if ep["episode"] == episode_num), None)
        if episode_entry is None:
            episode_entry = {"episode": episode_num, SOURCE_ORIGIN_FIELD: SourceOrigin.NONE.value}
            episodes.append(episode_entry)
        episode_entry["title"] = episode_title
        episode_entry["script_file"] = script_file
        try:
            items, id_field, _kind = resolve_items(script)
        except ScriptEditError:
            items, id_field = [], ""
        if episode_num is not None:
            raise_item_id_high_water(
                episode_entry,
                max_item_number((item.get(id_field) for item in items if isinstance(item, Mapping)), episode_num),
            )

        logger.info("已同步剧集信息: Episode %d - %s", episode_num, episode_title)

    def item_id_floor(self, project: Mapping[str, Any], script: Mapping[str, Any], episode: int) -> int:
        """本集条目编号已用过的最大主序号：账本记录的最大号与剧本现存编号取大。"""
        try:
            items, id_field, _kind = resolve_items(dict(script))
        except ScriptEditError:
            items, id_field = [], ""
        return max(
            episode_item_id_high_water(project, episode),
            max_item_number((item.get(id_field) for item in items if isinstance(item, Mapping)), episode),
        )

    def episode_item_id_floor(self, project_name: str, project: Mapping[str, Any], episode: int) -> int:
        entry = find_episode(project, episode)
        script_file = entry.get("script_file") if entry is not None else None
        script: Mapping[str, Any] = {}
        if isinstance(script_file, str):
            scripts_dir = self.get_project_path(project_name) / "scripts"
            script_path = Path(self._safe_subpath(scripts_dir, self.normalize_script_filename(script_file)))
            script = self._load_script_or_none(script_path) or {}
        return self.item_id_floor(project, script, episode)

    def reserve_item_ids(self, project_name: str, episode: int, kind: str, count: int) -> list[str]:
        """为剧本之外先占号的写入点发 ``count`` 个新编号，并把本集最大号推进到最后一个。

        集不在账本里时不记最大号：剧本首次落盘时建条目，届时按剧本里的编号补记。
        """
        issued: list[str] = []

        def _mutate(project: dict) -> None:
            entry = find_episode(project, episode)
            issuer = ItemIdIssuer(episode, kind, self.episode_item_id_floor(project_name, project, episode))
            issued[:] = [issuer.issue() for _ in range(count)]
            if entry is not None and issued:
                raise_item_id_high_water(entry, issuer.last)

        self.update_project(project_name, _mutate)
        return issued

    def load_script(self, project_name: str, filename: str, *, snapshot: bytes | None = None) -> dict:
        """加载分镜剧本（只读，不取写锁、不改写磁盘文件）。

        Args:
            project_name: 项目名称
            filename: 剧本文件名

        Returns:
            剧本字典
        """
        return self.load_script_readonly(project_name, filename, snapshot=snapshot)

    def load_script_readonly(self, project_name: str, filename: str, *, snapshot: bytes | None = None) -> dict:
        """Load a script with in-memory compatibility migrations but never persist them."""
        norm = self.normalize_script_filename(filename)
        if snapshot is not None and self._script_reader is None:
            script, _ = self._migrate_read_script(json.loads(snapshot.decode("utf-8")), norm)
            return script
        script, _migrated = self._read_script_unlocked(project_name, norm)
        return script

    def _read_script_unlocked(self, project_name: str, filename: str) -> tuple[dict, bool]:
        """裸读剧本并就地跑内存兼容性归一化，返回 ``(剧本, 是否发生归一化)``；**不取剧本锁、不写盘**。

        取锁与回写的责任在调用方，两类调用方共用：
        - 已持有 `_script_lock` 的读-改-写（`locked_script` 一族、写盘统一入口的集元数据同步）
          ——它们退出时照常写回，归一化结果随之落盘；此处二次取同一把 flock 会同进程自死锁。
        - `load_script` / `load_script_readonly` 的只读读取——无锁读取并仅在内存返回归一化结果，不改写磁盘。
        """
        project_dir = self.get_project_path(project_name)
        filename = self.normalize_script_filename(filename)
        real = Path(self._safe_subpath(project_dir / "scripts", filename))

        if self._script_reader is None:
            if not real.exists():
                raise FileNotFoundError(f"剧本文件不存在: {real}")
            with open(real, encoding="utf-8") as f:
                script = json.load(f)
        else:
            script = self._script_reader(real)

        return self._migrate_read_script(script, real.name)

    @staticmethod
    def _migrate_read_script(script: dict, filename: str) -> tuple[dict, bool]:
        migrated, warnings = migrate_script_unit_durations(script)
        for message in warnings:
            logger.warning("剧本 %s 时长收编迁移: %s", filename, message.render(default_translate))
        return script, migrated

    def list_scripts(self, project_name: str) -> list[str]:
        """列出项目中的所有剧本"""
        project_dir = self.get_project_path(project_name)
        scripts_dir = project_dir / "scripts"
        return [f.name for f in scripts_dir.glob("*.json")]

    def _canonical_episode_scripts(self, project_name: str) -> list[str]:
        """``scripts/`` 下文件名为规范名的剧本，排序后返回：批量引用改写的候选集。

        归属只看文件名（见 ``canonical_script_episode``）：非规范名的 JSON 不属于任何一集，改写它既无依据，也会在写盘的集号一致性校验处抛
        ``ValueError`` 中断整次改名。
        """
        return sorted(
            name for name in self.list_scripts(project_name) if self.canonical_script_episode(name) is not None
        )

    @contextmanager
    def _script_cascade_locks(self, project_name: str) -> Generator[list[str]]:
        with self._locked_project_scripts(project_name) as locks:
            yield list(locks)

    @contextmanager
    def _locked_project_scripts(self, project_name: str) -> Generator[dict[str, ExitStack]]:
        """按文件名依次锁住正式脚本，再锁项目。取锁期间脚本集合变化时重试。"""
        project_dir = self.get_project_path(project_name)
        assert_project_dir_schema_compatible(project_dir, project_name=project_name)
        while True:
            with ExitStack() as stack:
                locks: dict[str, ExitStack] = {}
                for filename in self._canonical_episode_scripts(project_name):
                    locks[filename] = stack.enter_context(ExitStack())
                    locks[filename].enter_context(self._script_lock(project_name, filename))
                stack.enter_context(self._project_lock(project_name))
                if list(locks) == self._canonical_episode_scripts(project_name):
                    yield locks
                    return

    @contextmanager
    def rename_model_references(self, old_ref: str, new_ref: str) -> Generator[str]:
        """同步模型设置和正式稿。所有已扫描项目保持写锁，改动可回滚，直到供应商模型提交。"""
        try:
            roots = sorted(self.projects_dir.iterdir())
        except FileNotFoundError:
            roots = []
        token = uuid4().hex
        with ExitStack() as projects:
            for root in roots:
                try:
                    if is_project_dir(root):
                        projects.enter_context(self._rename_project_model_references(root.name, old_ref, new_ref))
                        journal = active_journal(root)
                        if journal and journal.started:
                            journal.prepare_model_rename(token)
                    elif PROJECT_NAME_PATTERN.fullmatch(root.name):
                        # is_file 遇到权限错误也返回 False，不能把不可读的项目当作不存在。
                        with suppress(FileNotFoundError, NotADirectoryError):
                            (root / self.PROJECT_FILE).stat()
                except Exception as exc:
                    raise ModelReferenceUpdateError(root.name) from exc
            yield token

    @contextmanager
    def _rename_project_model_references(self, project_name: str, old_ref: str, new_ref: str) -> Generator[None]:
        """每集只新增一次修订，历史快照保留原选择。"""
        root = self.get_project_path(project_name)
        changed: list[str] = []
        with self._locked_project_scripts(project_name) as locks, ExitStack() as rollback:
            if not locks:
                # glob 会吞掉权限错误，改名前确认确实能枚举脚本目录。
                with suppress(FileNotFoundError):
                    next((root / "scripts").iterdir(), None)
            for filename, script_lock in locks.items():
                script, _ = self._read_script_unlocked(project_name, filename)
                items, _, _ = resolve_items(script)
                matches = [
                    (item, field)
                    for item in items
                    if isinstance(item, dict)
                    for field in ("image_model", "video_model")
                    if item.get(field) == old_ref
                ]
                if not matches:
                    # 正式稿与设置落盘都要取项目锁。只有改过的分集需要继续持有分集锁，
                    # 防止并发编辑读到尚可回滚的改名结果。
                    script_lock.close()
                    continue
                before = copy.deepcopy(script)
                for item, field in matches:
                    item[field] = new_ref
                if active_journal(root) is None:
                    store = RevisionStore(root, "script", str(script["episode"]))
                    paths = store.append_rollback_paths(script_revision(before))
                    rollback.enter_context(formal_write_transaction(root / "scripts" / filename, *paths))
                self._write_script_unlocked(
                    project_name, script, filename, sync_project=False, before=before, emit_change=False
                )
                changed.append(f"scripts/{filename}")

            project = self._read_project_raw_unlocked(project_name)
            updates: dict[str, Any] = {
                key: new_ref for key in PROJECT_MODEL_SETTING_KEYS if project.get(key) == old_ref
            }
            settings = project.get("model_settings")
            if isinstance(settings, dict) and old_ref in settings:
                renamed = settings.copy()
                renamed[new_ref] = renamed.pop(old_ref)
                updates["model_settings"] = renamed
            if updates:
                self._apply_project_mutation_unlocked(project_name, project, lambda data: data.update(updates))
                project_file = self._get_project_file_path(project_name)
                if active_journal(root) is None:
                    rollback.enter_context(formal_write_transaction(project_file))
                atomic_write_json(project_file, project)
                changed.append(self.PROJECT_FILE)

            yield
            if journal := active_journal(root):
                journal.externally_committed = True

        if changed:
            emit_project_change_hint(project_name, changed_paths=changed)

    def update_character_sheet(self, project_name: str, script_filename: str, name: str, sheet_path: str) -> dict:
        """更新角色资产图路径"""
        with self.locked_script(project_name, script_filename, validate=False) as script:
            key = resolve_asset_key(script.get("characters"), name)
            if key is None:
                raise KeyError(f"角色 '{name}' 不存在")
            script["characters"][key]["character_sheet"] = sheet_path
        return script

    @staticmethod
    def create_generated_assets(content_mode: str = "narration") -> dict:
        """
        创建标准的 generated_assets 结构

        Args:
            content_mode: 创作类型（'narration' 或 'drama'）

        Returns:
            标准的 generated_assets 字典
        """
        return {
            "storyboard_image": None,
            "storyboard_last_image": None,
            "video_clip": None,
            "video_thumbnail": None,
            "video_uri": None,
            "narration_audio": None,
            "grid_id": None,
            "grid_cell_index": None,
            "status": "pending",
            "video_generated_at": None,
        }

    @staticmethod
    def create_scene_template(scene_id: str, duration_seconds: int = 8) -> dict:
        """
        创建标准场景对象模板

        Args:
            scene_id: 分镜 ID（如 "E1S01"），集号已编码在 ID 中
            duration_seconds: 分镜时长（秒）

        Returns:
            标准的场景字典
        """
        return {
            "scene_id": scene_id,
            "duration_seconds": duration_seconds,
            "characters_in_scene": [],
            "scenes": [],
            "props": [],
            "visual": {
                "description": "",
                "shot_type": "medium shot",
                "camera_movement": "static",
                "lighting": "",
                "mood": "",
            },
            "action": "",
            "dialogue": {"speaker": "", "text": "", "emotion": "neutral"},
            "audio": {"dialogue": [], "narration": "", "sound_effects": []},
            "generated_assets": ProjectScriptStore.create_generated_assets(),
        }

    def normalize_scene(self, scene: dict) -> dict:
        """
        补全单个场景中缺失的字段

        Args:
            scene: 场景字典

        Returns:
            补全后的场景字典
        """
        template = self.create_scene_template(
            scene_id=scene.get("scene_id", "000"),
            duration_seconds=scene.get("duration_seconds", 8),
        )

        if "visual" not in scene:
            scene["visual"] = template["visual"]
        else:
            for key in template["visual"]:
                if key not in scene["visual"]:
                    scene["visual"][key] = template["visual"][key]

        if "audio" not in scene:
            scene["audio"] = template["audio"]
        else:
            for key in template["audio"]:
                if key not in scene["audio"]:
                    scene["audio"][key] = template["audio"][key]

        assets = get_generated_assets(scene)
        assets_template = self.create_generated_assets()
        for key in assets_template:
            if key not in assets:
                assets[key] = assets_template[key]
        scene["generated_assets"] = assets

        top_level_defaults = {
            "characters_in_scene": [],
            "scenes": [],
            "props": [],
            "action": "",
            "dialogue": template["dialogue"],
        }

        for key, default_value in top_level_defaults.items():
            if key not in scene:
                scene[key] = default_value

        self.update_scene_status(scene)

        return scene

    def update_scene_status(self, scene: dict) -> str:
        """
        根据 generated_assets 内容更新并返回场景状态

        状态值:
        - pending: 未开始
        - storyboard_ready: 分镜图完成
        - completed: 视频完成

        Args:
            scene: 场景字典

        Returns:
            更新后的状态值
        """
        assets = get_generated_assets(scene)

        has_image = bool(assets.get("storyboard_image"))
        has_video = bool(assets.get("video_clip"))

        if has_video:
            status = "completed"
        elif has_image:
            status = "storyboard_ready"
        else:
            status = "pending"

        assets["status"] = status
        scene["generated_assets"] = assets
        return status

    def update_scene_asset(
        self,
        project_name: str,
        script_filename: str,
        scene_id: str,
        asset_type: str,
        asset_path: str,
        *,
        on_commit: Callable[[Path], None] | None = None,
    ) -> dict:
        """
        更新场景的生成资源路径

        Args:
            project_name: 项目名称
            script_filename: 剧本文件名
            scene_id: 分镜 ID
            asset_type: 资源类型 ('storyboard_image' 或 'video_clip')
            asset_path: 资源路径

        Returns:
            更新后的剧本
        """
        with self.locked_script(
            project_name,
            script_filename,
            validate=False,
            on_commit=on_commit,
        ) as script:
            self._set_scene_asset_in_script(script, scene_id, asset_type, asset_path)
        return script

    def _set_scene_asset_in_script(
        self,
        script: dict[str, Any],
        scene_id: str,
        asset_type: str,
        asset_path: str,
    ) -> dict[str, Any]:
        """Mutate one loaded script; the caller owns its canonical script lock."""

        content_mode = script.get("content_mode", "narration")
        items, id_field, _kind = resolve_items(script)
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get(id_field)) != str(scene_id):
                continue
            assets = item.get("generated_assets")
            if not isinstance(assets, dict):
                assets = {}
                item["generated_assets"] = assets
            for key, default_value in self.create_generated_assets(content_mode).items():
                if key not in assets:
                    assets[key] = default_value
            assets[asset_type] = asset_path
            self.update_scene_status(item)
            return item
        raise KeyError(f"分镜 '{scene_id}' 不存在")

    def update_scene_asset_across_scripts(
        self,
        project_name: str,
        script_filenames: Sequence[str],
        scene_id: str,
        asset_type: str,
        asset_path: str,
        *,
        on_commit: Callable[[], None] | None = None,
        on_miss: Callable[[], None] | None = None,
    ) -> tuple[str, ...]:
        """Update every matching script and a final sidecar under one lock set.

        Restore operations can touch several episode scripts before registering
        one Manifest identity.  Holding every canonical script lock plus the
        project lock through rollback prevents a failed final registration from
        restoring blanket snapshots over a concurrent script edit.
        """

        normalized = tuple(
            sorted(
                {
                    name
                    for name in map(self.normalize_script_filename, script_filenames)
                    if self.canonical_script_episode(name) is not None
                }
            )
        )
        project_path = self.get_project_path(project_name)
        scripts_dir = project_path / "scripts"
        script_paths = [Path(self._safe_subpath(scripts_dir, name)) for name in normalized]
        project_file = self._get_project_file_path(project_name)
        changed: list[str] = []

        with ExitStack() as locks:
            for name in normalized:
                locks.enter_context(self._script_lock(project_name, name))
            locks.enter_context(self._project_lock(project_name))
            with formal_write_transaction(*script_paths, project_file):
                project = self._read_project_raw_unlocked(project_name)
                for name in normalized:
                    try:
                        script, _migrated = self._read_script_unlocked(project_name, name)
                        before = copy.deepcopy(script)
                        self._set_scene_asset_in_script(script, scene_id, asset_type, asset_path)
                    except KeyError:
                        continue
                    except ScriptEditError as exc:
                        logger.warning("跨集同步元数据跳过脏脚本 %s: %s", name, exc)
                        continue
                    except OSError as exc:
                        logger.warning("跨集同步元数据 sibling 集 %s IO 失败: %s", name, exc)
                        continue
                    self._write_script_unlocked(
                        project_name,
                        script,
                        name,
                        sync_project=False,
                        validate=False,
                        before=before,
                        emit_change=False,
                    )
                    script_episode = script.get("episode")
                    if isinstance(script_episode, int) and resolve_episode_script_binding(
                        project, script_episode, name, require_indexed=True
                    ):
                        self._apply_episode_sync(project, script, name)
                    changed.append(name)

                if changed:
                    self._migrate_legacy_resolution_on_save(project)
                    self._touch_metadata(project)
                    if self._requires_unique_asset_namespace(project):
                        ensure_project_asset_namespace(project)
                    atomic_write_json(project_file, project)
                if changed and on_commit is not None:
                    on_commit()
                if not changed and on_miss is not None:
                    on_miss()

        if changed:
            emit_project_change_hint(
                project_name,
                changed_paths=[*(f"scripts/{name}" for name in changed), self.PROJECT_FILE],
            )
        return tuple(changed)

    def batch_update_scene_assets(
        self,
        project_name: str,
        script_filename: str,
        updates: list[tuple[str, str, Any]],
        *,
        on_commit: Callable[[Path], None] | None = None,
        prepare_on_commit: Callable[[dict], Callable[[Path], None] | None] | None = None,
    ) -> dict:
        """批量更新多个场景的生成资源路径（单次读写）。

        Args:
            project_name: 项目名称
            script_filename: 剧本文件名
            updates: 列表，每项为 (scene_id, asset_type, asset_path)
            on_commit: 剧本与 project.json 写入后、正式事务退出前执行的同步 hook
            prepare_on_commit: 项目锁内基于修改后剧本准备 ``on_commit`` 的回调；与
                ``on_commit`` 互斥

        Returns:
            更新后的剧本
        """
        if not updates:
            return {}

        with self.locked_script(
            project_name,
            script_filename,
            validate=False,
            on_commit=on_commit,
            prepare_on_commit=prepare_on_commit,
        ) as script:
            content_mode = script.get("content_mode", "narration")
            items, id_field, _kind = resolve_items(script)

            item_by_id: dict[str, dict] = {str(item.get(id_field)): item for item in items if isinstance(item, dict)}
            missing: list[str] = []

            for scene_id, asset_type, asset_path in updates:
                item = item_by_id.get(str(scene_id))
                if item is None:
                    missing.append(str(scene_id))
                    continue

                assets = item.get("generated_assets")
                if not isinstance(assets, dict):
                    assets = {}
                    item["generated_assets"] = assets

                assets_template = self.create_generated_assets(content_mode)
                for key, default_value in assets_template.items():
                    if key not in assets:
                        assets[key] = default_value

                assets[asset_type] = asset_path
                self.update_scene_status(item)

            if missing:
                raise KeyError(f"批量回写命中失败：以下分镜不存在 {sorted(set(missing))}")
        return script

    def get_pending_scenes(self, project_name: str, script_filename: str, asset_type: str) -> list[dict]:
        """
        获取待处理的分镜列表

        Args:
            project_name: 项目名称
            script_filename: 剧本文件名
            asset_type: 资源类型

        Returns:
            待处理分镜列表
        """
        script = self.load_script(project_name, script_filename)

        items = _resolve_items_or_warn(script, script_filename=script_filename)

        def _missing(item: dict) -> bool:
            return not get_generated_assets(item).get(asset_type)

        return [item for item in items if isinstance(item, dict) and _missing(item)]

    def get_scenes_needing_storyboard(self, project_name: str, script_filename: str) -> list[dict]:
        """
        获取需要生成分镜图的分镜列表（两种模式统一逻辑）

        Args:
            project_name: 项目名称
            script_filename: 剧本文件名

        Returns:
            需要生成分镜图的分镜列表
        """
        script = self.load_script(project_name, script_filename)

        items = _resolve_items_or_warn(script, script_filename=script_filename)

        def _missing_storyboard(item: dict) -> bool:
            return not get_generated_assets(item).get("storyboard_image")

        return [item for item in items if isinstance(item, dict) and _missing_storyboard(item)]

    def update_project_reconciling_episode_bindings(
        self,
        project_name: str,
        mutate_fn: Callable[[dict], None],
        *,
        on_commit: Callable[[Path], None] | None = None,
    ) -> dict:
        """Update project metadata and forget claims unowned after rebinding.

        The selected script is the ownership boundary for every episode-scoped
        formal artifact.  When a mutation changes that binding, reconcile all
        existing claims for the affected episode through the canonical target
        resolver and one Manifest compare-and-swap.
        """

        from lib.artifacts.artifact_activation import reconcile_artifact_target_claims
        from lib.artifacts.artifact_manifest import ProjectArtifactManifestAdapter

        project_dir = self.get_project_path(project_name)
        changed_episodes: set[int] = set()

        def _bindings(project: Mapping[str, Any]) -> dict[int, str | None]:
            raw_episodes = project.get("episodes")
            if not isinstance(raw_episodes, list):
                return {}
            bindings: dict[int, str | None] = {}
            for raw_episode in raw_episodes:
                if not isinstance(raw_episode, Mapping):
                    continue
                episode = raw_episode.get("episode")
                if type(episode) is not int or episode < 1:
                    continue
                script_file = raw_episode.get("script_file")
                bindings[episode] = (
                    self.normalize_script_filename(script_file)
                    if isinstance(script_file, str) and script_file
                    else None
                )
            return bindings

        def _mutate(project: dict) -> None:
            before = _bindings(project)
            mutate_fn(project)
            after = _bindings(project)
            changed_episodes.update(
                episode for episode in before.keys() | after.keys() if before.get(episode) != after.get(episode)
            )

        def _reconcile_claims(project_file: Path) -> None:
            if changed_episodes:
                adapter = ProjectArtifactManifestAdapter(project_dir)
                claimed_keys = tuple(
                    key for key in adapter.snapshot_entries() if key.episode_number in changed_episodes
                )
                reconcile_artifact_target_claims(project_dir, claimed_keys, adapter=adapter)
            if on_commit is not None:
                on_commit(project_file)

        return self.update_project(project_name, _mutate, on_commit=_reconcile_claims)

    def add_episode(self, project_name: str, episode: int, title: str, script_file: str) -> dict:
        """
        向项目添加剧集

        Args:
            project_name: 项目名称
            episode: 集数
            title: 剧集标题
            script_file: 剧本文件相对路径

        Returns:
            更新后的项目元数据
        """

        def _mutate(project: dict) -> None:
            for ep in project["episodes"]:
                if ep["episode"] == episode:
                    ep["title"] = title
                    ep["script_file"] = script_file
                    return
            project["episodes"].append({"episode": episode, "title": title, "script_file": script_file})

        return self.update_project(project_name, _mutate)
