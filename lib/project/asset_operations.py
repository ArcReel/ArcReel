"""项目资产、衍生设定图、级联重命名与合并操作。"""

import copy
import logging
import os
import unicodedata
from collections import Counter
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lib.artifacts.formal_write import formal_write_transaction
from lib.director.lifecycle import bound_drafts
from lib.episode.episode_paths import REFERENCE_VIDEO_SCRIPT_PLAN_FILENAME, SCRIPT_PLAN_FILENAMES
from lib.infra.content_digest import canonical_json_digest
from lib.infra.json_io import atomic_write_bytes, atomic_write_json, load_json_or_none
from lib.infra.path_safety import safe_join
from lib.infra.project_write_journal import track_write
from lib.infra.schema_guards import is_shape
from lib.infra.validation_messages import ValidationResult, default_translate
from lib.project.asset_rename import (
    AssetDeletionPreview,
    AssetEpisodeReferences,
    AssetRenameConflictError,
    AssetRenameNotFoundError,
    AssetRenameReport,
    bind_original_image_paths,
    owns_named_file,
    plan_asset_file_renames,
    removed_owned_original_images,
    rewrite_entry_paths,
    rewrite_grid_reference_images,
    rewrite_payload_references,
)
from lib.project.asset_types import (
    ALIASES_FIELD,
    ASSET_SPECS,
    DERIVATIVES_FIELD,
    ProjectAssetNameConflictError,
    asset_name_comparison_key,
    build_asset_entry,
    ensure_project_asset_name_available,
    ensure_project_asset_namespace,
    find_project_asset_name,
    normalize_asset_bucket,
    normalize_asset_name,
    record_asset_aliases,
    rekey_equivalent_entries,
    resolve_asset_key,
    resolve_asset_type,
    validate_asset_name,
)
from lib.project.project_change_hints import emit_project_change_hint
from lib.project.project_migration_failure import assert_project_dir_schema_compatible
from lib.project.script_store import ProjectScriptStore
from lib.references.reference_catalog import derivative_reference
from lib.speech.audio_utils import resolve_audio_ref_path, resolve_stale_reference_audio

if TYPE_CHECKING:
    from lib.project.asset_merge import AssetMergeReport
    from lib.script.grid.models import GridGeneration

logger = logging.getLogger(__name__)

_DELETION_SCAN_TARGET = "\x00"


def _rename_agnostic_errors(
    result: ValidationResult, old_name: str, new_name: str
) -> dict[tuple[str, tuple[tuple[str, str], ...]], str]:
    """把校验错误压成与「被改名的那个身份」无关的指纹，映射到可读文本。

    资产改名的「不更坏」判据是比对改写前后的错误集合，而不少校验消息会点名是哪个资产
    （数据格式错误、字段类型非法等），参数位上因此带着资产名。按渲染文本直接做集合差，
    会把一条原就存在的历史遗留错误当成改写后新增的——名字变了，文本就变了——从而拒绝
    一次本不更坏的改名。指纹按结构化消息（key + params）构造，并把参数里的新名折回旧名。

    折叠只认两种确定形态：参数值整体就是新名，以及 ``characters[新名].xxx`` 这类字段路径里
    的方括号段。不做任意子串替换——新名若恰是某段无关文本的子串，泛化替换会把一条真正新增
    的错误折到已有指纹上、被静默吞掉。收窄后若漏认某种嵌名形态，失败方向是保守的：历史遗留
    错误被当作新增，改名被拒而非被放行。
    """

    def fold(value: str) -> str:
        if normalize_asset_name(value) == normalized_new:
            return old_name
        return value.replace(f"[{new_name}]", f"[{old_name}]")

    normalized_new = normalize_asset_name(new_name)
    folded: dict[tuple[str, tuple[tuple[str, str], ...]], str] = {}
    for message in result.error_messages:
        params = tuple(
            sorted(
                (name, fold(value) if isinstance(value, str) else repr(value)) for name, value in message.params.items()
            )
        )
        folded[(message.key, params)] = message.render(default_translate)
    return folded


@dataclass
class _AssetReferenceScan:
    """一次资产引用扫描的结果：改写后的剧本与草稿，以及按集归属的引用处数。"""

    scripts: list[tuple[str, dict, dict]] = field(default_factory=list)
    drafts: list[tuple[Path, dict, str]] = field(default_factory=list)
    episode_references: Counter[str] = field(default_factory=Counter)

    @property
    def references(self) -> int:
        return self.episode_references.total()


@contextmanager
def _retire_removed_originals(project_dir: Path, removed: Sequence[str]) -> Generator[None]:
    from lib.material.project_media import remove_unversioned_media

    with formal_write_transaction(*(project_dir / rel for rel in removed)):
        for rel in removed:
            remove_unversioned_media(project_dir, rel)
        yield


class ProjectAssetOperations(ProjectScriptStore):
    """项目级资产条目、衍生设定图、引用扫描、级联重命名与合并。"""

    def update_asset_entry(
        self,
        asset_type: str,
        project_name: str,
        name: str,
        mutate_fn: Callable[[dict], None],
        *,
        on_commit: Callable[[Path], None] | None = None,
        formal_paths: Sequence[Path] = (),
    ) -> dict:
        """Update one asset and reconcile a moved formal sheet claim.

        Every asset router shares this project-lock/formal-write boundary.  A
        metadata-only input change keeps the current sheet claim so currency
        comparison can report it stale; clearing or replacing the canonical
        sheet path removes the old claim in the same durable commit.

        ``on_commit`` runs inside that same commit, after the sheet claim is
        reconciled, so a mutation that also retires sub-resources (a derivative
        and its image) can retire their claims without a second transaction.
        """

        from lib.artifacts.artifact_activation import reconcile_artifact_target_claims
        from lib.artifacts.artifact_manifest import ArtifactKey

        spec = ASSET_SPECS[asset_type]
        project_dir = self.get_project_path(project_name)
        canonical_name: str | None = None
        sheet_path_changed = False
        removed_originals: list[str] = []
        result: dict[str, Any] = {}

        def _mutate(project: dict) -> None:
            nonlocal canonical_name, sheet_path_changed
            bucket = project.get(spec.bucket_key)
            key = resolve_asset_key(bucket, name)
            if not isinstance(bucket, dict) or key is None:
                raise KeyError(name)
            entry = bucket[key]
            if not isinstance(entry, dict):
                raise ValueError(f"project asset {spec.bucket_key}/{key} must be an object")
            previous_sheet_path = entry.get(spec.sheet_field)
            before_snapshot = copy.deepcopy(entry)
            mutate_fn(entry)
            bind_original_image_paths(project_dir, spec, key, entry)
            canonical_name = key
            sheet_path_changed = entry.get(spec.sheet_field) != previous_sheet_path
            removed_originals[:] = removed_owned_original_images(
                project_dir, spec, canonical_name, before_snapshot, entry
            )
            result.update(entry)

        def _reconcile_claim(_project_file: Path) -> None:
            if not sheet_path_changed:
                return
            if canonical_name is None:  # pragma: no cover - mutation contract
                raise RuntimeError("asset update did not resolve a canonical identity")
            reconcile_artifact_target_claims(
                project_dir,
                (ArtifactKey.asset_sheet(asset_type, canonical_name),),
            )

        def _commit(project_file: Path) -> None:
            with _retire_removed_originals(project_dir, removed_originals):
                _reconcile_claim(project_file)
                if on_commit is not None:
                    on_commit(project_file)

        self.update_project(project_name, _mutate, on_commit=_commit, formal_paths=formal_paths)
        return result

    def _add_asset(self, asset_type: str, project_name: str, name: str, entry: dict) -> bool:
        """新增 entry 到 project[bucket][name]。同类型已存在时返回 False。

        通过 update_project 在单一文件锁内完成 read-modify-write，避免并发新增时的
        lost-update 竞态。

        Raises:
            ProjectAssetNameConflictError: 名称已被其它资产类型占用，或与已有资产只差大小写。
        """
        name = validate_asset_name(name)
        spec = ASSET_SPECS[asset_type]
        added = False

        def _mutate(project):
            nonlocal added
            bucket = project.setdefault(spec.bucket_key, {})
            if resolve_asset_key(bucket, name) is not None:
                logger.debug("%s '%s' 已存在于 project.json，跳过", spec.label_zh, name)
                return
            ensure_project_asset_name_available(project, name, requested_asset_type=asset_type)
            bind_original_image_paths(self.get_project_path(project_name), spec, name, entry)
            bucket[name] = entry
            added = True

        self.update_project(project_name, _mutate)
        if added:
            logger.info("添加%s: %s", spec.label_zh, name)
        return added

    def _add_assets_batch(self, asset_type: str, project_name: str, entries: dict[str, dict]) -> int:
        """批量新增 entries。已存在的 name 跳过，返回新增数量。

        通过 update_project 在单一文件锁内完成 read-modify-write，避免并发批量新增时
        的 lost-update 竞态。任一名称与其它资产类型冲突时整批不落盘。

        Raises:
            ProjectAssetNameConflictError: 任一名称已被其它资产类型占用，或与已有资产只差大小写。
        """
        spec = ASSET_SPECS[asset_type]
        normalized_entries: dict[str, dict] = {}
        raw_keys_by_normalized: dict[str, str] = {}
        for raw_name, entry in entries.items():
            name = validate_asset_name(raw_name)
            if name in normalized_entries:
                raise ValueError(
                    f"{spec.bucket_key} 的 entries 含规范化后冲突的 name {name!r}："
                    f"原始键 {raw_keys_by_normalized[name]!r} 与 {raw_name!r} 在规范化（strip + NFC）后等价"
                )
            normalized_entries[name] = entry
            raw_keys_by_normalized[name] = raw_name
        entries = normalized_entries
        added = 0

        def _mutate(project):
            nonlocal added
            bucket = project.setdefault(spec.bucket_key, {})
            for name, entry in entries.items():
                if resolve_asset_key(bucket, name) is not None:
                    logger.debug("%s '%s' 已存在，跳过", spec.label_zh, name)
                    continue
                ensure_project_asset_name_available(project, name, requested_asset_type=asset_type)
                bind_original_image_paths(self.get_project_path(project_name), spec, name, entry)
                bucket[name] = entry
                added += 1
                logger.info("添加%s: %s", spec.label_zh, name)

        if entries:
            self.update_project(project_name, _mutate)
        return added

    def upsert_assets(self, project_name: str, table: str, entries: dict[str, dict]) -> dict[str, Any]:
        """按 table（characters/scenes/props/products）+ name upsert 资产：不存在则新增、存在则改字段。

        在 `update_project` 的单一文件锁内完成 read-modify-write；apply 后、落盘前对结果
        project dict 做 payload 级结构校验，按**「不更坏」语义**裁决：仅当该 upsert 把原本
        合法的 project 改成非法时才 raise 且**不落盘**（mutation 抛错时 `update_project` 不执行
        atomic_write）；改前已非法（历史遗留脏数据，如空 `style`）则照常放行——否则带历史问题的
        项目会整条 patch_project 路径不可用（旧 `add_assets.py` 报告校验错误也不阻断写入）。
        与剧本写盘统一入口的 `_guard_no_worse` 同源。把「只能加」扩为「可改」。

        返回**诊断 dict**（不是 project 元数据）：``added``（新建条目名列表）、``merged``
        （合并已有条目名列表）、``dropped_fields``（被白名单丢弃的非允许字段，{name: [字段名]}）、
        ``dropped_legacy``（被剔除的历史字段如 type/importance，{name: [字段名]}）。caller
        （MCP tool 层）据此构造对 Agent 的明确反馈——silent drop 是设计意图（least privilege），
        但纯 silent 让 Agent 误以为 reference_image / sheet_field 写入成功；返回诊断让工具层
        把忽略原因明示给 Agent，避免 Agent 重复尝试同样会被丢的字段。
        """
        from lib.project.asset_derivatives import merge_agent_derivatives, normalize_agent_derivatives
        from lib.project.data_validator import DataValidator

        asset_type = self._resolve_asset_type(table)
        if not is_shape(entries, dict):
            raise ValueError(f"entries 必须是对象（dict），当前为 {type(entries).__name__}")
        if not entries:
            raise ValueError("entries 不能为空（至少需要一个 name → attrs 条目）")
        normalized_entries: dict[str, dict] = {}
        raw_keys_by_normalized: dict[str, str] = {}
        for raw_name, attrs in entries.items():
            try:
                name = validate_asset_name(raw_name)
            except ValueError as exc:
                raise ValueError(f"{table}: {exc}") from None
            if not is_shape(attrs, dict):
                raise ValueError(f"{table} '{name}' 的内容必须是对象")
            if name in normalized_entries:
                raise ValueError(
                    f"{table} 的 entries 含规范化后冲突的 name {name!r}："
                    f"原始键 {raw_keys_by_normalized[name]!r} 与 {raw_name!r} 在规范化（strip + NFC）后等价"
                )
            normalized_entries[name] = attrs
            raw_keys_by_normalized[name] = raw_name

        spec = ASSET_SPECS[asset_type]
        allowed_fields = spec.agent_writable_fields
        cleaned: dict[str, dict[str, Any]] = {}
        dropped_fields: dict[str, list[str]] = {}
        dropped_legacy: dict[str, list[str]] = {}
        for name, attrs in normalized_entries.items():
            legacy_keys = sorted(set(attrs) & self._LEGACY_ASSET_FIELDS)
            if legacy_keys:
                dropped_legacy[name] = legacy_keys

            entry_clean: dict[str, Any] = {}
            non_allowed: list[str] = []
            for k, v in self._strip_legacy_asset_fields(attrs).items():
                if k in allowed_fields:
                    entry_clean[k] = v
                else:
                    non_allowed.append(k)
                    logger.debug(
                        "upsert_assets: %s '%s' 的字段 %r 不在 Agent 可编辑白名单 %s,已忽略",
                        table,
                        name,
                        k,
                        sorted(allowed_fields),
                    )
            if non_allowed:
                dropped_fields[name] = sorted(non_allowed)
            if DERIVATIVES_FIELD in entry_clean:
                entry_clean[DERIVATIVES_FIELD] = normalize_agent_derivatives(
                    entry_clean[DERIVATIVES_FIELD], spec=spec, field_path=f"{table} {name!r}"
                )
            cleaned[name] = entry_clean

        added: list[str] = []
        merged: list[str] = []
        noop: list[str] = []

        def _mutate(project: dict) -> None:
            validator = DataValidator(str(self.projects_dir))
            before_errors = set(validator.validate_project_payload(project).errors)
            bucket = project.setdefault(spec.bucket_key, {})
            if not isinstance(bucket, dict):
                raise ValueError(f"project[{spec.bucket_key!r}] 必须是对象，当前为 {type(bucket).__name__}")
            for name, attrs in cleaned.items():
                match = find_project_asset_name(project, name)
                if match is not None and not match.is_entry(asset_type, name):
                    raise ProjectAssetNameConflictError(name, match, asset_type)
                key = match.name if match is not None else name
                existing = isinstance(bucket.get(key), dict)
                derivatives = attrs.get(DERIVATIVES_FIELD) or {}
                body_attrs = {k: v for k, v in attrs.items() if k != DERIVATIVES_FIELD}
                if existing and not body_attrs and not derivatives:
                    noop.append(name)
                    continue
                if existing:
                    bucket[key].update(body_attrs)
                    merged.append(name)
                else:
                    bucket[key] = self._build_asset_entry(asset_type, body_attrs.get("description", ""), body_attrs)
                    added.append(name)
                if derivatives:
                    merge_agent_derivatives(bucket[key], derivatives)
            after_errors = set(validator.validate_project_payload(project).errors)
            new_errors = after_errors - before_errors
            if new_errors:
                raise ValueError("project.json 结构校验失败: " + "; ".join(sorted(new_errors)))

        self.update_project(project_name, _mutate)
        return {
            "added": added,
            "merged": merged,
            "noop": noop,
            "dropped_fields": dropped_fields,
            "dropped_legacy": dropped_legacy,
        }

    def delete_asset(self, project_name: str, table: str, name: str) -> dict:
        """删除一个项目资产：条目、资产图、原图与参考音频、版本历史与名下衍生一起成为一条删除记录。

        资产条目拥有资产图清单登记的身份，登记留着会让清单指向不存在的资产，所以全部调用方共用这一处；
        project.json、版本记录与清单在同一个正式写入事务里改写，删除记录建不成时一起回滚。
        """

        from lib.project import asset_trash

        asset_type = self._resolve_asset_type(table)
        spec = ASSET_SPECS[asset_type]
        project_dir = self.get_project_path(project_name)
        deleted_name: str | None = None
        deleted_entry: dict[str, Any] = {}
        before: dict[str, bytes] = {}

        def _mutate(project: dict) -> None:
            nonlocal deleted_name
            bucket = project.get(spec.bucket_key)
            key = resolve_asset_key(bucket, name)
            if not isinstance(bucket, dict) or key is None:
                raise KeyError(f"{spec.label_zh} '{name}' 不存在")
            before.update(asset_trash.state_before(project_dir))
            deleted_name = key
            entry = bucket[key]
            if isinstance(entry, dict):
                deleted_entry.update(entry)
            del bucket[key]

        def _trash(_project_file: Path) -> None:
            if deleted_name is None:  # pragma: no cover - mutate contract
                raise RuntimeError("asset deletion did not resolve a canonical identity")
            asset_trash.trash_asset(project_dir, spec, deleted_name, deleted_entry, before)

        return self.update_project(
            project_name, _mutate, on_commit=_trash, formal_paths=asset_trash.state_paths(project_dir)
        )

    def preview_asset_deletion(self, project_name: str, table: str, name: str) -> AssetDeletionPreview:
        """删除资产前的引用预览（只读）：剧本与草稿里有多少处引用会在删除后悬空。

        删除本身不改写这些引用（见 :meth:`delete_asset`），悬空引用要到生成时才被拦下；预览是提前
        告诉用户的唯一机会。扫描借用重命名的同一套改写，引用数与重命名预览一致，衍生引用
        （``角色/衍生``）随本体一并计入。

        Raises:
            FileNotFoundError: 项目不存在。
            KeyError: 资产不存在。
        """
        asset_type = self._resolve_asset_type(table)
        spec = ASSET_SPECS[asset_type]
        if not self.project_exists(project_name):
            raise FileNotFoundError(f"项目不存在: {project_name}")
        with self._asset_cascade_locks(project_name) as (script_files, draft_files):
            bucket = self._read_project_raw_unlocked(project_name).get(spec.bucket_key)
            key = resolve_asset_key(bucket, name)
            if key is None:
                raise KeyError(f"{spec.label_zh} '{name}' 不存在")
            scan = self._scan_asset_references(
                project_name, script_files, draft_files, asset_type, key, _DELETION_SCAN_TARGET
            )
        by_episode: Counter[int] = Counter()
        for episode_dir, count in scan.episode_references.items():
            episode = self.filename_episode(episode_dir)
            if episode is not None:
                by_episode[episode] += count
        return AssetDeletionPreview(
            table=table,
            name=key,
            references=scan.references,
            episodes=tuple(
                AssetEpisodeReferences(episode=episode, references=count)
                for episode, count in sorted(by_episode.items())
            ),
        )

    def preview_asset_derivative_deletion(
        self, project_name: str, asset_type: str, entry_name: str, derivative_name: str
    ) -> AssetDeletionPreview:
        """删除角色衍生前的引用预览（只读）：统计剧本与草稿中指向 ``本体名/衍生名`` 的引用数与受影响集。"""
        from lib.project.asset_derivatives import resolve_derivative_target

        spec = ASSET_SPECS[asset_type]
        if not self.project_exists(project_name):
            raise FileNotFoundError(f"项目不存在: {project_name}")
        with self._asset_cascade_locks(project_name) as (script_files, draft_files):
            project = self._read_project_raw_unlocked(project_name)
            target = resolve_derivative_target(project, entry_name, derivative_name)
            ref = derivative_reference(target.owner_key, target.derivative_key)
            scan = self._scan_asset_references(
                project_name, script_files, draft_files, asset_type, ref, _DELETION_SCAN_TARGET
            )
        by_episode: Counter[int] = Counter()
        for episode_dir, count in scan.episode_references.items():
            episode = self.filename_episode(episode_dir)
            if episode is not None:
                by_episode[episode] += count
        return AssetDeletionPreview(
            table=spec.bucket_key,
            name=ref,
            references=scan.references,
            episodes=tuple(
                AssetEpisodeReferences(episode=episode, references=count)
                for episode, count in sorted(by_episode.items())
            ),
        )

    @classmethod
    def _resolve_asset_type(cls, table: str) -> str:
        """bucket_key → 资产类型；未知表名抛 ValueError（message 列出合法取值）。"""
        return resolve_asset_type(table)

    @classmethod
    def _strip_legacy_asset_fields(cls, attrs: dict) -> dict:
        """剔除旧式 type/importance 字段（schema 演进遗留），返回新 dict。"""
        return {k: v for k, v in attrs.items() if k not in cls._LEGACY_ASSET_FIELDS}

    _RENAME_DRAFT_FILENAMES = frozenset(
        {
            *SCRIPT_PLAN_FILENAMES.values(),
            REFERENCE_VIDEO_SCRIPT_PLAN_FILENAME,
        }
    )

    @contextmanager
    def _asset_cascade_locks(self, project_name: str) -> Generator[tuple[list[str], list[Path]]]:
        """持有级联改写全部剧本与草稿所需的锁，产出 ``(剧本文件名, 草稿路径)``。

        锁序为规划文件（按路径排序）→ 剧本（按文件名排序）→ 项目。持规划锁后才枚举剧本，
        以纳入并发确认新建的正式剧本。若取锁期间文件集合变化，释放全部锁后重新取锁。
        """
        project_dir = self.get_project_path(project_name)
        assert_project_dir_schema_compatible(project_dir, project_name=project_name)
        drafts_root = project_dir / "drafts"

        def current_drafts() -> list[Path]:
            return sorted(p for p in drafts_root.glob("episode_*/*.json") if p.name in self._RENAME_DRAFT_FILENAMES)

        while True:
            with ExitStack() as stack:
                draft_files = current_drafts()
                for path in draft_files:
                    stack.enter_context(self.file_lock(path))
                script_files = self._canonical_episode_scripts(project_name)
                for filename in script_files:
                    stack.enter_context(self._script_lock(project_name, filename))
                stack.enter_context(self._project_lock(project_name))
                if draft_files == current_drafts() and script_files == self._canonical_episode_scripts(project_name):
                    # 片场写入也持剧本锁与项目锁；取齐后只选绑定仍有效的草稿，不锁或改写历史快照。
                    draft_files.extend(store.path for store, _ in bound_drafts(project_dir, project_name))
                    yield script_files, draft_files
                    return

    @staticmethod
    def _artifact_manifest_adapter(project_dir: Path):
        """项目已有产物清单时给出它的适配器，没有则 ``None``（改名不凭空建清单）。"""
        from lib.artifacts.artifact_manifest import MANIFEST_FILENAME, ProjectArtifactManifestAdapter

        manifest_path = project_dir / MANIFEST_FILENAME
        if manifest_path.exists() or manifest_path.is_symlink():
            return ProjectArtifactManifestAdapter(project_dir)
        return None

    def _scan_asset_references(
        self,
        project_name: str,
        script_files: Sequence[str],
        draft_files: Sequence[Path],
        asset_type: str,
        old_name: str,
        new_name: str,
    ) -> _AssetReferenceScan:
        """在 ``_asset_cascade_locks`` 内把剧本与草稿里指向 *old_name* 的引用改写为 *new_name*（只改内存载荷）。

        重命名的预览与执行、删除前的引用预览共用这一次扫描，三者的引用数因此一致。
        """
        scan = _AssetReferenceScan()
        for filename in script_files:
            script, _migrated = self._read_script_unlocked(project_name, filename)
            before = copy.deepcopy(script)
            changes = rewrite_payload_references(script, asset_type, old_name, new_name)
            if changes:
                scan.scripts.append((filename, script, before))
                scan.episode_references[Path(filename).stem] += changes
        for path in draft_files:
            payload = load_json_or_none(path)
            if not isinstance(payload, dict):
                continue
            fingerprint = canonical_json_digest(payload)
            changes = rewrite_payload_references(payload, asset_type, old_name, new_name)
            if changes:
                scan.drafts.append((path, payload, fingerprint))
                episode_dir = f"episode_{path.parent.name}" if path.parent.name.isdigit() else path.parent.name
                scan.episode_references[episode_dir] += changes
        return scan

    def _write_cascade_drafts(
        self, project_dir: Path, project: dict, changed_drafts: Sequence[tuple[Path, dict, str]]
    ) -> None:
        self._carry_script_plan_confirmations(project_dir, project, changed_drafts)
        for path, payload, _fingerprint in changed_drafts:
            if path.parent.name.isdigit():
                # 仍持项目和剧本锁。旧剧本刚补创建时间时，写剧本已迁移过令牌，不能用扫描时的旧值覆盖。
                current = load_json_or_none(path)
                if not isinstance(current, dict) or current.get("revision") != payload["revision"] - 1:
                    raise ValueError(f"导演台草稿已变化：{path.name}")
                payload["binding_token"] = current["binding_token"]
            atomic_write_json(path, payload)

    def _carry_script_plan_confirmations(
        self, project_dir: Path, project: dict, changed_drafts: Sequence[tuple[Path, dict, str]]
    ) -> None:
        """级联改写只换资产的名字，不改规划内容：确认的恰是改写前内容的集，确认指纹随之平移。

        ``changed_drafts`` 是 ``(路径, 改写后载荷, 改写前指纹)``，指纹与确认记录同一口径（整份 JSON 的
        规范化哈希，见 ``content_fingerprint_of_data``）；只有各集的正式脚本规划参与确认判定。
        ``project`` 是将随这批改写提交的 project.json 载荷。不平移时确认指纹与改写后的规划对不上，
        用户只改了个名字，那一集就退回待确认、被引向覆盖正式脚本的确认操作。
        """
        from lib.script.script_review import (
            carry_confirmation_through_migration,
            content_fingerprint_of_data,
            script_plan_path,
        )

        for path, payload, before in changed_drafts:
            episode = self.filename_episode(path.parent.name)
            if episode is not None and script_plan_path(project_dir, project, episode) == path:
                carry_confirmation_through_migration(project, episode, before, content_fingerprint_of_data(payload))

    def rename_asset(
        self, project_name: str, table: str, old_name: str, new_name: str, *, dry_run: bool = False
    ) -> AssetRenameReport:
        """资产级联重命名的单一事务入口（UI 与 Agent 共用，见 docs/adr/0057）。

        在「规划文件锁 → 剧本锁 → 项目锁」内一次完成：扫描全部剧集
        剧本与 script_plan 草稿的名称引用、规划关联文件迁移、对 project.json 变更做「不更坏」
        结构校验；``dry_run=True`` 时到此为止只返回影响报告（预览与执行共用同一套扫描，
        数字必然一致），否则按 剧本 → 草稿 → 关联文件 → 版本历史 → project.json →
        Artifact Manifest 的顺序落盘。Manifest 以整份文件的一次 CAS 最后重键；若进程在
        project.json 提交后退出，重跑同一次重命名会凭旧 claim 与新项目绑定完成剩余 CAS。
        锁获取顺序与
        ``locked_episode_script`` 的 脚本锁 → 项目锁 一致，避免 ABBA 死锁。

        Raises:
            ValueError: table 未知或新名非法（``validate_asset_name``）/ 结构校验失败。
            AssetRenameNotFoundError: 旧名不存在（message 含幂等恢复提示）。
            AssetRenameConflictError: 新名与既有同类型资产归一化判定冲突。
            AssetRenameFileCollisionError: 某个关联文件的迁移目标已被孤儿文件占用。
            AssetRenameHistoryCollisionError: 新名下已有属于别的资产的版本历史。
        """
        from lib.artifacts.version_manager import VersionManager
        from lib.project.asset_derivative_rename import (
            owner_derivative_renames,
            plan_derivative_sheet_relocation,
            rewrite_derivative_sheet_paths,
        )
        from lib.project.data_validator import DataValidator

        asset_type = self._resolve_asset_type(table)
        spec = ASSET_SPECS[asset_type]
        new_clean = validate_asset_name(new_name)
        if not self.project_exists(project_name):
            raise FileNotFoundError(f"项目不存在: {project_name}")
        project_dir = self.get_project_path(project_name)

        with self._asset_cascade_locks(project_name) as (script_files, draft_files):
            project = self._read_project_raw_unlocked(project_name)
            bucket = project.get(spec.bucket_key)
            from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifest

            manifest_adapter = self._artifact_manifest_adapter(project_dir)

            def _plan_manifest_rekey(
                source_name: str,
                target_name: str,
                source_sheet: object,
                target_sheet: object,
            ):
                if manifest_adapter is None:
                    return None
                path_rewrites = (
                    {source_sheet: target_sheet}
                    if isinstance(source_sheet, str)
                    and source_sheet
                    and isinstance(target_sheet, str)
                    and target_sheet
                    and source_sheet != target_sheet
                    else {}
                )
                return ArtifactManifest(manifest_adapter).plan_entry_rekey(
                    ArtifactKey.asset_sheet(asset_type, source_name),
                    ArtifactKey.asset_sheet(asset_type, target_name),
                    artifact_path_rewrites=path_rewrites,
                )

            old_key = resolve_asset_key(bucket, old_name)
            if old_key is None:
                completed_key = resolve_asset_key(bucket, new_clean)
                if completed_key is not None:
                    completed_entry = bucket.get(completed_key) if isinstance(bucket, dict) else None
                    source_claim = (
                        manifest_adapter.get_entry(ArtifactKey.asset_sheet(asset_type, normalize_asset_name(old_name)))
                        if manifest_adapter is not None
                        else None
                    )
                    target_sheet = (
                        completed_entry.get(spec.sheet_field) if isinstance(completed_entry, Mapping) else None
                    )
                    if source_claim is not None and isinstance(target_sheet, str) and target_sheet:
                        recovery_plan = _plan_manifest_rekey(
                            normalize_asset_name(old_name),
                            completed_key,
                            source_claim.artifact_path,
                            target_sheet,
                        )
                        if not dry_run:
                            assert recovery_plan is not None
                            recovery_plan.commit()
                        return AssetRenameReport(
                            table=table,
                            old_name=normalize_asset_name(old_name),
                            new_name=completed_key,
                            episodes=0,
                            references=0,
                            files=0,
                            dry_run=dry_run,
                        )
                hint = (
                    "；新名已存在于资产表——可能上次重命名已成功（级联重命名可安全重试）"
                    if completed_key is not None
                    else ""
                )
                raise AssetRenameNotFoundError(f"{table} 中不存在名为 {old_name!r} 的资产{hint}")
            conflict_key = resolve_asset_key(bucket, new_clean)
            if conflict_key is not None and conflict_key != old_key:
                raise AssetRenameConflictError(conflict_key)
            ensure_project_asset_name_available(
                project,
                new_clean,
                requested_asset_type=asset_type,
                exclude_asset_type=asset_type,
                exclude_name=old_key,
            )

            scan = self._scan_asset_references(project_name, script_files, draft_files, asset_type, old_key, new_clean)
            changed_scripts = scan.scripts
            changed_drafts = scan.drafts

            moves = plan_asset_file_renames(project_dir, spec, old_key, new_clean)
            version_manager = VersionManager(project_dir)
            version_files = version_manager.rename_resource(spec.bucket_key, old_key, new_clean, dry_run=True)
            derivative_renames = (
                owner_derivative_renames(project[spec.bucket_key][old_key]) if spec.supports_derivatives else ()
            )
            derivatives = plan_derivative_sheet_relocation(
                project_dir,
                manifest_adapter=manifest_adapter,
                old_owner=old_key,
                new_owner=new_clean,
                renames=derivative_renames,
            )

            mutated = copy.deepcopy(project)
            validator = DataValidator(str(self.projects_dir))
            before_errors = _rename_agnostic_errors(validator.validate_project_payload(mutated), old_key, new_clean)
            entry = rekey_equivalent_entries(mutated[spec.bucket_key], old_key, new_clean)
            if isinstance(entry, dict):
                bind_original_image_paths(project_dir, spec, old_key, entry)
                rewrite_entry_paths(entry, spec, old_key, new_clean)
                if ALIASES_FIELD in spec.extra_list_fields:
                    record_asset_aliases(entry, (old_key,), asset_name=new_clean)
                rewrite_derivative_sheet_paths(
                    entry, old_owner=old_key, new_owner=new_clean, renames=derivative_renames
                )
            if self._requires_unique_asset_namespace(mutated):
                ensure_project_asset_namespace(mutated)
            after_errors = _rename_agnostic_errors(validator.validate_project_payload(mutated), old_key, new_clean)
            new_errors = {after_errors[fingerprint] for fingerprint in after_errors.keys() - before_errors.keys()}
            if new_errors:
                raise ValueError("project.json 结构校验失败: " + "; ".join(sorted(new_errors)))

            manifest_rekey_plan = None
            if manifest_adapter is not None:
                source_asset_entry = project[spec.bucket_key][old_key]
                old_sheet = (
                    source_asset_entry.get(spec.sheet_field) if isinstance(source_asset_entry, Mapping) else None
                )
                new_sheet = entry.get(spec.sheet_field) if isinstance(entry, Mapping) else None
                manifest_rekey_plan = _plan_manifest_rekey(old_key, new_clean, old_sheet, new_sheet)

            report = AssetRenameReport(
                table=table,
                old_name=old_key,
                new_name=new_clean,
                episodes=len(scan.episode_references),
                references=scan.references,
                files=len(moves) + version_files + derivatives.files,
                dry_run=dry_run,
            )
            if dry_run:
                return report

            for filename, script, before in changed_scripts:
                self._write_script_unlocked(
                    project_name,
                    script,
                    filename,
                    sync_project=False,
                    before=before,
                    composition_write=True,
                )
            self._write_cascade_drafts(project_dir, mutated, changed_drafts)
            self._rename_grid_references(
                project_dir, asset_type, ((old_key, new_clean),), moves=(*moves, *derivatives.moves)
            )
            from lib.material.project_media import get_unversioned_media_locator, relocate_unversioned_media

            for src, dst in moves:
                src_rel = src.relative_to(project_dir).as_posix()
                dst_rel = dst.relative_to(project_dir).as_posix()
                if get_unversioned_media_locator(project_dir, src_rel) is not None:
                    relocate_unversioned_media(project_dir, src_rel, dst_rel)
                elif src.exists():
                    track_write(src, dst)
                    os.replace(src, dst)
            version_manager.rename_resource(spec.bucket_key, old_key, new_clean)
            derivatives.relocate()
            self._touch_metadata(mutated)
            project_file = self._get_project_file_path(project_name)
            with formal_write_transaction(project_file):
                atomic_write_json(project_file, mutated)
                if manifest_rekey_plan is not None:
                    manifest_rekey_plan.commit()
                derivatives.commit_manifest()

        emit_project_change_hint(project_name, changed_paths=[self.PROJECT_FILE])
        return report

    @staticmethod
    def _rename_grid_references(
        project_dir: Path,
        asset_type: str,
        renames: Sequence[tuple[str, str]],
        *,
        moves: Iterable[tuple[Path, Path]],
    ) -> None:
        """宫格记录冻结的参考图随改名改写名字与路径（规则见 ``rewrite_grid_reference_images``）。

        *renames* 是本次改写的（旧引用名 → 新引用名）：改名与衍生改名各一对，资产合并是每个随图迁到
        保留方名下的衍生一对。在文件迁移之前写：中途失败重跑同一次改名或合并时，已改写的记录不再命中
        旧名，未改写的记录对应的文件迁移也还在规划里，两种情况都能收敛。读不出的记录原样留下。
        """
        from lib.script.grid.grid_manager import GridManager

        grids_dir = project_dir / "grids"
        if not grids_dir.is_dir():
            return
        path_rewrites = {
            unicodedata.normalize("NFC", src.relative_to(project_dir).as_posix()): dst.relative_to(
                project_dir
            ).as_posix()
            for src, dst in moves
        }

        def rewrite(grid: GridGeneration) -> int:
            return sum(
                rewrite_grid_reference_images(
                    grid.reference_images or [], asset_type, old_name, new_name, path_rewrites
                )
                for old_name, new_name in renames
            )

        def mutate(grid: GridGeneration) -> None:
            rewrite(grid)

        manager = GridManager(project_dir)
        for record in sorted(grids_dir.glob("grid_*.json")):
            grid_id = record.name.removesuffix(".json")
            try:
                grid = manager.get(grid_id)
            except OSError, KeyError, TypeError, ValueError:
                continue
            if grid is not None and rewrite(grid):
                manager.update(grid_id, mutate, ignore_invalid=True)

    def rename_asset_derivative(
        self, asset_type: str, project_name: str, entry_name: str, old_name: str, new_name: str
    ) -> dict:
        """衍生改名的级联事务：本体条目内的衍生表 key，加上全部剧本 / 草稿里的 ``本体名/旧衍生名``。

        与 :meth:`rename_asset` 同一把锁序（规划文件 → 剧本 → 项目）与同一套引用改写
        （``rewrite_payload_references``，旧名传 ``本体名/旧衍生名``）：衍生共享本体的名字与
        身份，引用形态只多一段（见 ``docs/adr/0072``），没有理由让它走另一条改写口径。
        返回改名后的本体条目。

        Raises:
            FileNotFoundError: 项目不存在。
            KeyError: 本体条目不存在。
            AssetRenameNotFoundError: 该本体下没有这个衍生。
            AssetRenameConflictError: 新衍生名已被同一本体下的另一个衍生占用（只差大小写也算）。
            ValueError: 新名非法（``validate_asset_name``）或条目结构不是对象。
        """
        from lib.project.asset_derivative_rename import plan_derivative_sheet_relocation, rewrite_derivative_sheet_paths
        from lib.project.asset_derivatives import find_derivative_name

        spec = ASSET_SPECS[asset_type]
        new_clean = validate_asset_name(new_name)
        if not self.project_exists(project_name):
            raise FileNotFoundError(f"项目不存在: {project_name}")
        project_dir = self.get_project_path(project_name)

        with self._asset_cascade_locks(project_name) as (script_files, draft_files):
            project = self._read_project_raw_unlocked(project_name)
            bucket = project.get(spec.bucket_key)
            base_key = resolve_asset_key(bucket, entry_name)
            if not isinstance(bucket, dict) or base_key is None:
                raise KeyError(entry_name)
            entry = bucket[base_key]
            if not isinstance(entry, dict):
                raise ValueError(f"project asset {spec.bucket_key}/{base_key} must be an object")
            table = entry.get(DERIVATIVES_FIELD)
            if not isinstance(table, dict):
                raise AssetRenameNotFoundError(f"{base_key} 没有登记任何衍生")
            old_key = resolve_asset_key(table, old_name)
            if old_key is None:
                raise AssetRenameNotFoundError(f"{base_key} 下不存在名为 {old_name!r} 的衍生")
            taken = find_derivative_name(table, new_clean, exclude=old_key)
            if taken is not None:
                raise AssetRenameConflictError(taken)

            old_reference = derivative_reference(base_key, old_key)
            new_reference = derivative_reference(base_key, new_clean)

            changed_scripts: list[tuple[str, dict, dict]] = []
            for filename in script_files:
                script, _migrated = self._read_script_unlocked(project_name, filename)
                before = copy.deepcopy(script)
                if rewrite_payload_references(script, asset_type, old_reference, new_reference):
                    changed_scripts.append((filename, script, before))
            changed_drafts: list[tuple[Path, dict, str]] = []
            for path in draft_files:
                payload = load_json_or_none(path)
                if not isinstance(payload, dict):
                    continue
                fingerprint = canonical_json_digest(payload)
                if rewrite_payload_references(payload, asset_type, old_reference, new_reference):
                    changed_drafts.append((path, payload, fingerprint))

            relocation = plan_derivative_sheet_relocation(
                project_dir,
                manifest_adapter=self._artifact_manifest_adapter(project_dir),
                old_owner=base_key,
                new_owner=base_key,
                renames=((old_key, new_clean),),
            )

            rekey_equivalent_entries(table, old_key, new_clean)
            rewrite_derivative_sheet_paths(
                entry, old_owner=base_key, new_owner=base_key, renames=((old_key, new_clean),)
            )

            for filename, script, before in changed_scripts:
                self._write_script_unlocked(
                    project_name,
                    script,
                    filename,
                    sync_project=False,
                    before=before,
                    composition_write=True,
                )
            self._write_cascade_drafts(project_dir, project, changed_drafts)
            self._rename_grid_references(
                project_dir, asset_type, ((old_reference, new_reference),), moves=relocation.moves
            )
            relocation.relocate()
            self._touch_metadata(project)
            project_file = self._get_project_file_path(project_name)
            with formal_write_transaction(project_file):
                atomic_write_json(project_file, project)
                relocation.commit_manifest()
            result = dict(entry)

        emit_project_change_hint(project_name, changed_paths=[self.PROJECT_FILE])
        return result

    def merge_asset(
        self,
        project_name: str,
        table: str,
        source_name: str,
        target_name: str,
        *,
        as_derivative: bool = False,
        dry_run: bool = False,
    ) -> AssetMergeReport:
        """资产合并的单一事务入口（UI 与 Agent 共用）：把被并方并入同类型的保留方。

        与 :meth:`rename_asset` 同一组锁、同一套「先扫描、再落盘」：全部剧集剧本与 script_plan 草稿里
        指向被并方的引用改指保留方（规则见 :mod:`lib.project.asset_merge`），保留方原样不动，只追加
        别名（并为本体）或衍生（并为衍生）。被并方的描述、资产图及版本历史、声音设置、原图与参考音频
        不并入，连同条目成为一条删除记录；它名下的衍生迁到保留方，与保留方已有衍生同名（只差大小写也算）的并入那个。
        ``dry_run=True`` 时只返回影响报告，预览与执行共用同一次扫描，数字必然一致。

        落盘顺序：剧本 → 草稿 → 衍生资产图搬迁 → 同一个正式写入事务里的 project.json、清单与被并方的删除记录。
        project.json 提交前中途失败时，重跑同一次合并即可收敛（已改写的引用不再计数）。

        Raises:
            ValueError: table 未知 / 结构校验失败。
            AssetMergeRejectedError: 类型不可合并、并入自己，或非角色并为衍生。
            AssetMergeNotFoundError: 被并方或保留方不存在。
            AssetRenameFileCollisionError: 迁移衍生资产图的目标已被孤儿文件占用。
            AssetRenameHistoryCollisionError: 迁移衍生的目标 id 下已有别的版本历史。
        """
        from lib.project import asset_trash
        from lib.project.asset_derivative_rename import (
            plan_derivative_sheet_relocation,
            rewrite_derivative_sheet_paths,
        )
        from lib.project.asset_derivatives import derivative_table, ensure_derivative_table
        from lib.project.asset_merge import (
            MERGEABLE_ASSET_TYPES,
            AssetMergeEpisodeImpact,
            AssetMergeNotFoundError,
            AssetMergeRejectedError,
            AssetMergeReport,
            DerivativeMergePlan,
            count_outdated_artifacts,
            current_artifact_probe,
            grid_merge_references,
            merge_payload_references,
            plan_derivative_merge,
            storyboard_reference_identities,
        )
        from lib.project.data_validator import DataValidator

        asset_type = self._resolve_asset_type(table)
        if asset_type not in MERGEABLE_ASSET_TYPES:
            raise AssetMergeRejectedError("type_not_mergeable", f"{table} 不支持合并")
        spec = ASSET_SPECS[asset_type]
        if as_derivative and not spec.supports_derivatives:
            raise AssetMergeRejectedError("derivative_needs_character", f"{table} 没有衍生，不能并为衍生")
        if not self.project_exists(project_name):
            raise FileNotFoundError(f"项目不存在: {project_name}")
        project_dir = self.get_project_path(project_name)

        with self._asset_cascade_locks(project_name) as (script_files, draft_files):
            project = self._read_project_raw_unlocked(project_name)
            bucket = project.get(spec.bucket_key)
            source = resolve_asset_key(bucket, asset_name_comparison_key(source_name))
            if not isinstance(bucket, dict) or source is None:
                raise AssetMergeNotFoundError(source_name)
            target = resolve_asset_key(bucket, asset_name_comparison_key(target_name))
            if target is None:
                raise AssetMergeNotFoundError(target_name)
            if source == target:
                raise AssetMergeRejectedError("same_asset", f"不能把 {source!r} 并入它自己")
            source_entry, target_entry = bucket[source], bucket[target]
            if not isinstance(source_entry, dict) or not isinstance(target_entry, dict):
                raise ValueError(f"project asset {spec.bucket_key} entries must be objects")

            derivative_plan = (
                plan_derivative_merge(source_entry, target_entry, source, as_derivative=as_derivative)
                if spec.supports_derivatives
                else DerivativeMergePlan()
            )

            impacts: dict[int, dict[str, int]] = {}

            def tally(episode: int | None, **counts: int) -> None:
                if episode is None:
                    return
                totals = impacts.setdefault(episode, {})
                for key, value in counts.items():
                    totals[key] = totals.get(key, 0) + value

            is_current = current_artifact_probe(project_dir)
            storyboard_identities = storyboard_reference_identities(project_dir, project, asset_type)
            carried_references = derivative_plan.carried_references(source, target)
            outdated_grid_ids, grid_reference_names = grid_merge_references(
                project_dir, asset_type, source, derivative_plan.folded
            )
            for new_reference, old_reference in carried_references.items():
                if old_reference in storyboard_identities:
                    storyboard_identities[new_reference] = storyboard_identities[old_reference]
            changed_scripts: list[tuple[str, dict, dict]] = []
            for filename in script_files:
                script, _migrated = self._read_script_unlocked(project_name, filename)
                before = copy.deepcopy(script)
                changes = merge_payload_references(
                    script, asset_type, source, target, as_derivative=as_derivative, derivatives=derivative_plan
                )
                if changes.total:
                    changed_scripts.append((filename, script, before))
                episode = self.canonical_script_episode(filename)
                storyboards, videos = (
                    count_outdated_artifacts(
                        before,
                        script,
                        asset_type,
                        episode,
                        is_current,
                        storyboard_identities=storyboard_identities,
                        carried_references=carried_references,
                        outdated_grid_ids=outdated_grid_ids,
                        grid_reference_names=grid_reference_names,
                    )
                    if episode is not None
                    else (0, 0)
                )
                if not changes.total and not storyboards and not videos:
                    continue
                tally(
                    episode,
                    script=changes.names,
                    speaker=changes.speakers,
                    prompt_text=changes.mentions,
                    storyboards=storyboards,
                    videos=videos,
                )
            changed_drafts: list[tuple[Path, dict, str]] = []
            for path in draft_files:
                payload = load_json_or_none(path)
                if not isinstance(payload, dict):
                    continue
                fingerprint = canonical_json_digest(payload)
                changes = merge_payload_references(
                    payload, asset_type, source, target, as_derivative=as_derivative, derivatives=derivative_plan
                )
                if not changes.total:
                    continue
                changed_drafts.append((path, payload, fingerprint))
                if path.parent.name.isdigit():
                    tally(int(path.parent.name), draft=changes.names)
                    continue
                tally(
                    self.filename_episode(path.parent.name),
                    script_plan=changes.names,
                    speaker=changes.speakers,
                    prompt_text=changes.mentions,
                )

            moved_pairs = tuple((name, name) for name in derivative_plan.moved)
            relocation = plan_derivative_sheet_relocation(
                project_dir,
                manifest_adapter=self._artifact_manifest_adapter(project_dir),
                old_owner=source,
                new_owner=target,
                renames=moved_pairs,
                carry_unlisted=False,
            )

            mutated = copy.deepcopy(project)
            validator = DataValidator(str(self.projects_dir))
            before_errors = _rename_agnostic_errors(validator.validate_project_payload(mutated), target, target)
            merged_bucket = mutated[spec.bucket_key]
            discarded = merged_bucket.pop(source)
            kept = merged_bucket[target]

            def string_aliases(entry: Mapping[str, Any]) -> list[str]:
                aliases = entry.get(ALIASES_FIELD)
                return [alias for alias in aliases if isinstance(alias, str)] if isinstance(aliases, list) else []

            aliases_before = set(string_aliases(kept))
            if not as_derivative:
                record_asset_aliases(kept, (source, *string_aliases(discarded)), asset_name=target)
            if derivative_plan.created is not None or derivative_plan.moved:
                derivatives = ensure_derivative_table(kept)
                if derivative_plan.created is not None:
                    description = discarded.get("description")
                    derivatives[derivative_plan.created] = {
                        "description": description if isinstance(description, str) else "",
                        spec.sheet_field: "",
                    }
                source_derivatives = derivative_table(discarded)
                for name in derivative_plan.moved:
                    derivatives[name] = copy.deepcopy(source_derivatives[name])
                rewrite_derivative_sheet_paths(kept, old_owner=source, new_owner=target, renames=moved_pairs)
            if self._requires_unique_asset_namespace(mutated):
                ensure_project_asset_namespace(mutated)
            after_errors = _rename_agnostic_errors(validator.validate_project_payload(mutated), target, target)
            new_errors = {after_errors[fingerprint] for fingerprint in after_errors.keys() - before_errors.keys()}
            if new_errors:
                raise ValueError("project.json 结构校验失败: " + "; ".join(sorted(new_errors)))

            report = AssetMergeReport(
                table=table,
                source=source,
                target=target,
                as_derivative=as_derivative,
                aliases_added=tuple(alias for alias in string_aliases(kept) if alias not in aliases_before),
                derivative_created=derivative_plan.created,
                derivatives_moved=derivative_plan.moved,
                derivatives_folded=derivative_plan.folded,
                episodes=tuple(
                    AssetMergeEpisodeImpact(episode=episode, **counts) for episode, counts in sorted(impacts.items())
                ),
                dry_run=dry_run,
            )
            if dry_run:
                return report

            state_before = asset_trash.state_before(project_dir)
            for filename, script, before in changed_scripts:
                self._write_script_unlocked(
                    project_name, script, filename, sync_project=False, before=before, composition_write=True
                )
            self._write_cascade_drafts(project_dir, mutated, changed_drafts)
            self._rename_grid_references(
                project_dir,
                asset_type,
                tuple((old_reference, new_reference) for new_reference, old_reference in carried_references.items()),
                moves=relocation.moves,
            )
            relocation.relocate()
            self._touch_metadata(mutated)
            project_file = self._get_project_file_path(project_name)
            with formal_write_transaction(*asset_trash.state_paths(project_dir)):
                atomic_write_json(project_file, mutated)
                relocation.commit_manifest()
                asset_trash.trash_asset(
                    project_dir,
                    spec,
                    source,
                    discarded,
                    state_before,
                    merged_into=target,
                    derivatives_moved=list(derivative_plan.moved),
                )

        emit_project_change_hint(project_name, changed_paths=[self.PROJECT_FILE])
        return report

    def _update_asset_sheet(
        self,
        asset_type: str,
        project_name: str,
        name: str,
        sheet_path: str,
        *,
        on_commit: Callable[[Path], None] | None = None,
    ) -> dict:
        """更新资产 sheet 字段路径。资产不存在抛 KeyError。

        通过 update_project 在单一文件锁内完成 read-modify-write，避免与并发 add /
        update 任务的 lost-update 竞态。
        """
        spec = ASSET_SPECS[asset_type]

        def _mutate(project):
            bucket = project.get(spec.bucket_key)
            key = resolve_asset_key(bucket, name)
            if not isinstance(bucket, dict) or key is None:
                raise KeyError(f"{spec.label_zh} '{name}' 不存在")
            bucket[key][spec.sheet_field] = sheet_path

        return self.update_project(project_name, _mutate, on_commit=on_commit)

    def install_asset_sheet_bytes(
        self,
        asset_type: str,
        project_name: str,
        name: str,
        sheet_path: str,
        content: bytes,
        *,
        on_commit: Callable[[Path], None] | None = None,
        require_asset: bool = False,
    ) -> dict | None:
        """Install sheet bytes after rechecking their asset under the project lock.

        Stable sheet paths may be uploaded before an asset definition exists.
        That case writes only unclaimed bytes while still holding the same lock
        used by asset creation. If the definition exists by the final check,
        the file, metadata pointer, and sidecar hook commit atomically instead.
        With ``require_asset`` a missing definition writes nothing: callers whose
        bytes belong to one existing asset (provider imports) must not leave a
        file behind once it has been deleted.
        """

        project_dir = self.get_project_path(project_name)
        target = safe_join(project_dir, sheet_path)
        project_file = self._get_project_file_path(project_name)
        spec = ASSET_SPECS[asset_type]

        with self._project_lock(project_name):
            project = self._read_project_raw_unlocked(project_name)
            bucket = project.get(spec.bucket_key)
            key = resolve_asset_key(bucket, name)
            if not isinstance(bucket, dict) or key is None:
                if require_asset:
                    return None
                with formal_write_transaction(target):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    atomic_write_bytes(target, content)
                return None

            entry = bucket[key]
            removed = removed_owned_original_images(
                project_dir, spec, key, entry, {**entry, spec.sheet_field: sheet_path}
            )

            def _mutate(locked_project: dict) -> None:
                locked_project[spec.bucket_key][key][spec.sheet_field] = sheet_path

            with formal_write_transaction(project_file, target), _retire_removed_originals(project_dir, removed):
                self._apply_project_mutation_unlocked(project_name, project, _mutate)
                atomic_write_json(project_file, project)
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target, content)
                if on_commit is not None:
                    on_commit(target)

        emit_project_change_hint(
            project_name,
            changed_paths=[self.PROJECT_FILE],
        )
        return project

    def _get_asset(self, asset_type: str, project_name: str, name: str) -> dict:
        """获取资产定义。不存在抛 KeyError。"""
        spec = ASSET_SPECS[asset_type]
        project = self.load_project(project_name)
        bucket = project.get(spec.bucket_key)
        key = resolve_asset_key(bucket, name)
        if not isinstance(bucket, dict) or key is None:
            raise KeyError(f"{spec.label_zh} '{name}' 不存在")
        return bucket[key]

    def _get_asset_path(self, asset_type: str, project_name: str, filename: str) -> Path:
        """获取资产文件在项目目录下的绝对路径。"""
        spec = ASSET_SPECS[asset_type]
        return self.get_project_path(project_name) / spec.subdir / filename

    def add_project_character(
        self,
        project_name: str,
        name: str,
        description: str,
        voice_style: str | None = None,
        character_sheet: str | None = None,
    ) -> dict:
        """
        向项目添加角色（项目级）

        Args:
            project_name: 项目名称
            name: 角色名称
            description: 角色描述
            voice_style: 声音风格
            character_sheet: 角色资产图路径

        Returns:
            更新后的项目元数据
        """
        name = validate_asset_name(name)

        def _mutate(project: dict) -> None:
            bucket = project["characters"]
            match = find_project_asset_name(project, name)
            if match is not None and not match.is_entry("character", name):
                raise ProjectAssetNameConflictError(name, match, "character")
            key = match.name if match is not None else name
            entry = self._build_asset_entry(
                "character",
                description,
                {"voice_style": voice_style or "", "character_sheet": character_sheet or ""},
            )
            previous = bucket.get(key)
            if isinstance(previous, dict):
                inherited = previous.get(DERIVATIVES_FIELD)
                if isinstance(inherited, dict):
                    entry[DERIVATIVES_FIELD] = inherited
            bucket[key] = entry

        return self.update_project(project_name, _mutate)

    def update_project_character_sheet(self, project_name: str, name: str, sheet_path: str) -> dict:
        """更新项目级角色资产图路径"""
        return self._update_asset_sheet("character", project_name, name, sheet_path)

    def update_character_reference_image(self, project_name: str, char_name: str, ref_path: str) -> dict:
        """
        更新角色的参考图路径

        Args:
            project_name: 项目名称
            char_name: 角色名称
            ref_path: 参考图相对路径

        Returns:
            更新后的项目数据
        """

        def _mutate(project: dict) -> None:
            key = resolve_asset_key(project.get("characters"), char_name)
            if key is None:
                raise KeyError(f"角色 '{char_name}' 不存在")
            project["characters"][key]["reference_image"] = ref_path

        return self.update_project(project_name, _mutate)

    def update_character_reference_audio(self, project_name: str, char_name: str, ref_path: str) -> dict:
        """
        更新角色的参考音频路径（空串表示清空）

        同时机械戳 ``voice_updated_at``（覆盖上传/清空两条路径），用于跟已生成片段的
        ``generated_assets.video_generated_at`` 比较，判定片段是否早于当前声音设置——
        无需额外「已关闭」布尔位，关闭态用 ``voice_notice_dismissed_at`` 时间戳与本字段
        比较即可自然表达「新版本」。

        另一处戳点在 ``server/routers/assets/assets.py::apply_to_project``：全局资产库批量导入
        在单次 update_project 内一并写 characters，走不通本方法，故就地戳同一字段。

        Args:
            project_name: 项目名称
            char_name: 角色名称
            ref_path: 参考音频相对路径

        Returns:
            更新后的项目数据
        """

        def _mutate(project: dict) -> None:
            self._set_character_reference_audio(project, char_name, ref_path)

        return self.update_project(project_name, _mutate)

    @staticmethod
    def _set_character_reference_audio(project: dict, char_name: str, ref_path: str) -> None:
        key = resolve_asset_key(project.get("characters"), char_name)
        if key is None:
            raise KeyError(f"角色 '{char_name}' 不存在")
        project["characters"][key]["reference_audio"] = ref_path
        project["characters"][key]["voice_updated_at"] = datetime.now(UTC).isoformat()

    def install_character_reference_audio(
        self,
        project_name: str,
        char_name: str,
        ref_path: str,
        content: bytes,
    ) -> dict:
        """Atomically install reference-audio bytes and point the character at them.

        Video currency selection hashes reference-audio bytes while holding the project lock.  Keeping every
        physical replacement in that same lock makes the project pointer and the bytes one coherent input snapshot.
        A replaced file with a different extension goes to the project trash inside the same commit.
        """

        project_dir = self.get_project_path(project_name)
        refs_audio_dir = project_dir / "characters" / "refs_audio"
        target = Path(self._safe_subpath(project_dir, ref_path))
        if os.path.realpath(target.parent) != os.path.realpath(refs_audio_dir):
            raise ValueError("reference audio target must be inside characters/refs_audio")
        stale: list[tuple[str, Path]] = []

        def _mutate(project: dict) -> None:
            key = resolve_asset_key(project.get("characters"), char_name)
            if key is None:
                raise KeyError(f"角色 '{char_name}' 不存在")
            old_audio = project["characters"][key].get("reference_audio")
            stale_audio = resolve_stale_reference_audio(project_dir, refs_audio_dir, old_audio, target)
            self._set_character_reference_audio(project, char_name, ref_path)
            if stale_audio is not None:
                stale.append((key, stale_audio))

        return self._update_project_with_files(
            project_name,
            _mutate,
            writes=[(content, target)],
            on_commit=lambda _file: self._trash_stale_reference_audio(project_dir, *stale[0]) if stale else None,
        )

    @staticmethod
    def _trash_stale_reference_audio(project_dir: Path, character: str, stale: Path) -> None:
        """Move the replaced or cleared audio to the project trash when it is the character's own file.

        Reference audio is owned by name and never shared, so a file under another name is not this character's to
        remove; the caller holds the lock.
        """

        rel = f"characters/refs_audio/{stale.name}"
        if owns_named_file(ASSET_SPECS["character"], character, rel) and stale.is_file() and not stale.is_symlink():
            from lib.project.media_trash import trash_reference_audio

            trash_reference_audio(project_dir, character, rel)

    def clear_character_reference_audio(self, project_name: str, char_name: str) -> dict:
        """Clear the reference and move the character's own audio file to the project trash in one commit."""

        project_dir = self.get_project_path(project_name)
        refs_audio_dir = project_dir / "characters" / "refs_audio"
        stale: list[tuple[str, Path]] = []

        def _mutate(project: dict) -> None:
            key = resolve_asset_key(project.get("characters"), char_name)
            if key is None:
                raise KeyError(f"角色 '{char_name}' 不存在")
            old_audio = project["characters"][key].get("reference_audio")
            stale_audio = resolve_audio_ref_path(
                project_dir,
                refs_audio_dir,
                old_audio if isinstance(old_audio, str) else None,
            )
            self._set_character_reference_audio(project, char_name, "")
            if stale_audio is not None:
                stale.append((key, stale_audio))

        return self.update_project(
            project_name,
            _mutate,
            on_commit=lambda _file: self._trash_stale_reference_audio(project_dir, *stale[0]) if stale else None,
        )

    def get_project_character(self, project_name: str, name: str) -> dict:
        """获取项目级角色定义"""
        return self._get_asset("character", project_name, name)

    def get_character_path(self, project_name: str, filename: str) -> Path:
        """获取角色资产图路径"""
        return self._get_asset_path("character", project_name, filename)

    def update_scene_sheet(self, project_name: str, name: str, sheet_path: str) -> dict:
        """更新场景资产图路径"""
        return self._update_asset_sheet("scene", project_name, name, sheet_path)

    def get_scene(self, project_name: str, name: str) -> dict:
        """获取场景定义"""
        return self._get_asset("scene", project_name, name)

    def get_scene_path(self, project_name: str, filename: str) -> Path:
        """获取场景资产图路径"""
        return self._get_asset_path("scene", project_name, filename)

    def update_prop_sheet(self, project_name: str, name: str, sheet_path: str) -> dict:
        """更新道具资产图路径"""
        return self._update_asset_sheet("prop", project_name, name, sheet_path)

    def get_prop(self, project_name: str, name: str) -> dict:
        """获取道具定义"""
        return self._get_asset("prop", project_name, name)

    def get_prop_path(self, project_name: str, filename: str) -> Path:
        """获取道具资产图路径"""
        return self._get_asset_path("prop", project_name, filename)

    def update_product_sheet(self, project_name: str, name: str, sheet_path: str) -> dict:
        """更新商品标准参考图（product sheet）路径"""
        return self._update_asset_sheet("product", project_name, name, sheet_path)

    def get_product(self, project_name: str, name: str) -> dict:
        """获取商品定义"""
        return self._get_asset("product", project_name, name)

    def get_product_path(self, project_name: str, filename: str) -> Path:
        """获取商品图片路径"""
        return self._get_asset_path("product", project_name, filename)

    def add_product_reference_image(self, project_name: str, product_name: str, ref_path: str) -> dict:
        """向商品的 reference_images 列表追加一张原图路径（已存在则不重复追加）。

        原图是商品保真的验收锚点，只增不改；删除/重排走资产 PATCH 通道。
        """

        def _mutate(project: dict) -> None:
            bucket = project.get("products")
            key = resolve_asset_key(bucket, product_name)
            if not isinstance(bucket, dict) or key is None:
                raise KeyError(f"商品 '{product_name}' 不存在")
            refs = bucket[key].setdefault("reference_images", [])
            if not isinstance(refs, list):
                raise ValueError(
                    f"products['{product_name}'].reference_images 必须是列表，当前为 {type(refs).__name__}"
                )
            if ref_path not in refs:
                refs.append(ref_path)

        return self.update_project(project_name, _mutate)

    @staticmethod
    def _build_asset_entry(asset_type: str, description: str, source: dict | None = None) -> dict:
        """按 ASSET_SPECS 构造新条目，见 :func:`lib.project.asset_types.build_asset_entry`。"""
        return build_asset_entry(asset_type, description, source)

    def add_character(self, project_name: str, name: str, description: str, voice_style: str = "") -> bool:
        """直接添加角色到 project.json；同类型已存在返回 False，跨类型冲突则抛错。"""
        entry = self._build_asset_entry("character", description, {"voice_style": voice_style})
        return self._add_asset("character", project_name, name, entry)

    def add_project_scene(self, project_name: str, name: str, description: str) -> bool:
        """直接添加场景到 project.json；同类型已存在返回 False，跨类型冲突则抛错。"""
        entry = self._build_asset_entry("scene", description)
        return self._add_asset("scene", project_name, name, entry)

    def add_prop(self, project_name: str, name: str, description: str) -> bool:
        """直接添加道具到 project.json；同类型已存在返回 False，跨类型冲突则抛错。"""
        entry = self._build_asset_entry("prop", description)
        return self._add_asset("prop", project_name, name, entry)

    def add_product(self, project_name: str, name: str, description: str, brand: str = "") -> bool:
        """直接添加商品到 project.json；同类型已存在返回 False，跨类型冲突则抛错。"""
        entry = self._build_asset_entry("product", description, {"brand": brand})
        return self._add_asset("product", project_name, name, entry)

    def add_characters_batch(self, project_name: str, characters: dict[str, dict]) -> int:
        """批量添加角色；同类型已存在的跳过，跨类型冲突时整批不落盘。"""
        entries = {
            name: self._build_asset_entry("character", data.get("description", ""), data)
            for name, data in characters.items()
        }
        return self._add_assets_batch("character", project_name, entries)

    def add_scenes_batch(self, project_name: str, scenes: dict[str, dict]) -> int:
        """批量添加场景；同类型已存在的跳过，跨类型冲突时整批不落盘。"""
        entries = {
            name: self._build_asset_entry("scene", data.get("description", ""), data) for name, data in scenes.items()
        }
        return self._add_assets_batch("scene", project_name, entries)

    def add_props_batch(self, project_name: str, props: dict[str, dict]) -> int:
        """批量添加道具；同类型已存在的跳过，跨类型冲突时整批不落盘。"""
        entries = {
            name: self._build_asset_entry("prop", data.get("description", ""), data) for name, data in props.items()
        }
        return self._add_assets_batch("prop", project_name, entries)

    def collect_reference_images(self, project_name: str, scene: dict) -> list[Path]:
        """
        收集场景所需的所有参考图

        Args:
            project_name: 项目名称
            scene: 场景字典

        Returns:
            参考图路径列表

        剧本里的资产名与资产桶 key 可能是 NFC/NFD 中的任一形态（登记闸口落 NFC，存量剧本
        与桶均无需迁移），索引前按 ``lib.project.asset_types`` 的比对坐标系归一。
        """
        project = self.load_project(project_name)
        project_dir = self.get_project_path(project_name)
        refs = []

        characters = normalize_asset_bucket(project.get("characters"))
        props = normalize_asset_bucket(project.get("props"))

        for char in scene.get("characters_in_scene", []):
            char_data = characters.get(normalize_asset_name(char), {})
            sheet = char_data.get("character_sheet")
            if sheet:
                sheet_path = project_dir / sheet
                if sheet_path.exists():
                    refs.append(sheet_path)

        for prop in scene.get("props_in_scene", []):
            prop_data = props.get(normalize_asset_name(prop), {})
            sheet = prop_data.get("prop_sheet")
            if sheet:
                sheet_path = project_dir / sheet
                if sheet_path.exists():
                    refs.append(sheet_path)

        return refs
