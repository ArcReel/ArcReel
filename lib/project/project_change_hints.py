"""
Lightweight project change hint bus used by the workspace realtime layer.
"""

import logging
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from threading import RLock
from typing import Any, Literal

from lib.i18n import DEFAULT_LOCALE, _
from lib.project.focus import ChangeSource, UnknownSource, WindowSource, WorkerSource

logger = logging.getLogger(__name__)

ProjectChangeSource = Literal["webui", "worker", "filesystem"]
ProjectChangeListener = Callable[[str, ProjectChangeSource, tuple[str, ...]], None]
ProjectChangeBatch = dict[str, Any]
ProjectChangeBatchListener = Callable[
    [str, ProjectChangeSource, tuple[ProjectChangeBatch, ...]],
    None,
]

_current_source: ContextVar[ProjectChangeSource] = ContextVar(
    "project_change_source",
    default="filesystem",
)
_origin: ContextVar[ChangeSource | None] = ContextVar("change_origin", default=None)


@contextmanager
def change_origin(origin: ChangeSource):
    """入口绑定写入者，内部服务的粗粒度 webui/worker 标签不能覆盖它。"""
    token = _origin.set(origin)
    try:
        yield
    finally:
        _origin.reset(token)


def current_origin(source: ProjectChangeSource) -> ChangeSource:
    if origin := _origin.get():
        return origin
    if source == "webui":
        return WindowSource()
    if source == "worker":
        return WorkerSource()
    return UnknownSource()


_listeners: list[ProjectChangeListener] = []
_batch_listeners: list[ProjectChangeBatchListener] = []
_listeners_lock = RLock()


def changed_fields(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """只广播有变化的字段名，区分缺失与显式 null。"""
    missing = object()
    return sorted(key for key in before.keys() | after.keys() if before.get(key, missing) != after.get(key, missing))


def build_change_label(label_key: str, **params: Any) -> dict[str, Any]:
    """Build the label triplet carried by one project change.

    ``label_key`` + ``label_params`` 是稳定契约，界面按用户语言查表成文；``label`` 是同一
    条目的默认语言渲染结果，只服务日志与不识别 key 的旧消费方，不作为界面文案来源。
    """
    return {
        "label": _(f"event_label_{label_key}", locale=DEFAULT_LOCALE, **params),
        "label_key": label_key,
        "label_params": dict(params),
    }


def get_project_change_source() -> ProjectChangeSource:
    """Return the current source label for project mutations."""
    return _current_source.get()


@contextmanager
def project_change_source(source: ProjectChangeSource):
    """Temporarily tag project mutations with a source label."""
    token = _current_source.set(source)
    try:
        yield
    finally:
        _current_source.reset(token)


def emit_project_change_hint(
    project_name: str,
    source: ProjectChangeSource | None = None,
    changed_paths: Iterable[str] | None = None,
) -> None:
    """Notify listeners that project files were just written."""
    resolved_source = source or get_project_change_source()
    paths = tuple(dict.fromkeys(str(path) for path in (changed_paths or ())))
    with _listeners_lock:
        listeners = list(_listeners)

    for listener in listeners:
        try:
            listener(project_name, resolved_source, paths)
        except Exception:
            logger.exception("项目变更 hint listener 执行失败")


def register_project_change_listener(
    listener: ProjectChangeListener,
) -> Callable[[], None]:
    """Register a listener. Returns an unregister callback."""
    with _listeners_lock:
        _listeners.append(listener)

    def unregister() -> None:
        with _listeners_lock:
            try:
                _listeners.remove(listener)
            except ValueError:
                return

    return unregister


def emit_project_change_batch(
    project_name: str,
    changes: Iterable[ProjectChangeBatch],
    source: ProjectChangeSource | None = None,
) -> None:
    """Notify listeners with a ready-to-broadcast project change batch."""
    resolved_source = source or get_project_change_source()
    payload = tuple(dict(change) for change in changes)
    if not payload:
        return

    with _listeners_lock:
        listeners = list(_batch_listeners)

    for listener in listeners:
        try:
            listener(project_name, resolved_source, payload)
        except Exception:
            logger.exception("项目变更 batch listener 执行失败")


def register_project_change_batch_listener(
    listener: ProjectChangeBatchListener,
) -> Callable[[], None]:
    """Register a batch listener. Returns an unregister callback."""
    with _listeners_lock:
        _batch_listeners.append(listener)

    def unregister() -> None:
        with _listeners_lock:
            try:
                _batch_listeners.remove(listener)
            except ValueError:
                return

    return unregister
