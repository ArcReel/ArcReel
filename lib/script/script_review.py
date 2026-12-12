"""脚本规划的确认状态、基线检查与写盘。"""

import enum
import logging
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from arcreel_market_core.validation_messages import ValidationMessage
from lib.episode.episode_paths import REFERENCE_VIDEO_SCRIPT_PLAN_FILENAME
from lib.infra.json_io import atomic_write_json, load_json_or_none
from lib.infra.validation_messages import default_translate
from lib.project.project_change_hints import emit_project_change_hint
from lib.project.project_manager import ProjectManager, find_episode
from lib.script.formal_script import (
    content_fingerprint,
    content_fingerprint_of_data,
    fingerprint_of_revision,
)
from lib.script.reference_video.duration_migration import migrate_unit_durations
from lib.script.script_plan_files import (
    STALE_SCRIPT_PLAN_REBUILT_REVISION_FIELD,
    STALE_SCRIPT_PLAN_REVISION_FIELD,
    apply_confirmation,
    carry_confirmation_through_migration,
    formal_script_plan_write_transaction,
    official_reference_script_plan_path,
    script_plan_kind,
    script_plan_path,
    script_plan_write_lock,
    stored_review,
)

if TYPE_CHECKING:
    from lib.artifacts.artifact_manifest import ArtifactBasis

logger = logging.getLogger(__name__)

ReviewStatus = Literal["not_applicable", "no_script_plan", "pending_review", "confirmed"]


def is_applicable(project: dict[str, Any]) -> bool:
    """gate 是否适用于该项目：拥有结构化 script_plan 变体（drama / narration / reference_video）。"""
    return script_plan_kind(project) is not None


class _UncheckedFingerprint(enum.Enum):
    """``write_script_plan_locked`` 的 ``expected_fingerprint`` 哨兵类型：区分「不做基线比对」与
    「基线是 None（写入方取基线时正式文件不存在）」——两者都要能表达，``None`` 只够表达后者。"""

    TOKEN = 0


UNCHECKED_FINGERPRINT = _UncheckedFingerprint.TOKEN


class ScriptPlanWriteConflict(Exception):
    """正式 script_plan 的乐观并发冲突：写入方的基线指纹与盘上现值不一致。

    携带盘上现值（``current_content``，非法 JSON 时 None）与两侧指纹，供编辑方渲染冲突报告、
    对照最新内容合并——单一写盘出口在锁内比对后抛出，后写方收到本异常而非静默覆盖先写方。
    """

    def __init__(self, *, expected: str | None, actual: str | None, current_content: dict[str, Any] | None):
        super().__init__(f"script_plan 并发冲突：基线指纹 {expected}，盘上现值指纹 {actual}")
        self.expected = expected
        self.actual = actual
        self.current_content = current_content


class ScriptPlanRebuildCompletionError(ValueError):
    """A stale script_plan rebuild cannot be recorded against the current ledger state."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code


def complete_stale_script_plan_rebuild(
    pm: ProjectManager,
    project_name: str,
    episode: int,
    expected_stale_revision: str | None,
) -> str:
    """Record preprocessing completion for a stale entry, including byte-identical rebuilds."""
    if isinstance(episode, bool) or episode < 1:
        raise ScriptPlanRebuildCompletionError("invalid_episode", "episode must be a positive integer")

    project_path = pm.get_project_path(project_name)
    committed: dict[str, str] = {}

    def _commit(project: dict[str, Any]) -> None:
        entry = find_episode(project, episode)
        if entry is None or entry.get("ledger_status") != "stale":
            raise ScriptPlanRebuildCompletionError("not_stale", "episode is not awaiting a stale script_plan rebuild")
        if STALE_SCRIPT_PLAN_REVISION_FIELD not in entry:
            raise ScriptPlanRebuildCompletionError("missing_baseline", "stale episode has no rebuild baseline")
        if entry.get(STALE_SCRIPT_PLAN_REVISION_FIELD) != fingerprint_of_revision(expected_stale_revision):
            raise ScriptPlanRebuildCompletionError(
                "baseline_conflict", "stale script_plan baseline changed; refresh workflow status"
            )
        path = script_plan_path(project_path, project, episode)
        revision = content_fingerprint(path) if path is not None else None
        if revision is None:
            raise ScriptPlanRebuildCompletionError("script_plan_missing", "rebuilt script_plan file is missing")
        entry[STALE_SCRIPT_PLAN_REBUILT_REVISION_FIELD] = revision
        committed["revision"] = revision

    pm.update_project(project_name, _commit)
    return committed["revision"]


def assert_base_fingerprint(path: Path, expected: str | _UncheckedFingerprint | None) -> None:
    """乐观并发比对：``expected`` 与 ``path`` 盘上现值不一致时抛 ``ScriptPlanWriteConflict``、不落盘。

    ``expected`` 是写入方取基线时的文件指纹（``None`` 表示彼时文件不存在），
    ``UNCHECKED_FINGERPRINT`` 跳过比对。三个 script_plan 变体共用本函数，比对语义只存在这一处。

    调用方须已持该路径的排他锁：比对与随后的写盘不在同一临界区内，比对就只是一次过期读。
    """
    if isinstance(expected, _UncheckedFingerprint):
        return
    actual = content_fingerprint(path)
    if expected == actual:
        return
    current = load_json_or_none(path)
    raise ScriptPlanWriteConflict(
        expected=expected,
        actual=actual,
        current_content=current if isinstance(current, dict) else None,
    )


def write_formal_script_plan_locked(
    project_path: Path,
    episode: int,
    path: Path,
    content: dict[str, Any],
    *,
    expected_fingerprint: str | _UncheckedFingerprint | None = UNCHECKED_FINGERPRINT,
    basis: ArtifactBasis | None = None,
    generated_from: dict[str, Any] | None = None,
    project_check: Callable[[dict[str, Any]], None] | None = None,
    project_update: Callable[[dict[str, Any]], None] | None = None,
    before_register: Callable[[], None] | None = None,
) -> bool:
    """任一变体正式 script_plan 的**单一写盘出口**：基线比对（OCC）→ 原子写 → 刷新产物清单。返回内容是否发生变化。

    调用方须已持有该文件的排他锁（``formal_script_plan_lock``，或同一路径的
    ``ProjectManager.file_lock``——锁不可重入，已在临界区内的调用方不能再套一层）。三个变体的
    全部写路径（Web 端保存、Agent 增量编辑、重生成、迁移回写）汇入本函数。
    """
    assert_base_fingerprint(path, expected_fingerprint)
    previous = load_json_or_none(path)
    changed = previous != content
    paths: tuple[Path, ...] = (path,)
    source_entry = find_episode(generated_from, episode) if generated_from is not None else None
    settle_stale = (
        source_entry is not None
        and source_entry.get("ledger_status") == "stale"
        and STALE_SCRIPT_PLAN_REVISION_FIELD in source_entry
    )
    if settle_stale or project_update is not None:
        paths += (project_path / "project.json",)

    def update_project(current: dict[str, Any]) -> None:
        if settle_stale:
            entry = find_episode(current, episode)
            if (
                not entry
                or entry.get("ledger_status") != "stale"
                or source_entry is None
                or entry.get(STALE_SCRIPT_PLAN_REVISION_FIELD) != source_entry[STALE_SCRIPT_PLAN_REVISION_FIELD]
            ):
                raise ScriptPlanRebuildCompletionError("baseline_conflict", "分集重建基线已变化")
            entry[STALE_SCRIPT_PLAN_REBUILT_REVISION_FIELD] = content_fingerprint_of_data(content)
        if project_update is not None:
            project_update(current)

    with formal_script_plan_write_transaction(
        project_path,
        episode,
        *paths,
        basis=basis,
        record_activity=changed,
        before_register=before_register,
    ):
        if project_check is not None:
            pm = ProjectManager.for_project_dir(project_path)
            project_check(pm.load_project(project_path.name))
        atomic_write_json(path, content)
        if settle_stale or project_update is not None:
            pm = ProjectManager.for_project_dir(project_path)
            pm.update_project_locked(project_path.name, update_project)
    if changed or basis is not None:
        emit_project_change_hint(project_path.name, changed_paths=[path.relative_to(project_path).as_posix()])
    return changed


def write_script_plan_locked(
    project_path: Path,
    episode: int,
    content: dict[str, Any],
    *,
    expected_fingerprint: str | _UncheckedFingerprint | None = UNCHECKED_FINGERPRINT,
    basis: ArtifactBasis | None = None,
) -> bool:
    """参考生视频正式 script_plan 的写盘出口（``write_formal_script_plan_locked`` 绑定该变体路径的具名入口）。"""
    return write_formal_script_plan_locked(
        project_path,
        episode,
        official_reference_script_plan_path(project_path, episode),
        content,
        expected_fingerprint=expected_fingerprint,
        basis=basis,
    )


def write_script_plan(
    project_path: Path,
    episode: int,
    content: dict[str, Any],
    *,
    expected_fingerprint: str | _UncheckedFingerprint | None = UNCHECKED_FINGERPRINT,
    basis: ArtifactBasis | None = None,
    before_lock: Callable[[], None] | None = None,
) -> bool:
    """Run the reference script_plan transaction under its per-path lock."""
    if before_lock is not None:
        before_lock()
    with script_plan_write_lock(project_path, episode):
        return write_script_plan_locked(
            project_path,
            episode,
            content,
            expected_fingerprint=expected_fingerprint,
            basis=basis,
        )


def review_status(project_path: Path, project: dict[str, Any], episode: int) -> ReviewStatus:
    """派生该集内容确认状态。

    - 无 script_plan（或 gate 不适用）：not_applicable / no_script_plan；
    - 有确认指纹：与 live script_plan 内容指纹一致 → confirmed，不一致（script_plan 改过）→ pending_review；
    - 无确认指纹：pending_review。正式脚本在场也一样——没有指纹就无从判断它出自眼前这份规划。
    """
    path = script_plan_path(project_path, project, episode)
    if path is None:
        return "not_applicable"
    live = content_fingerprint(path)
    if live is None:
        return "no_script_plan"
    return "confirmed" if _formal_script_plan_confirmed(project_path, project, episode, live) else "pending_review"


def _formal_script_plan_confirmed(project_path: Path, project: dict[str, Any], episode: int, live: str) -> bool:
    stored_fingerprint = stored_review(project, episode).get("fingerprint")
    if stored_fingerprint is not None:
        return stored_fingerprint == live
    return False


def formal_script_plan_confirmed(project_path: Path, project: dict[str, Any], episode: int) -> bool:
    """正式脚本规划是否就是已确认的那一份；是则只读，内容修改改在正式脚本上做。"""
    path = script_plan_path(project_path, project, episode)
    if path is None:
        return False
    live = content_fingerprint(path)
    return live is not None and _formal_script_plan_confirmed(project_path, project, episode, live)


def migrate_script_plan_draft_in_place(
    project_path: Path,
    content: object,
    *,
    episode: int,
    update_project: Callable[[Callable[[dict[str, Any]], None]], dict[str, Any]],
    supported_durations: Sequence[int] | None = None,
) -> tuple[dict[str, Any] | None, list[ValidationMessage]]:
    """对已读入内存的 script_plan 草稿就地做一次性时长收编迁移并回写；返回 ``(最新 project, warnings)``。

    调用方须持有正式脚本规划的文件锁；回写经单一写盘出口
    ``write_script_plan_locked``，与 Web 端保存 / 重拆分写盘同一把 per-path 锁。迁移是机械格式
    收编、不是内容编辑；同临界区读改写也无并发窗口，不做基线比对。
    未发生迁移时不回写，返回 ``(None, [])``。

    迁移多数情况下是机械格式收编，回写会让内容指纹漂移：经 ``update_project`` 在锁内把该集
    确认指纹平移到迁移后的值（``carry_confirmation_through_migration``），避免已确认分集仅因
    被加载就重新等待确认。``warnings`` 非空说明迁移按档位 / 结构区间 clamp 改写了实际时长取值——
    那是内容变更，不平移确认，已确认分集经指纹比对照常重新等待确认；从未存过指纹的集则显式记下
    迁移前内容的指纹，使其同样失配、等待确认。
    该标记的持久化不区分 dry-run 与真实生成：迁移幂等落盘后重试不再产生 warnings，只有落盘
    的标记能保证后续生成仍被内容确认阻塞。

    project 侧的确认标记先落盘、草稿后落盘：两次写之间中断时草稿仍是迁移前内容，下次加载
    重跑迁移即自愈。反序则草稿已丢失旧字段、重跑判 ``changed=False``，标记永久缺失。

    ``supported_durations`` 给定时（prompt_authoring 加载侧持有模型档位）收编结果直接取档；缺省
    （web gate 侧，能力解析是 async + DB、同步拿不到档位）只做结构区间 clamp。

    ``lib.script.script_generator.ScriptGenerator`` 与 ``server.services.project.script_review`` 的两处
    script_plan 读取入口共用本函数，迁移与确认平移的判断不各自重复。
    """
    if not isinstance(content, dict):
        return None, []
    before = content_fingerprint_of_data(content)
    changed, warnings = migrate_unit_durations(content.get("units"), supported_durations=supported_durations)
    for message in warnings:
        logger.warning(
            "script_plan 草稿 %s 时长收编迁移: %s",
            REFERENCE_VIDEO_SCRIPT_PLAN_FILENAME,
            message.render(default_translate),
        )
    if not changed:
        return None, []

    if warnings:

        def _invalidate_unconfirmed(p: dict[str, Any]) -> None:
            stored = stored_review(p, episode)
            if not stored.get("fingerprint"):
                apply_confirmation(p, episode, before, str(stored.get("confirmed_at") or ""))

        updated = update_project(_invalidate_unconfirmed)
    else:
        after = content_fingerprint_of_data(content)

        def _carry(p: dict[str, Any]) -> None:
            carry_confirmation_through_migration(p, episode, before, after)

        updated = update_project(_carry)

    write_script_plan_locked(project_path, episode, content)
    return updated, warnings
