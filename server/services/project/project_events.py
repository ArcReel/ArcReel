"""
Project data change detection and SSE fanout for workspace realtime updates.
"""

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from lib import PROJECT_ROOT
from lib.artifacts.artifact_manifest import (
    MANIFEST_FILENAME,
)
from lib.artifacts.formal_write import project_metadata_lock
from lib.generation.task_terminal_events import TASK_ENTITY_TYPE, TERMINAL_TASK_STATUSES
from lib.infra.content_digest import FileIdentity, file_identity, file_version
from lib.infra.path_safety import try_safe_join
from lib.project.asset_types import ASSET_SPECS
from lib.project.focus import (
    AssetTarget,
    ChangeSource,
    EpisodeTarget,
    FocusTarget,
    ShotTarget,
    UnknownSource,
    WorkerSource,
)
from lib.project.project_change_hints import (
    ProjectChangeBatch,
    ProjectChangeSource,
    current_origin,
    register_project_change_batch_listener,
    register_project_change_listener,
)
from lib.project.project_manager import ProjectManager
from lib.script.script_skeleton import SKELETON_ENTITY_TYPES
from server.services.project.project_state_projection import (
    ProjectSnapshot,
    ProjectState,
    build_snapshot,
    build_snapshot_from_projections,
    diff_snapshots,
    locate_items,
    script_projection_and_digest,
)
from server.services.sse_channel import IDLE, DropSubscriber, SseChannel, empty_stream

logger = logging.getLogger(__name__)

PROJECT_EVENTS_POLL_SECONDS = 0.5
_PROJECT_QUEUE_SIZE = 100
_CHANNEL_IDLE_TTL_SECONDS = 45.0
_MAX_IDLE_SNAPSHOTS = 64
_BURST_COALESCE_WINDOW_SECONDS = 0.015

PROJECT_DELETED_EVENT = "project_deleted"
ASSISTANT_SESSION_ACTIVITY_EVENT = "assistant_session_activity"

ProjectStateReader = Callable[[str], ProjectState]
_ExplicitBatch = tuple[ChangeSource, tuple[ProjectChangeBatch, ...]]
_ScriptCacheEntry = tuple[FileIdentity, dict[str, Any], str]
_DirIdentity = tuple[int, int]
_TASK_TERMINAL_ACTIONS = frozenset(f"task_{status}" for status in TERMINAL_TASK_STATUSES)


def _is_task_terminal_batch(origin: ChangeSource, changes: tuple[ProjectChangeBatch, ...]) -> bool:
    return origin.kind == "worker" and all(
        change.get("entity_type") == TASK_ENTITY_TYPE and change.get("action") in _TASK_TERMINAL_ACTIONS
        for change in changes
    )


def _coalesce_explicit_batches(batches: list[_ExplicitBatch]) -> list[_ExplicitBatch]:
    """Merge consecutive compatible explicit batches to prevent SSE queue overflow during bursts.

    Single-batch waves are returned unchanged so per-task origin attribution is preserved.
    Multi-batch task-terminal bursts collapse into a single ``WorkerSource(task_id=None)``
    broadcast matching :func:`emit_task_terminal_events`.
    """
    if len(batches) <= 1:
        return batches
    merged: list[_ExplicitBatch] = []
    for origin, changes in batches:
        if not changes:
            continue
        if merged:
            prev_origin, prev_changes = merged[-1]
            if prev_origin == origin:
                merged[-1] = (prev_origin, prev_changes + changes)
                continue
            if _is_task_terminal_batch(prev_origin, prev_changes) and _is_task_terminal_batch(origin, changes):
                merged[-1] = (WorkerSource(task_id=None), prev_changes + changes)
                continue
        merged.append((origin, changes))
    if len(merged) > _PROJECT_QUEUE_SIZE // 2:
        # Extreme burst safety valve: merge consecutive worker batches differing only in task_id.
        compact: list[_ExplicitBatch] = []
        for origin, changes in merged:
            if compact and isinstance(compact[-1][0], WorkerSource) and isinstance(origin, WorkerSource):
                compact[-1] = (WorkerSource(task_id=None), compact[-1][1] + changes)
                continue
            compact.append((origin, changes))
        return compact
    return merged


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_project_state(pm: ProjectManager, project_name: str) -> ProjectState:
    """只读加载项目状态：不回写剧本迁移、不同步集索引，无法解析的剧本跳过。"""
    project_path = pm.get_project_path(project_name)
    scripts_dir = project_path / "scripts"
    # 与资产写入共用锁，避免在文件提交和来源投递之间把同一改动当成未知来源。
    with project_metadata_lock(project_path, journal=False):
        project = pm.load_project(project_name)
    scripts: dict[str, dict[str, Any]] = {}
    if scripts_dir.exists():
        for script_path in sorted(scripts_dir.glob("*.json")):
            try:
                scripts[script_path.name] = pm.load_script_readonly(project_name, script_path.name)
            except Exception:
                logger.warning("跳过无法解析的剧本快照 project=%s file=%s", project_name, script_path.name)
    return ProjectState(
        project=project,
        scripts=scripts,
    )


ProjectInputStamp = tuple[tuple[str, FileIdentity], ...]


def _file_stat(path: Path) -> FileIdentity | None:
    try:
        return file_identity(path.stat())
    except FileNotFoundError:
        return None


def _project_dir_identity(pm: ProjectManager, project_name: str) -> _DirIdentity:
    """Return ``(st_dev, st_ino)`` for the project directory; raises ``FileNotFoundError`` if absent."""
    st = pm.get_project_path(project_name).stat()
    return (st.st_dev, st.st_ino)


def project_input_stamp(pm: ProjectManager, project_name: str) -> ProjectInputStamp:
    """:func:`read_project_state` 读取的全部输入文件的 stat 标识：``project.json``、产物清单、
    ``scripts/*.json``。只做 stat，不读内容；项目目录不存在时抛 ``FileNotFoundError``。

    标识不变就说明输入没变，轮询据此跳过重新解析与重建。读盘入口新增输入文件时须同步纳入这里，
    否则那类变更不会被轮询发现。
    """
    project_path = pm.get_project_path(project_name)
    candidates = [
        (ProjectManager.PROJECT_FILE, project_path / ProjectManager.PROJECT_FILE),
        (MANIFEST_FILENAME, project_path / MANIFEST_FILENAME),
    ]
    scripts_dir = project_path / "scripts"
    if scripts_dir.exists():
        candidates.extend((f"scripts/{path.name}", path) for path in sorted(scripts_dir.glob("*.json")))
    stamp: list[tuple[str, FileIdentity]] = []
    for label, path in candidates:
        identity = _file_stat(path)
        if identity is not None:
            stamp.append((label, identity))
    return tuple(stamp)


_EQUIVALENT_ACTIONS: dict[str, str] = {"reference_video_ready": "video_ready"}


def _change_identity(change: dict[str, Any]) -> tuple[Any, Any, Any]:
    """变更去重身份。

    只取 entity_type/action/entity_id：script_file 与 episode 由发布方按 task_type 选择性
    附带，纳入身份会让同一件事因一侧为 None 而判成两条。action 经 ``_EQUIVALENT_ACTIONS``
    归一，抹平发布方与快照差分对同一件事的命名差异。
    """
    action = change.get("action")
    if isinstance(action, str):
        action = _EQUIVALENT_ACTIONS.get(action, action)
    return (change.get("entity_type"), action, change.get("entity_id"))


class ProjectChange(BaseModel):
    """各实体保留专有数据，共用定位、字段和通知契约。"""

    model_config = ConfigDict(extra="allow")
    entity_type: str
    entity_id: str
    action: str
    label: str
    important: bool
    target: FocusTarget | None = None
    fields: list[str] | None = None


class ProjectChangeBatchPayload(BaseModel):
    project_name: str
    batch_id: str
    fingerprint: str
    generated_at: str
    source: ProjectChangeSource
    origin: ChangeSource
    changes: list[ProjectChange]


def _event_target(change: dict[str, Any]) -> FocusTarget | None:
    """补齐生成回执和快照差分的定位，不用序号反推 ID。"""
    entity = change.get("entity_type")
    item_id = change.get("item_id") or change.get("entity_id")
    if not isinstance(item_id, str) or not item_id:
        return None
    if entity in ASSET_SPECS:
        return AssetTarget(asset_type=entity, asset_id=item_id)
    episode = change.get("episode")
    if type(episode) is int and episode > 0:
        if entity in SKELETON_ENTITY_TYPES.values():
            return ShotTarget(episode_id=episode, shot_id=item_id)
        if entity in {"episode", "grid"}:
            return EpisodeTarget(episode_id=episode)
    return None


@dataclass
class _IdleSnapshot:
    snapshot: ProjectSnapshot
    input_stamp: ProjectInputStamp
    project_dir_identity: _DirIdentity | None
    script_cache: dict[str, _ScriptCacheEntry]
    evict_handle: asyncio.TimerHandle | None = None

    def cancel(self) -> None:
        if self.evict_handle is not None:
            self.evict_handle.cancel()
            self.evict_handle = None


@dataclass
class _ProjectChannel:
    sse: SseChannel
    ready_event: asyncio.Event = field(default_factory=asyncio.Event)
    scan_now: asyncio.Event = field(default_factory=asyncio.Event)
    rebuild_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending_batches: list[_ExplicitBatch] = field(default_factory=list)
    inflight_batches: list[_ExplicitBatch] = field(default_factory=list)
    deferred_batches: list[_ExplicitBatch] = field(default_factory=list)
    pending_sources: set[ProjectChangeSource] = field(default_factory=set)
    task: asyncio.Task | None = None
    drain_task: asyncio.Task | None = None
    last_drain_monotonic: float = 0.0
    snapshot: ProjectSnapshot | None = None
    input_stamp: ProjectInputStamp | None = None
    project_dir_identity: _DirIdentity | None = None
    script_cache: dict[str, _ScriptCacheEntry] = field(default_factory=dict)

    def defer_batch(self, batch: _ExplicitBatch) -> None:
        """扫描可能已推进基线并跳过本批身份。交给下次成功重建，即使输入标识未变也要读盘。"""
        if len(self.deferred_batches) >= _PROJECT_QUEUE_SIZE:
            # 与订阅队列溢出一致，结束流让客户端重连对齐快照。
            self.deferred_batches.clear()
            self.sse.end_streams()
            return
        self.deferred_batches.append(batch)
        self.input_stamp = None


class ProjectEventService:
    def __init__(
        self,
        project_root: Path | None = None,
        *,
        data_root: Path | None = None,
        poll_interval: float = PROJECT_EVENTS_POLL_SECONDS,
        read_state: ProjectStateReader | None = None,
        channel_idle_ttl: float = _CHANNEL_IDLE_TTL_SECONDS,
        burst_coalesce_window: float = _BURST_COALESCE_WINDOW_SECONDS,
    ):
        """``read_state`` 缺省为 :func:`read_project_state`（经本服务的 ``pm`` 只读加载）。"""
        self.project_root = Path(project_root or PROJECT_ROOT)
        resolved_data_root = (
            Path(data_root).resolve(strict=False) if data_root is not None else self.project_root / "projects"
        )
        self.pm = ProjectManager(resolved_data_root)
        self._uses_default_reader = read_state is None
        self._read_state: ProjectStateReader = read_state or (lambda name: read_project_state(self.pm, name))
        self.poll_interval = max(0.1, float(poll_interval))
        self.channel_idle_ttl = max(0.0, float(channel_idle_ttl))
        self.burst_coalesce_window = max(0.0, float(burst_coalesce_window))
        self._channels: dict[str, _ProjectChannel] = {}
        self._idle_snapshots: dict[str, _IdleSnapshot] = {}
        self._stopping = False
        self._listener_unregister = None
        self._batch_listener_unregister = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending_batch_tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        if self._listener_unregister is not None or self._batch_listener_unregister is not None:
            return
        self._loop = asyncio.get_running_loop()
        self._listener_unregister = register_project_change_listener(self._on_hint)
        self._batch_listener_unregister = register_project_change_batch_listener(self._on_batch_hint)

    def stop_streams(self) -> None:
        self._stopping = True
        for channel in self._channels.values():
            channel.sse.end_streams()
            channel.ready_event.set()

    async def shutdown(self) -> None:
        unregister = self._listener_unregister
        self._listener_unregister = None
        if unregister is not None:
            unregister()
        batch_unregister = self._batch_listener_unregister
        self._batch_listener_unregister = None
        if batch_unregister is not None:
            batch_unregister()

        tasks: list[asyncio.Task] = []
        for channel in self._channels.values():
            if channel.task is not None:
                tasks.append(channel.task)
            if channel.drain_task is not None:
                tasks.append(channel.drain_task)
        for idle in self._idle_snapshots.values():
            idle.cancel()
        self._idle_snapshots.clear()
        tasks.extend(self._pending_batch_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._pending_batch_tasks.clear()
        self._channels.clear()
        self._loop = None

    def _evict_idle_snapshot(self, project_name: str) -> None:
        cached = self._idle_snapshots.pop(project_name, None)
        if cached is not None:
            cached.cancel()

    def _create_channel(self, project_name: str) -> _ProjectChannel:
        """构造项目通道：溢出策略「移除订阅者」，首/末订阅者钩子启停后台扫描。"""
        sse = SseChannel(
            queue_maxsize=_PROJECT_QUEUE_SIZE,
            overflow=DropSubscriber(
                on_removed=lambda count: logger.warning(
                    "项目事件订阅队列溢出，移除 %s 个订阅者 project=%s",
                    count,
                    project_name,
                ),
            ),
            on_first_subscriber=lambda: self._start_watch(project_name),
            on_last_subscriber=lambda: self._stop_watch(project_name),
        )
        cached = self._idle_snapshots.pop(project_name, None)
        if cached is not None:
            cached.cancel()
            return _ProjectChannel(
                sse=sse,
                snapshot=cached.snapshot,
                input_stamp=cached.input_stamp,
                project_dir_identity=cached.project_dir_identity,
                script_cache=dict(cached.script_cache),
            )
        return _ProjectChannel(sse=sse)

    def _start_watch(self, project_name: str) -> None:
        """首订阅者钩子：启动（或重启已自行退出的）后台扫描任务。

        溢出移除掉最后一个订阅者时 watch task 经 ``while has_subscribers`` 自行
        退出而通道仍留在注册表，故重启条件是「任务不在跑」而非仅「首次订阅」。
        """
        channel = self._channels.get(project_name)
        if channel is None:
            return
        if channel.task is not None and not channel.task.done():
            return
        channel.ready_event = asyncio.Event()
        channel.scan_now = asyncio.Event()
        channel.pending_sources.clear()
        channel.task = asyncio.create_task(
            self._watch_project(project_name, channel),
            name=f"project-events-{project_name}",
        )

    async def _stop_watch(self, project_name: str) -> None:
        """末订阅者钩子：立即停止后台扫描与批次排空、注销通道，并按空闲 TTL 缓存只读快照。

        先从注册表摘除通道再 await task 退出——并发进入的新订阅者创建独立的新通道，
        但可复用空闲 TTL 内缓存的只读快照与逐剧本投影，断连期间未交付的批次全部丢弃。
        """
        channel = self._channels.pop(project_name, None)
        if channel is None:
            return
        old_task = channel.task
        old_drain = channel.drain_task
        channel.task = None
        channel.drain_task = None
        channel.pending_batches.clear()
        channel.inflight_batches.clear()
        channel.deferred_batches.clear()
        channel.pending_sources.clear()

        if (
            not self._stopping
            and self.channel_idle_ttl > 0
            and channel.snapshot is not None
            and channel.input_stamp is not None
            and channel.project_dir_identity is not None
        ):
            self._evict_idle_snapshot(project_name)
            while len(self._idle_snapshots) >= _MAX_IDLE_SNAPSHOTS:
                oldest_name = next(iter(self._idle_snapshots))
                self._evict_idle_snapshot(oldest_name)
            entry = _IdleSnapshot(
                snapshot=channel.snapshot,
                input_stamp=channel.input_stamp,
                project_dir_identity=channel.project_dir_identity,
                script_cache=dict(channel.script_cache),
            )
            loop = self._loop or asyncio.get_running_loop()

            def _evict() -> None:
                if self._idle_snapshots.get(project_name) is entry:
                    self._idle_snapshots.pop(project_name, None)

            entry.evict_handle = loop.call_later(self.channel_idle_ttl, _evict)
            self._idle_snapshots[project_name] = entry

        to_cancel = [t for t in (old_task, old_drain) if t is not None and not t.done()]
        for task in to_cancel:
            task.cancel()
        if to_cancel:
            await asyncio.gather(*to_cancel, return_exceptions=True)

    async def _subscribe(
        self, project_name: str, episode: int | None = None
    ) -> tuple[SseChannel, asyncio.Queue, dict[str, Any]]:
        """Register a queue for *project_name* and return it with the initial snapshot.

        Private: the only consumer is :meth:`stream_events`, which owns the
        deterministic unsubscribe via its context-manager ``__aexit__``.
        """
        channel = self._channels.get(project_name)
        if channel is None:
            channel = self._create_channel(project_name)
            self._channels[project_name] = channel

        queue = channel.sse.subscribe()

        try:
            await channel.ready_event.wait()
            payload = self._build_snapshot_payload(project_name, channel)
            if episode is not None and channel.snapshot is not None:
                entry = channel.snapshot.data["episodes"].get(str(episode), {})
                binding = entry.get("script_file")
                filename = (
                    ProjectManager.normalize_script_filename(binding) if isinstance(binding, str) and binding else None
                )

                def current_file_version() -> str | None:
                    if filename is None:
                        return None
                    path = try_safe_join(self.pm.get_project_path(project_name) / "scripts", filename)
                    identity = _file_stat(path) if path else None
                    return file_version(identity) if identity else None

                payload["episode_script"] = {
                    "episode": episode,
                    "filename": filename,
                    "file_version": await asyncio.to_thread(current_file_version),
                }
            return channel.sse, queue, payload
        except BaseException:
            if channel.sse.unsubscribe_nowait(queue):
                if channel.task is not None:
                    channel.task.cancel()
                    channel.task = None
                if channel.drain_task is not None:
                    channel.drain_task.cancel()
                    channel.drain_task = None
                if self._channels.get(project_name) is channel:
                    self._channels.pop(project_name, None)
            raise

    async def _unsubscribe(self, project_name: str, queue: asyncio.Queue) -> None:
        """Remove a queue; the last-subscriber hook stops the watch task."""
        channel = self._channels.get(project_name)
        if channel is None:
            return
        await channel.sse.unsubscribe(queue)

    @contextlib.asynccontextmanager
    async def stream_events(
        self, project_name: str, *, idle_timeout: float = 1.0, episode: int | None = None
    ) -> AsyncGenerator[AsyncIterator[tuple[str, Any] | dict[str, Any]]]:
        """Subscribe to a project's events as a self-cleaning async iterator.

        Yields an async iterator producing, in order:

        - a ``("snapshot", payload)`` tuple as the first event (initial state),
        - live ``(event_name, payload)`` tuples as changes are broadcast,
        - a ``{"type": "_idle"}`` sentinel whenever *idle_timeout* elapses with no
          event (consumers poll disconnect on it).

        When the subscriber's queue fills, :class:`DropSubscriber` removes it and
        the iterator ends; the client reconnects and the fresh snapshot realigns
        it. Subscription and unsubscribe live behind this seam; cleanup is
        carried by ``__aexit__``. Consume as
        ``async with stream_events(...) as stream: async for item in stream``.
        """
        if not self._stopping:
            try:
                await asyncio.to_thread(self.pm.get_project_path, project_name)
            except FileNotFoundError:
                self._evict_idle_snapshot(project_name)
                raise
        if self._stopping:
            yield empty_stream()
            return
        sse, queue, snapshot = await self._subscribe(project_name, episode)

        async def _iter() -> AsyncIterator[tuple[str, Any] | dict[str, Any]]:
            if self._stopping:
                return
            yield ("snapshot", snapshot)
            async for item in sse.iterate(queue, idle_timeout=idle_timeout):
                yield {"type": "_idle"} if item is IDLE else item
                if isinstance(item, tuple) and item[0] == PROJECT_DELETED_EVENT:
                    return

        try:
            yield _iter()
        finally:
            await self._unsubscribe(project_name, queue)

    def locate_items(self, project_name: str, ids: list[str]) -> list[dict[str, Any]]:
        channel = self._channels.get(project_name)
        return locate_items(channel.snapshot if channel else None, ids)

    def publish_assistant_session_activity(self, project_name: str, payload: dict[str, Any]) -> None:
        """向项目订阅者广播会话状态与待确认事项；没有订阅者时丢弃。须在事件循环线程调用。"""
        channel = self._channels.get(project_name)
        if channel is None:
            return
        channel.sse.broadcast((ASSISTANT_SESSION_ACTIVITY_EVENT, {"project_name": project_name, **payload}))

    def _on_hint(
        self,
        project_name: str,
        source: ProjectChangeSource,
        changed_paths: tuple[str, ...],
    ) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(
            self._apply_hint,
            project_name,
            source,
            changed_paths,
        )

    def _on_batch_hint(
        self,
        project_name: str,
        source: ProjectChangeSource,
        changes: tuple[ProjectChangeBatch, ...],
    ) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(
            self._apply_emitted_batch,
            project_name,
            current_origin(source),
            changes,
        )

    def _apply_hint(
        self,
        project_name: str,
        source: ProjectChangeSource,
        changed_paths: tuple[str, ...],
    ) -> None:
        channel = self._channels.get(project_name)
        if channel is None or not channel.sse.has_subscribers:
            return
        channel.pending_sources.add(source)
        channel.scan_now.set()
        logger.debug(
            "项目变更 hint project=%s source=%s paths=%s",
            project_name,
            source,
            changed_paths,
        )

    def _apply_emitted_batch(
        self,
        project_name: str,
        origin: ChangeSource,
        changes: tuple[ProjectChangeBatch, ...],
    ) -> None:
        channel = self._channels.get(project_name)
        if channel is None or not channel.sse.has_subscribers or not changes:
            return

        channel.scan_now.clear()

        batch = (origin, changes)
        channel.pending_batches.append(batch)
        channel.inflight_batches.append(batch)

        if channel.drain_task is None or channel.drain_task.done():
            task = asyncio.create_task(
                self._drain_explicit_batches(project_name, channel),
                name=f"batch-drain-{project_name}",
            )
            channel.drain_task = task
            self._pending_batch_tasks.add(task)
            task.add_done_callback(self._pending_batch_tasks.discard)

    async def _drain_explicit_batches(
        self,
        project_name: str,
        channel: _ProjectChannel,
    ) -> None:
        """单通道串行排空显式批次，并在突发期短窗合并，避免重建风暴与队列溢出。"""
        iterations = 0
        try:
            while (
                channel.pending_batches and self._channels.get(project_name) is channel and channel.sse.has_subscribers
            ):
                in_burst = iterations > 0 or (
                    channel.last_drain_monotonic > 0.0
                    and (time.monotonic() - channel.last_drain_monotonic) < self.burst_coalesce_window
                )
                if in_burst and self.burst_coalesce_window > 0:
                    await asyncio.sleep(self.burst_coalesce_window)
                iterations += 1

                if self._channels.get(project_name) is not channel or not channel.sse.has_subscribers:
                    return

                drained = channel.pending_batches[:]
                channel.pending_batches.clear()
                if not drained:
                    continue

                try:
                    async with channel.rebuild_lock:
                        if self._channels.get(project_name) is not channel or not channel.sse.has_subscribers:
                            return
                        # Absorb any additional batches queued while waiting for rebuild_lock.
                        if channel.pending_batches:
                            drained.extend(channel.pending_batches)
                            channel.pending_batches.clear()

                        covered_sources = channel.pending_sources
                        channel.pending_sources = set()
                        snapshot = channel.snapshot
                        stamp = None
                        all_task_terminal = all(_is_task_terminal_batch(origin, changes) for origin, changes in drained)
                        if (
                            snapshot is not None
                            and not snapshot.missing_scripts
                            and channel.input_stamp is not None
                            and channel.project_dir_identity is not None
                            and not covered_sources
                            and all_task_terminal
                        ):
                            with contextlib.suppress(Exception):
                                current_dir_id, current_stamp = await asyncio.to_thread(
                                    lambda: (
                                        _project_dir_identity(self.pm, project_name),
                                        project_input_stamp(self.pm, project_name),
                                    )
                                )
                                if current_dir_id == channel.project_dir_identity:
                                    stamp = current_stamp
                        try:
                            if snapshot is None or stamp is None or stamp != channel.input_stamp:
                                stamp, snapshot = await asyncio.to_thread(self._rebuild_snapshot, project_name, channel)
                        except Exception as exc:
                            channel.pending_sources |= covered_sources
                            if isinstance(exc, FileNotFoundError):
                                if await self._handle_scan_file_not_found(
                                    project_name, channel, log_message="构建显式项目事件快照失败 project=%s"
                                ):
                                    return
                            else:
                                logger.exception("构建显式项目事件快照失败 project=%s", project_name)

                            if self._channels.get(project_name) is channel and channel.sse.has_subscribers:
                                for batch in _coalesce_explicit_batches(drained):
                                    channel.defer_batch(batch)
                            continue

                        await self._apply_scan_result(
                            project_name,
                            channel,
                            stamp,
                            snapshot,
                            covered_sources,
                            batches=drained,
                        )
                        channel.last_drain_monotonic = time.monotonic()
                finally:
                    for batch in drained:
                        with contextlib.suppress(ValueError):
                            channel.inflight_batches.remove(batch)
        finally:
            if channel.drain_task is asyncio.current_task():
                channel.drain_task = None
                if (
                    channel.pending_batches
                    and self._channels.get(project_name) is channel
                    and channel.sse.has_subscribers
                ):
                    task = asyncio.create_task(
                        self._drain_explicit_batches(project_name, channel),
                        name=f"batch-drain-{project_name}",
                    )
                    channel.drain_task = task
                    self._pending_batch_tasks.add(task)
                    task.add_done_callback(self._pending_batch_tasks.discard)

    def _broadcast_changes(
        self,
        project_name: str,
        channel: _ProjectChannel,
        *,
        fingerprint: str,
        source: ProjectChangeSource,
        origin: ChangeSource,
        changes: list[dict[str, Any]],
    ) -> None:
        """向订阅者广播一批变更（轮询扫描与显式重建两条路径共用同一 payload 形状）。"""
        pending = [
            change
            for change in changes
            if change.get("entity_type") in SKELETON_ENTITY_TYPES.values() and "position" not in change
        ]
        for change, location in zip(
            pending, self.locate_items(project_name, [c["entity_id"] for c in pending]), strict=True
        ):
            change.update(
                item_id=location["item_id"],
                location_status=location["status"],
                position=location["position"],
                episode=change.get("episode") or location["episode"],
            )
        for change in changes:
            if not change.get("target") and (target := _event_target(change)):
                change["target"] = target.model_dump(exclude_none=True)
        payload = {
            "project_name": project_name,
            "batch_id": uuid.uuid4().hex,
            "fingerprint": fingerprint,
            "generated_at": _utc_now_iso(),
            "source": source,
            "origin": origin.model_dump(exclude_none=True),
            "changes": changes,
        }
        batch = ProjectChangeBatchPayload.model_validate(payload)
        channel.sse.broadcast(("changes", batch.model_dump(exclude_unset=True)))

    def _sweep_uncovered_changes(
        self,
        previous: ProjectSnapshot | None,
        snapshot: ProjectSnapshot,
        covered: list[_ExplicitBatch],
    ) -> list[dict[str, Any]]:
        """新快照相对基线多出、而任何在途显式批次都未描述的变更。

        重建读盘会捎带任何已落盘的变更，而本批 changes 只描述发布方自己那一件事。
        新快照被无条件写回基线，捎带进来的变更若不在本次广播里，后续扫描与基线已无
        差异，就再没有任何机制为它补发——故在此对基线做一次 diff 补发未覆盖的部分。

        在途和延迟批次按身份合并覆盖字段。任一方没有字段时仍按整条去重。
        若产物已落盘但 emit 晚于本次读盘返回，该身份尚未在册，仍可能重复一次。
        """
        if previous is None:
            return []
        fields_by_identity: dict[tuple[Any, Any, Any], set[str] | None] = {}
        for _, explicit in covered:
            for change in explicit:
                identity = _change_identity(change)
                if not (fields := change.get("fields")):
                    fields_by_identity[identity] = None
                elif (known := fields_by_identity.setdefault(identity, set())) is not None:
                    known.update(fields)

        uncovered = []
        for change in diff_snapshots(previous, snapshot):
            identity = _change_identity(change)
            if identity in fields_by_identity:
                known = fields_by_identity[identity]
                if known is None or not (fields := change.get("fields")):
                    continue
                change["fields"] = [name for name in fields if name not in known]
                if not change["fields"]:
                    continue
            uncovered.append(change)
        return uncovered

    def _build_incremental_snapshot(
        self, project_name: str, stamp: ProjectInputStamp, channel: _ProjectChannel | None
    ) -> ProjectSnapshot:
        """仅重读并重算 FileIdentity 变更的剧本，复用未变剧本的投影与摘要。"""
        project_path = self.pm.get_project_path(project_name)
        with project_metadata_lock(project_path, journal=False):
            project = self.pm.load_project(project_name)

        prev_cache = channel.script_cache if channel is not None else {}
        new_cache: dict[str, _ScriptCacheEntry] = {}
        script_projections: dict[str, tuple[dict[str, Any], str]] = {}

        for label, identity in stamp:
            if not label.startswith("scripts/"):
                continue
            script_name = label.removeprefix("scripts/")
            cached = prev_cache.get(script_name)
            if cached is not None and cached[0] == identity:
                new_cache[script_name] = cached
                script_projections[script_name] = (cached[1], cached[2])
                continue
            try:
                script = self.pm.load_script_readonly(project_name, script_name)
            except Exception:
                logger.warning("跳过无法解析的剧本快照 project=%s file=%s", project_name, script_name)
                continue
            proj, digest = script_projection_and_digest(script)
            new_cache[script_name] = (identity, proj, digest)
            script_projections[script_name] = (proj, digest)

        if channel is not None:
            channel.script_cache = new_cache
        return build_snapshot_from_projections(project, script_projections)

    def _rebuild_snapshot(
        self, project_name: str, channel: _ProjectChannel | None = None
    ) -> tuple[ProjectInputStamp, ProjectSnapshot]:
        """同步方法（在线程池中执行）：只读加载项目状态并归一成快照，连同读盘前的输入标识。

        标识取在读盘之前：读盘期间落盘的变更只会让下一轮标识比对判为已变，多重建一次，
        不会把更新的盘面误记成旧标识下的快照。项目目录被删除/替换（``(st_dev, st_ino)``
        变化）时清空逐剧本缓存，确保绝不复用旧目录快照。
        """
        dir_id = _project_dir_identity(self.pm, project_name)
        if channel is not None:
            if channel.project_dir_identity is not None and channel.project_dir_identity != dir_id:
                channel.script_cache.clear()
                channel.input_stamp = None
            channel.project_dir_identity = dir_id
        stamp = project_input_stamp(self.pm, project_name)
        if self._uses_default_reader:
            return stamp, self._build_incremental_snapshot(project_name, stamp, channel)
        return stamp, build_snapshot(self._read_state(project_name))

    def _poll_snapshot(
        self,
        project_name: str,
        known_stamp: ProjectInputStamp | None,
        channel: _ProjectChannel | None = None,
    ) -> tuple[ProjectInputStamp, ProjectSnapshot | None]:
        """同步方法（在线程池中执行）：轮询用的重建——目录标识与输入标识均未变时跳过，快照返回 ``None``。"""
        dir_id = _project_dir_identity(self.pm, project_name)
        dir_changed = (
            channel is not None and channel.project_dir_identity is not None and channel.project_dir_identity != dir_id
        )
        if channel is not None:
            if dir_changed:
                channel.script_cache.clear()
                channel.input_stamp = None
            channel.project_dir_identity = dir_id
        stamp = project_input_stamp(self.pm, project_name)
        if not dir_changed and stamp == known_stamp:
            return stamp, None
        if self._uses_default_reader:
            return stamp, self._build_incremental_snapshot(project_name, stamp, channel)
        return stamp, build_snapshot(self._read_state(project_name))

    def _project_directory_gone(self, project_name: str) -> bool:
        """判定项目目录当前是否确已不存在（``get_project_path`` 语义）。

        供扫描 / hint 重建路径捕获 ``FileNotFoundError`` 后做一次独立的现状复核，
        与「project.json 等深层文件缺失但目录仍在」区分——后者维持现状，按通用
        异常兜底记 ERROR，不触发终止流程。用复核而非扫描起点的一次性判断，是因为
        目录删除（如 ``shutil.rmtree``）本身非原子：扫描可能在删除过程中的任意
        中间状态命中 ``FileNotFoundError``（如 project.json 先于目录本身被移除），
        起点检查会误判为「未删除」；复核反映的是异常发生后的当前实况。
        """
        try:
            self.pm.get_project_path(project_name)
        except FileNotFoundError:
            return True
        return False

    def _handle_project_deleted(self, project_name: str, channel: _ProjectChannel) -> None:
        """项目目录已被删除：终止该通道——广播终止事件、移出注册表、取消 watch task。

        轮询扫描与 hint 重建两条路径都可能独立探测到同一次删除并落到本方法；
        按「本通道是否仍是注册表现行通道」判定是否为首次终止，避免重复广播/
        重复日志，也避免误杀同名项目重建后已注册的新通道。
        """
        if self._channels.get(project_name) is not channel:
            return
        self._evict_idle_snapshot(project_name)
        self._channels.pop(project_name, None)
        channel.sse.broadcast((PROJECT_DELETED_EVENT, {"project_name": project_name}))
        logger.info("项目已被删除，终止事件流 project=%s", project_name)
        task = channel.task
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        drain = channel.drain_task
        if drain is not None and drain is not asyncio.current_task():
            drain.cancel()

    async def _handle_scan_file_not_found(
        self, project_name: str, channel: _ProjectChannel, *, log_message: str
    ) -> bool:
        """扫描 / hint 重建路径捕获 ``FileNotFoundError`` 后的统一处理：复核目录是否确已
        消失，是则终止通道并返回 ``True``；否则维持现状按 ERROR 兜底并返回 ``False``。

        供 :meth:`_async_rebuild_and_broadcast` 与 :meth:`_watch_project` 两条独立路径
        共用，避免各自维护一份相同判定逻辑、日后修改判定条件时漏改其中一处。
        """
        if await asyncio.to_thread(self._project_directory_gone, project_name):
            self._handle_project_deleted(project_name, channel)
            return True
        logger.exception(log_message, project_name)
        return False

    async def _watch_project(self, project_name: str, channel: _ProjectChannel) -> None:
        forced = channel.snapshot is None or channel.input_stamp is None
        try:
            while channel.sse.has_subscribers:
                try:
                    async with channel.rebuild_lock:
                        if not channel.sse.has_subscribers:
                            return
                        known_stamp = None if forced or channel.snapshot is None else channel.input_stamp
                        covered_sources = channel.pending_sources
                        channel.pending_sources = set()
                        try:
                            stamp, snapshot = await asyncio.to_thread(
                                self._poll_snapshot, project_name, known_stamp, channel
                            )
                        except BaseException:
                            channel.pending_sources |= covered_sources
                            raise
                        if snapshot is not None:
                            if not channel.ready_event.is_set():
                                # Initial snapshot / idle-reconnect refresh: update baseline silently
                                # before ready_event fires so the subscriber gets one fresh snapshot.
                                channel.input_stamp = stamp
                                channel.snapshot = snapshot
                            else:
                                await self._apply_scan_result(project_name, channel, stamp, snapshot, covered_sources)
                except asyncio.CancelledError:
                    raise
                except FileNotFoundError:
                    if await self._handle_scan_file_not_found(
                        project_name, channel, log_message="项目事件扫描失败 project=%s"
                    ):
                        return
                except Exception:
                    logger.exception("项目事件扫描失败 project=%s", project_name)
                finally:
                    channel.ready_event.set()

                try:
                    await asyncio.wait_for(channel.scan_now.wait(), timeout=self.poll_interval)
                except TimeoutError:
                    forced = channel.scan_now.is_set()
                else:
                    forced = True
                finally:
                    channel.scan_now.clear()
        except asyncio.CancelledError:
            raise

    async def _apply_scan_result(
        self,
        project_name: str,
        channel: _ProjectChannel,
        stamp: ProjectInputStamp,
        snapshot: ProjectSnapshot,
        covered_sources: set[ProjectChangeSource],
        *,
        batches: list[_ExplicitBatch] | None = None,
    ) -> None:
        """在事件循环线程中更新基线，先交付显式批次，再补扫未覆盖的变更。"""
        # 线程池可能在 to_thread 让出执行权前就完成读盘。持有重建锁让已排队的
        # call_soon_threadsafe 回调先登记在途批次，避免扫描抢先广播同一变更。
        await asyncio.sleep(0)
        if self._channels.get(project_name) is not channel or not channel.sse.has_subscribers:
            return
        channel.input_stamp = stamp
        previous = channel.snapshot
        channel.snapshot = snapshot
        deferred, channel.deferred_batches = channel.deferred_batches, []
        covered = channel.inflight_batches + deferred
        to_deliver = list(deferred)
        if batches:
            to_deliver.extend(batches)
        for origin, explicit in _coalesce_explicit_batches(to_deliver):
            source: ProjectChangeSource = (
                "webui" if origin.kind == "webui" else "filesystem" if origin.kind == "unknown" else "worker"
            )
            self._broadcast_changes(
                project_name,
                channel,
                fingerprint=snapshot.fingerprint,
                source=source,
                origin=origin,
                changes=[dict(change) for change in explicit],
            )

        if previous is None or previous.fingerprint == snapshot.fingerprint:
            return
        changes = self._sweep_uncovered_changes(previous, snapshot, covered)
        if not changes:
            return

        self._broadcast_changes(
            project_name,
            channel,
            fingerprint=snapshot.fingerprint,
            source=self._settled_source(channel, covered_sources),
            origin=UnknownSource(),
            changes=changes,
        )

    def _build_snapshot_payload(
        self,
        project_name: str,
        channel: _ProjectChannel,
    ) -> dict[str, Any]:
        return {
            "project_name": project_name,
            "fingerprint": channel.snapshot.fingerprint if channel.snapshot is not None else "",
            "generated_at": _utc_now_iso(),
        }

    @staticmethod
    def _settled_source(channel: _ProjectChannel, covered_sources: set[ProjectChangeSource]) -> ProjectChangeSource:
        """hint 仅用于旧版 source。扫描也会读到尚未发 hint 的写入，不能据此推断 origin。"""
        sources = covered_sources | channel.pending_sources
        if "worker" in sources:
            return "worker"
        if "webui" in sources:
            return "webui"
        return "filesystem"
