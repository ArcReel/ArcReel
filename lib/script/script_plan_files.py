"""旧脚本规划文件的定位、锁与事务，以及项目中的关联记录。"""

from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from lib.artifacts.formal_write import formal_write_transaction, project_metadata_lock
from lib.episode.episode_paths import (
    REFERENCE_VIDEO_SCRIPT_PLAN_FILENAME,
    SCRIPT_PLAN_FILENAMES,
    episode_drafts_dir,
)
from lib.project import project_trash
from lib.project.project_activity import record_project_activity
from lib.project.project_manager import ProjectManager, find_episode, is_reference_video_project
from lib.script.formal_script import content_fingerprint, published_revision
from lib.script.script_plan_entries import ScriptPlanKind

if TYPE_CHECKING:
    from lib.artifacts.artifact_manifest import ArtifactBasis

REVIEW_FIELD = "script_plan_review"
STALE_SCRIPT_PLAN_REVISION_FIELD = "stale_script_plan_revision"
STALE_SCRIPT_PLAN_REBUILT_REVISION_FIELD = "stale_script_plan_rebuilt_revision"


def script_plan_spec_for_modes(
    content_mode: str | None,
    generation_mode: str | None,
) -> tuple[ScriptPlanKind | None, str | None]:
    """按创作类型与生成模式两轴解析 script_plan 变体与正式文件名；无结构化 script_plan（如 ad）时返回 (None, None)。

    工作流规则（``workflow_rules``）与内容确认闸门（``script_review``）共用本函数，保证规划器输出的
    ``script_plan_kind`` / ``required_artifact`` 与闸门校验路径始终同源。
    """
    if content_mode not in SCRIPT_PLAN_FILENAMES:
        return None, None
    if generation_mode == "reference_video":
        return "reference_video", REFERENCE_VIDEO_SCRIPT_PLAN_FILENAME
    return cast(ScriptPlanKind, content_mode), SCRIPT_PLAN_FILENAMES[content_mode]


def script_plan_kind(project: dict[str, Any]) -> ScriptPlanKind | None:
    """项目的 script_plan 变体；无结构化 script_plan 中间态（如 ad）时返回 None。

    reference_video 是 generation_mode 维度、跨 content_mode（narration / drama 均可），按项目
    生成模式优先判定；否则按 content_mode 落 drama / narration。content_mode 非
    SCRIPT_PLAN_FILENAMES 成员（ad）即无 script_plan，reference_video 亦不适用。变体由项目两轴唯一决定，
    不随集号变化。
    """
    content_mode = project.get("content_mode")
    generation_mode = "reference_video" if is_reference_video_project(project) else "storyboard"
    kind, _filename = script_plan_spec_for_modes(
        content_mode if isinstance(content_mode, str) else None,
        generation_mode,
    )
    return kind


def script_plan_path(project_path: Path, project: dict[str, Any], episode: int) -> Path | None:
    """该集结构化 script_plan 中间态文件路径；不适用 gate 时返回 None。"""
    content_mode = project.get("content_mode")
    generation_mode = "reference_video" if is_reference_video_project(project) else "storyboard"
    _kind, filename = script_plan_spec_for_modes(
        content_mode if isinstance(content_mode, str) else None,
        generation_mode,
    )
    if filename is None:
        return None
    return episode_drafts_dir(project_path, episode) / filename


def mark_ledger_stale(project_path: Path, project: dict[str, Any], entry: dict[str, Any], episode: int) -> None:
    """把一集的集规划状态标为 stale，以当前 script_plan 的内容指纹为重建基线。

    已是 stale 的集再次被改动时重设基线，并清掉上一轮的重建完成记录。
    """
    entry["ledger_status"] = "stale"
    path = script_plan_path(project_path, project, episode)
    entry[STALE_SCRIPT_PLAN_REVISION_FIELD] = content_fingerprint(path) if path is not None else None
    entry.pop(STALE_SCRIPT_PLAN_REBUILT_REVISION_FIELD, None)


def stale_episode_plan(
    project_path: Path, project: dict[str, Any], number: int, entry: Mapping[str, Any]
) -> tuple[bool, str | None]:
    """集规划状态为 stale 且脚本规划尚未重建：返回 ``(是否 stale, 重建基线 revision)``。

    重建完成（正式 script_plan 已不是 stale 时的那一份，或已显式记下重建完成）后按常规内容陈述。
    """
    if entry.get("ledger_status") != "stale":
        return False, None
    if STALE_SCRIPT_PLAN_REVISION_FIELD not in entry:
        return True, None
    stale_revision = entry.get(STALE_SCRIPT_PLAN_REVISION_FIELD)
    rebuilt_revision = entry.get(STALE_SCRIPT_PLAN_REBUILT_REVISION_FIELD)
    path = script_plan_path(project_path, project, number)
    live_revision = content_fingerprint(path) if path is not None else None
    if live_revision is None or (live_revision == stale_revision and rebuilt_revision != live_revision):
        return True, published_revision(stale_revision) if isinstance(stale_revision, str) else None
    return False, None


def official_reference_script_plan_path(project_path: Path, episode: int) -> Path:
    """该集参考生视频正式 script_plan 的路径（``drafts/episode_N/script_plan_reference_units.json``）。

    与 ``script_plan_path`` 的区别：后者按项目变体判定文件名、不适用时 None；本函数是 rv 写盘出口
    的路径真相源，不依赖 project dict。"""
    return episode_drafts_dir(project_path, episode) / REFERENCE_VIDEO_SCRIPT_PLAN_FILENAME


@contextmanager
def formal_script_plan_lock(project_path: Path, episode: int, path: Path) -> Generator[Path]:
    """任一变体正式 script_plan 的写临界区：建目录 + per-path 排他锁，yield 该正式文件路径。

    与迁移读改写、Web 端保存、重拆分 / 增量修改共用同一把 ``ProjectManager.file_lock``（per-path，
    进程间排他、不可重入）。凡要「读正式文件后据此写盘」的操作都应整段包在本
    临界区内——读与写拆开在锁外各做一次，就是并发覆盖窗口。

    路径由调用方按变体传入（``script_plan_path`` / ``official_reference_script_plan_path``）：三个 script_plan
    变体的正式文件名不同，锁的粒度是文件本身，不能按变体各自造一把。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    pm = ProjectManager.for_project_dir(project_path)
    with pm.file_lock(path):
        yield path


@contextmanager
def script_plan_write_lock(project_path: Path, episode: int) -> Generator[Path]:
    """参考生视频正式 script_plan 的写临界区（``formal_script_plan_lock`` 绑定该变体路径的具名入口）。"""
    with formal_script_plan_lock(
        project_path, episode, official_reference_script_plan_path(project_path, episode)
    ) as path:
        yield path


@contextmanager
def formal_script_plan_write_transaction(
    project_path: Path,
    episode: int,
    *paths: Path,
    basis: ArtifactBasis | None = None,
    record_activity: bool = True,
    before_register: Callable[[], None] | None = None,
) -> Generator[None]:
    """Commit formal script_plan files and their active Manifest claim as one unit.

    Callers own the canonical per-path lock.  Every Python write path for a
    drama, narration, or reference-video script_plan enters this context so a
    successful write refreshes the same typed claim, while registration
    failure restores every supplied formal file byte-for-byte.

    A committed write moves the project's last activity forward: script_plan
    files are JSON, whose modification time does not count as activity.  Pass
    ``record_activity=False`` for a write that leaves the content unchanged.
    Exits called inside the context pass their own activity recording up to
    this commit: the ledger is project-global and stays out of the rollback
    set, so other writers' records survive a failed commit.
    """

    with project_metadata_lock(project_path), formal_write_transaction(*paths):
        yield
        if before_register is not None:
            before_register()
        from lib.artifacts.artifact_activation import (
            register_current_artifact,
            register_current_artifact_if_provable,
        )
        from lib.artifacts.artifact_manifest import ArtifactKey

        key = ArtifactKey.episode_script_plan(episode)
        if basis is None:
            register_current_artifact_if_provable(project_path, key)
        else:
            if not paths:
                raise ValueError("a frozen script_plan basis requires its formal artifact path")
            register_current_artifact(
                project_path,
                key,
                artifact_path=paths[0].relative_to(project_path).as_posix(),
                basis=basis,
            )
    if record_activity:
        record_project_activity(project_path)


def delete_script_plan_file(project_path: Path, episode: int, path: Path) -> bool:
    """把正式 script_plan 移进项目回收站，并在同一事务里撤掉它的产物登记。"""

    pm = ProjectManager.for_project_dir(project_path)
    with pm.file_lock(path):
        if not path.exists():
            return False
        trash_script_plan_locked(project_path, episode, path)
    return True


def trash_script_plan_locked(project_path: Path, episode: int, path: Path) -> None:
    """:func:`delete_script_plan_file` 的锁内主体：调用方已持有该文件的 per-path 锁。"""
    from lib.script.planning_draft_trash import trash_planning_draft

    record = None
    try:
        with formal_script_plan_write_transaction(project_path, episode, path):
            record = trash_planning_draft(project_path, episode, path)
    except BaseException:
        if record is not None and path.is_file():
            project_trash.purge(project_path, record.id)
        raise


def stored_review(project: dict[str, Any], episode: int) -> dict[str, Any]:
    """该集已存的确认记录（``episodes[i].script_plan_review``），缺失或形状坏时返回空 dict。"""
    ep = find_episode(project, episode)
    review = ep.get(REVIEW_FIELD) if ep else None
    return review if isinstance(review, dict) else {}


def apply_confirmation(project: dict[str, Any], episode: int, fingerprint: str, confirmed_at: str) -> bool:
    """就地把确认记录写入 project ``episodes[i].script_plan_review``；集条目不存在返回 False。

    供 service 层在 ProjectManager.update_project 的 RMW 回调内调用，确认指纹的持久化 shape
    单一真相源在此。
    """
    ep = find_episode(project, episode)
    if ep is None:
        return False
    ep[REVIEW_FIELD] = {"fingerprint": fingerprint, "confirmed_at": confirmed_at}
    return True


def carry_confirmation_through_migration(project: dict[str, Any], episode: int, before: str, after: str) -> bool:
    """存量 script_plan 草稿的时长收编迁移是机械格式收编、不是内容编辑，但回写会让内容指纹漂移。

    若该集确认指纹恰好记的是迁移前内容（``before``），就把它平移到迁移后的值（``after``），
    避免一个早已确认的分集仅因被迁移回写就重新等待确认；指纹本就对不上（script_plan 在迁移外确实被
    改过）时不动，返回 False，照常按待确认处理。

    仅适用于迁移无 warnings 的情形（纯格式收编，时长取值未被 clamp 改写）：调用方须在迁移
    产生 warnings 时跳过本函数，让确认照常失效——那种情形下 ``after`` 携带的时长已不是用户
    确认时看到的值，平移确认等于替用户默许了一次未经审阅的内容变更。

    供调用方在 ``ProjectManager.update_project`` 的锁内回调中调用（确保比对的是加锁后重读的
    最新 project）——``server/services/project/script_review.py`` 与 ``lib/script/script_generator.py`` 的两处
    迁移写回入口共用本函数，不各自重复这段判断。资产改名、衍生改名与合并的级联改写同样只换名字、
    不改内容，也经本函数平移（``ProjectManager._carry_script_plan_confirmations``）。
    """
    stored = stored_review(project, episode)
    if stored.get("fingerprint") != before:
        return False
    apply_confirmation(project, episode, after, str(stored.get("confirmed_at") or ""))
    return True
