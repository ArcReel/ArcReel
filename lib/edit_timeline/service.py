"""剪辑时间线命令：HTTP 与 Agent 工具共用的新建、列出与读取入口。"""

import asyncio
import logging
import secrets
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.version_manager import VersionManager
from lib.edit_timeline.errors import EditTimelineError
from lib.edit_timeline.materials import references
from lib.edit_timeline.model import (
    EditClip,
    EditTimelineContent,
    EditTimelineDocument,
    RevisionAuthor,
    ShotClipSource,
    TimelineName,
    TimelineRevision,
)
from lib.edit_timeline.operations import (
    InsertClip,
    SetSubtitle,
    SetTrim,
    SplitClip,
    TimelineOperation,
    apply_operations,
    default_source_volume,
    restore_changes,
    sorted_clip_ids,
)
from lib.edit_timeline.readout import (
    AudioView,
    ClipView,
    EditTimelineReadout,
    TimelineIdentity,
    TimelineIssue,
    project_readout,
)
from lib.edit_timeline.sources import (
    EpisodeSources,
    PendingMedia,
    episode_sources,
    load_episode_script_units,
    load_episode_sources,
    prepare_media,
)
from lib.edit_timeline.store import EditTimelineStore
from lib.generation.render_lane import is_render_task_type
from lib.generation.task_terminal_events import TERMINAL_TASK_STATUSES
from lib.infra.async_thread import run_sync_transaction
from lib.project.project_manager import ProjectManager
from lib.telemetry.client import telemetry

if TYPE_CHECKING:
    from lib.generation.generation_queue import GenerationQueue

logger = logging.getLogger(__name__)

MECHANICAL_CREATION_SUMMARY = "按当前脚本机械新建：每个视频单元整段使用、全部硬切"

REVISION_SUMMARY_MAX_LENGTH = 200

_TIMELINE_NAME = TypeAdapter(TimelineName)


class TimelineSummary(BaseModel):
    """列表里的一条剪辑时间线；``updated_*`` 描述最新修订。"""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    episode: int
    revision: int
    clip_count: int
    created_at: str
    updated_at: str
    updated_by: RevisionAuthor
    update_summary: str


class RevisionSummary(BaseModel):
    """修订历史里的一条：谁在什么时候为什么改，以及改动了哪些片段（旧修订没有记录时为 null）。"""

    model_config = ConfigDict(frozen=True)

    number: int
    parent: int | None
    author: RevisionAuthor
    summary: str
    created_at: str
    clip_count: int
    changed_clip_ids: tuple[str, ...] | None
    restored_from: int | None


class RevisionHistory(BaseModel):
    """一条剪辑时间线的修订历史，按修订号从旧到新排列。"""

    model_config = ConfigDict(frozen=True)

    timeline: TimelineIdentity
    latest_revision: int
    revisions: tuple[RevisionSummary, ...]


class EditTimelineWriteResult(BaseModel):
    """一批编辑的写入结果：只含受影响片段的新状态与更新后的 issues，不含整份时间线。

    ``clips`` 按播放顺序列出本批点名或改动过的片段（含新插入的片段、跟随相邻关系恢复硬切的
    片段与旁白改挂到的片段）；``audio_clips`` 按起点列出本批点名或改动过的音频片段；``deleted_clip_ids``
    是本批删除的剪辑片段与音频片段。
    """

    model_config = ConfigDict(frozen=True)

    timeline: TimelineIdentity
    revision: int
    schema_version: Literal[3] = 3
    base_revision: int
    message: str
    duration: float
    clips: tuple[ClipView, ...]
    audio_clips: tuple[AudioView, ...]
    deleted_clip_ids: tuple[str, ...]
    issues: tuple[TimelineIssue, ...]


@dataclass(frozen=True, slots=True)
class _Written:
    document: EditTimelineDocument
    base_revision: int
    affected: frozenset[str]
    deleted: frozenset[str]


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def mechanical_content(sources: EpisodeSources) -> EditTimelineContent:
    """按当前脚本顺序排列每个视频单元：整段使用、全部硬切，旁白挂在该单元的第一个片段上。"""
    return EditTimelineContent(
        clips=tuple(
            EditClip(
                id=f"c{index}",
                source=ShotClipSource(unit_id=unit.unit_id),
                trim=sources.whole_range(unit.unit_id),
                source_volume=default_source_volume(unit.speech_mode),
                carries_narration=True,
            )
            for index, unit in enumerate(sources.script.units, start=1)
        )
    )


def _normalized_name(name: str) -> str:
    try:
        return _TIMELINE_NAME.validate_python(name)
    except ValidationError as exc:
        raise EditTimelineError("timeline_name_invalid", "剪辑时间线显示名须为 1–40 个字符", name=name) from exc


def _ensure_name_free(store: EditTimelineStore, episode: int, name: str, *, excluding: str | None = None) -> None:
    """显示名在集内不重名；``excluding`` 是正在改名的时间线自己。"""
    if any(
        existing.id != excluding and existing.name.casefold() == name.casefold()
        for existing in store.list_documents(episode)
    ):
        raise EditTimelineError(
            "timeline_name_conflict", f"集（id={episode}）已有名为「{name}」的剪辑时间线", episode=episode, name=name
        )


def _require_base(document: EditTimelineDocument, base_revision: int) -> None:
    latest = document.latest
    if base_revision != latest.number:
        raise EditTimelineError(
            "revision_conflict",
            f"剪辑时间线已更新到修订 {latest.number}（{latest.summary}）。请重新读取并核对后再编辑。",
            timeline_id=document.id,
            base_revision=base_revision,
            latest_revision=latest.number,
            summary=latest.summary,
            action="reread_timeline",
        )


def _new_document(
    episode: int,
    name: str,
    content: EditTimelineContent,
    *,
    summary: str,
    author: RevisionAuthor,
    next_clip_number: int,
    next_audio_number: int = 1,
) -> EditTimelineDocument:
    """以 ``content`` 为修订 1 的新剪辑时间线，ID 随机生成。"""
    now = _utc_now()
    return EditTimelineDocument(
        id=f"tl-{secrets.token_hex(4)}",
        episode=episode,
        name=name,
        created_at=now,
        next_clip_number=next_clip_number,
        next_audio_number=next_audio_number,
        latest=TimelineRevision(
            number=1,
            author=author,
            summary=summary,
            created_at=now,
            content=content,
        ),
    )


def _summarize(document: EditTimelineDocument) -> TimelineSummary:
    latest = document.latest
    return TimelineSummary(
        id=document.id,
        name=document.name,
        episode=document.episode,
        revision=latest.number,
        clip_count=len(latest.content.clips),
        created_at=document.created_at,
        updated_at=latest.created_at,
        updated_by=latest.author,
        update_summary=latest.summary,
    )


class EditTimelineService:
    def __init__(self, projects: ProjectManager, *, queue: GenerationQueue | None = None) -> None:
        self._projects = projects
        self._queue = queue

    async def reconcile_render_pins(self, project_name: str, timeline_id: str) -> None:
        """编辑成功或删除前补偿失败入队与终态释放。运行库查询不持文件锁。"""
        from lib.generation.generation_queue import get_generation_queue

        try:
            store = await asyncio.to_thread(self._store, project_name)
            pins, recoverable = await asyncio.to_thread(store.render_pin_snapshot, timeline_id)
            if not pins:
                return
            queue = self._queue or get_generation_queue()
            tasks = await queue.get_tasks_by_id(list(pins), project_name=project_name)
            finished = {
                task_id: pins[task_id]
                for task_id, task in tasks.items()
                if task["status"] in TERMINAL_TASK_STATUSES
                and is_render_task_type(task["task_type"])
                and task["payload"].get("timeline_id") == timeline_id
                and task["payload"].get("revision") == pins[task_id]
            }
            # 提交前任务也不可见。仅对有入队保护或旧失败标记的引用，在取得事务锁后重查。
            for task_id in recoverable - tasks.keys():
                if await queue.render_enqueue_absent(task_id):
                    finished[task_id] = pins[task_id]
            if finished:
                await run_sync_transaction(store.release_finished, timeline_id, finished)
        except Exception:
            # 保留引用，删除仍由锁内检查拒绝，已提交的编辑不能因此重复执行。
            logger.warning("未能核对剪辑渲染引用 timeline_id=%s", timeline_id, exc_info=True)

    def _store(self, project_name: str) -> EditTimelineStore:
        if not self._projects.project_exists(project_name):
            raise EditTimelineError("project_not_found", f"项目「{project_name}」不存在", project=project_name)
        return EditTimelineStore(self._projects, project_name)

    def _create_from_script_sync(
        self, project_name: str, episode: int, name: str, author: RevisionAuthor, pending: PendingMedia | None
    ) -> EditTimelineReadout | None:
        store = self._store(project_name)
        root = self._projects.get_project_path(project_name)
        with store.locked_episode(episode), project_metadata_lock(root, journal=False):
            _ensure_name_free(store, episode, name)
            # 取回期间允许换版和改稿。只按锁内重读的脚本和版本冻结，不在这里探测。
            script = load_episode_script_units(self._projects, project_name, episode)
            ids = {u.unit_id for u in script.units}
            sources = episode_sources(self._projects, project_name, script, ids, pending=pending)
            if pending:
                return None
            content = mechanical_content(sources)
            document = _new_document(
                episode,
                name,
                content,
                summary=MECHANICAL_CREATION_SUMMARY,
                author=author,
                next_clip_number=len(content.clips) + 1,
            )
            store.write(document)
        return project_readout(document, document.latest, sources)

    async def create_from_script(
        self,
        project_name: str,
        *,
        episode: int,
        name: str,
        author: RevisionAuthor,
    ) -> EditTimelineReadout:
        """按当前脚本机械新建一条剪辑时间线，返回它的第一个修订的读取结果。"""
        normalized = _normalized_name(name)
        pending: PendingMedia = {}
        create = self._create_from_script_sync
        result = await run_sync_transaction(create, project_name, episode, normalized, author, pending)
        if result is None:
            await prepare_media(self._projects, project_name, pending)
            result = await run_sync_transaction(create, project_name, episode, normalized, author, None)
            assert result is not None
        return result

    def _copy_sync(
        self,
        project_name: str,
        timeline_id: str,
        revision: int | None,
        name: str,
        author: RevisionAuthor,
    ) -> EditTimelineDocument:
        store = self._store(project_name)
        episode = store.find(timeline_id).episode
        with store.locked_episode(episode), store.locked_timeline(timeline_id) as source:
            target = store.read_revision(source, revision)
            _ensure_name_free(store, episode, name)
            document = _new_document(
                episode,
                name,
                target.content,
                summary=f"复制自「{source.name}」的修订 {target.number}",
                author=author,
                next_clip_number=source.next_clip_number,
                next_audio_number=source.next_audio_number,
            )
            store.write(document)
        return document

    async def copy(
        self,
        project_name: str,
        timeline_id: str,
        *,
        name: str,
        revision: int | None = None,
        author: RevisionAuthor,
    ) -> EditTimelineReadout:
        """把一条剪辑时间线的指定修订（缺省为最新修订）复制成同一集的新时间线，返回新时间线的第一个修订。

        内容原样复制，包括原声音量、截取与转场；片段编号保持不变，编号分配器一并带过去，之后新建的片段不会撞号。
        """
        normalized = _normalized_name(name)
        document = await run_sync_transaction(self._copy_sync, project_name, timeline_id, revision, normalized, author)
        return await self._readout(project_name, document, document.latest)

    def _rename_sync(self, project_name: str, timeline_id: str, name: str) -> EditTimelineDocument:
        store = self._store(project_name)
        episode = store.find(timeline_id).episode
        with store.locked_episode(episode), store.locked_timeline(timeline_id) as document:
            if document.name == name:
                return document
            _ensure_name_free(store, episode, name, excluding=timeline_id)
            renamed = document.model_copy(update={"name": name})
            store.write(renamed, rename=True)
        return renamed

    async def rename(self, project_name: str, timeline_id: str, *, name: str) -> TimelineSummary:
        """改显示名。显示名不属于剪辑内容，改名不产生修订，成片与剪映草稿也不因此过期。"""
        document = await run_sync_transaction(self._rename_sync, project_name, timeline_id, _normalized_name(name))
        return _summarize(document)

    async def list_revisions(self, project_name: str, timeline_id: str) -> RevisionHistory:
        def load() -> RevisionHistory:
            store = self._store(project_name)
            with store.locked_timeline(timeline_id) as document:
                history = store.revisions(document).history()
                return RevisionHistory(
                    timeline=TimelineIdentity(id=document.id, name=document.name, episode=document.episode),
                    latest_revision=document.latest.number,
                    revisions=tuple(
                        RevisionSummary(
                            number=item.number,
                            parent=item.number - 1 if item.number > 1 else None,
                            author=item.author,
                            summary=item.summary,
                            created_at=item.created_at,
                            clip_count=item.clip_count or 0,
                            changed_clip_ids=tuple(map(str, item.changed_ids)) if item.changed_ids else None,
                            restored_from=item.restored_from,
                        )
                        for item in history
                    ),
                )

        return await asyncio.to_thread(load)

    async def restore(
        self,
        project_name: str,
        timeline_id: str,
        *,
        base_revision: int,
        revision: int,
        author: RevisionAuthor,
    ) -> EditTimelineWriteResult:
        """只在当前剪辑仍是用户看到的版本时恢复，并永久保留来源。"""

        def load() -> tuple[EditTimelineDocument, TimelineRevision]:
            store = self._store(project_name)
            with store.locked_timeline(timeline_id) as document:
                _require_base(document, base_revision)
                return document, store.read_revision(document, revision)

        document, target = await asyncio.to_thread(load)
        script = await asyncio.to_thread(load_episode_script_units, self._projects, project_name, document.episode)
        sources = await load_episode_sources(
            self._projects,
            project_name,
            script,
            {c.unit_id for c in target.content.clips if c.unit_id},
            material_ids={ref.material_id for ref in references(target.content)},
        )

        def commit() -> _Written:
            store = self._store(project_name)
            with store.locked_timeline(timeline_id) as current:
                _require_base(current, base_revision)
                latest = current.latest
                restored = store.read_revision(current, revision)
                if restored.content == latest.content:
                    raise EditTimelineError(
                        "revision_unchanged",
                        f"修订 {revision} 的内容与最新修订相同，无需恢复",
                        timeline_id=timeline_id,
                        revision=revision,
                        latest_revision=latest.number,
                    )
                affected, deleted = restore_changes(latest.content, restored.content)
                new = TimelineRevision(
                    number=latest.number + 1,
                    parent=latest.number,
                    author=author,
                    summary=f"恢复到修订 {revision}",
                    created_at=_utc_now(),
                    content=restored.content,
                    changed_clip_ids=sorted_clip_ids(affected | deleted),
                    restored_from=revision,
                )
                updated = current.model_copy(update={"latest": new})
                store.write(updated)
                return _Written(updated, base_revision, affected, deleted)

        written = await run_sync_transaction(commit)
        await self.reconcile_render_pins(project_name, timeline_id)
        return self._write_result(sources, written)

    def _delete_sync(self, project_name: str, timeline_id: str) -> None:
        from lib.edit_timeline.trash import delete_edit_timeline

        store = self._store(project_name)
        episode = store.find(timeline_id).episode
        project_dir = self._projects.get_project_path(project_name)
        with store.locked_episode(episode), store.locked_timeline(timeline_id) as document:
            for revision in store.revisions(document).history():
                if revision.task_ids:
                    raise EditTimelineError(
                        "edit_timeline_render_in_progress",
                        "仍有渲染任务，请等任务结束或取消排队后再删除。",
                        task_id=next(iter(revision.task_ids)),
                        action="wait_or_cancel_render",
                    )
            with project_metadata_lock(project_dir):
                delete_edit_timeline(project_dir, document)
        store.changed(episode)

    async def delete(self, project_name: str, timeline_id: str) -> None:
        """把一条剪辑时间线及其成片与剪映草稿（``renders/`` 下的文件）移进项目回收站，并撤掉渲染产物的登记。

        调用方负责确认没有以它为对象的渲染任务仍在排队或执行。
        """
        await self.reconcile_render_pins(project_name, timeline_id)
        await run_sync_transaction(self._delete_sync, project_name, timeline_id)

    async def edit(
        self,
        project_name: str,
        timeline_id: str,
        *,
        base_revision: int,
        summary: str,
        operations: Sequence[TimelineOperation],
        author: RevisionAuthor,
    ) -> EditTimelineWriteResult:
        """在单条时间线写锁内检查基线，再原子应用整批操作。"""
        normalized_summary = summary.strip()

        def snapshot() -> EditTimelineDocument:
            with self._store(project_name).locked_timeline(timeline_id) as document:
                _require_base(document, base_revision)
                return document

        document = await asyncio.to_thread(snapshot)
        script = await asyncio.to_thread(load_episode_script_units, self._projects, project_name, document.episode)
        unit_ids = {clip.unit_id for clip in document.latest.content.clips if clip.unit_id}
        unit_ids |= {
            operation.unit_id for operation in operations if isinstance(operation, InsertClip) and operation.unit_id
        }
        material_ids = {ref.material_id for ref in references(document.latest.content)} | {
            mid for operation in operations if isinstance(mid := getattr(operation, "material_id", None), str)
        }
        sources = await load_episode_sources(self._projects, project_name, script, unit_ids, material_ids=material_ids)
        written, sources = await run_sync_transaction(
            self._edit_sync,
            project_name,
            timeline_id,
            base_revision,
            normalized_summary,
            operations,
            sources,
            unit_ids,
            author,
        )
        for operation in operations:
            if isinstance(operation, SetTrim) and operation.use_recommended_out:
                telemetry.media_evaluation(trim_rescue_applied=True)
        await self.reconcile_render_pins(project_name, timeline_id)
        return self._write_result(sources, written)

    @staticmethod
    def _write_result(sources: EpisodeSources, written: _Written) -> EditTimelineWriteResult:
        latest = written.document.latest
        message = f"剪辑时间线「{written.document.name}」已追加修订 {latest.number}：{latest.summary}"
        readout = project_readout(written.document, latest, sources)
        return EditTimelineWriteResult(
            timeline=readout.timeline,
            revision=latest.number,
            base_revision=written.base_revision,
            message=message,
            duration=readout.duration,
            clips=tuple(clip for clip in readout.clips if clip.id in written.affected),
            audio_clips=tuple(item for item in readout.audio_clips if item.id in written.affected),
            deleted_clip_ids=sorted_clip_ids(written.deleted),
            issues=readout.issues,
        )

    def _edit_sync(
        self,
        project_name: str,
        timeline_id: str,
        base_number: int,
        summary: str,
        operations: Sequence[TimelineOperation],
        sources: EpisodeSources,
        unit_ids: set[str],
        author: RevisionAuthor,
    ) -> tuple[_Written, EpisodeSources]:
        store = self._store(project_name)
        with store.locked_timeline(timeline_id) as document, ExitStack() as locks:
            _require_base(document, base_number)
            latest = document.latest
            if not summary or len(summary) > REVISION_SUMMARY_MAX_LENGTH:
                raise EditTimelineError(
                    "revision_summary_invalid",
                    f"改动摘要须为 1–{REVISION_SUMMARY_MAX_LENGTH} 个字符",
                    allowed=f"1–{REVISION_SUMMARY_MAX_LENGTH}",
                    latest_revision=latest.number,
                    action="correct_summary",
                )
            if not operations:
                raise EditTimelineError(
                    "operation_invalid",
                    "operations 至少要有一条操作",
                    allowed="1 条及以上",
                    latest_revision=latest.number,
                    action="correct_operations",
                )
            if any(
                (isinstance(operation, (SetTrim, SplitClip)) and operation.expected_video_version is not None)
                or isinstance(operation, SetSubtitle)
                or getattr(operation, "material_id", None)
                for operation in operations
            ):
                # 取回素材时脚本或素材库可独立改写。按时间线 → 项目顺序锁到落盘，由批内操作逐句核对原文与素材。
                root = self._projects.get_project_path(project_name)
                locks.enter_context(project_metadata_lock(root, journal=False))
                script = load_episode_script_units(self._projects, project_name, document.episode)
                material_ids = {ref.material_id for ref in references(latest.content)} | {
                    mid for operation in operations if isinstance(mid := getattr(operation, "material_id", None), str)
                }
                sources = episode_sources(self._projects, project_name, script, unit_ids, material_ids=material_ids)

            def recommendation(unit_id: str, version: int) -> float | None:
                vm = VersionManager(self._projects.get_project_path(project_name))
                record = vm.get_evaluation(sources.script.video_resource_type, unit_id, version)
                if not record or record.dismissed or record.verdict != "trim_recoverable":
                    return None
                return record.recommended_out_sec

            try:
                applied = apply_operations(
                    latest.content,
                    document.next_clip_number,
                    operations,
                    sources,
                    next_audio_number=document.next_audio_number,
                    recommendation=recommendation,
                )
            except EditTimelineError as exc:
                exc.params.update(latest_revision=latest.number)
                exc.params.setdefault("action", "correct_operations")
                raise
            revision = TimelineRevision(
                number=latest.number + 1,
                parent=latest.number,
                author=author,
                summary=summary,
                created_at=_utc_now(),
                content=applied.content,
                changed_clip_ids=sorted_clip_ids(applied.changed),
            )
            updated = document.model_copy(
                update={
                    "next_clip_number": applied.next_clip_number,
                    "next_audio_number": applied.next_audio_number,
                    "latest": revision,
                }
            )
            store.write(updated)
        return _Written(updated, base_number, applied.targets | applied.changed, applied.deleted), sources

    async def list_timelines(self, project_name: str, *, episode: int | None = None) -> tuple[TimelineSummary, ...]:
        def load() -> list[EditTimelineDocument]:
            return self._store(project_name).list_documents(episode)

        return tuple(_summarize(document) for document in await asyncio.to_thread(load))

    async def read(self, project_name: str, timeline_id: str, *, revision: int | None = None) -> EditTimelineReadout:
        """读取一条剪辑时间线的指定修订（缺省为最新修订）。"""
        document, target = await asyncio.to_thread(lambda: self._store(project_name).load(timeline_id, revision))
        return await self._readout(project_name, document, target)

    async def _readout(
        self, project_name: str, document: EditTimelineDocument, target: TimelineRevision
    ) -> EditTimelineReadout:
        script = await asyncio.to_thread(load_episode_script_units, self._projects, project_name, document.episode)
        sources = await load_episode_sources(
            self._projects,
            project_name,
            script,
            {clip.unit_id for clip in target.content.clips if clip.unit_id},
            material_ids={ref.material_id for ref in references(target.content)},
        )
        return project_readout(document, target, sources)


__all__ = [
    "MECHANICAL_CREATION_SUMMARY",
    "REVISION_SUMMARY_MAX_LENGTH",
    "EditTimelineService",
    "EditTimelineWriteResult",
    "RevisionHistory",
    "RevisionSummary",
    "TimelineSummary",
    "mechanical_content",
]
