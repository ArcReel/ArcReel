"""Context-isolated runtime container registry backed by a single atomic ContextVar.

Provides atomic multi-container binding for ``LibRuntimeScope`` and
``ServerRuntimeScope`` so overlapping async tasks, ``asyncio.to_thread`` /
``run_sync_transaction`` work, ASGI request tasks, and worker threads never
observe another scope's containers or corrupt teardown when exiting out of order.
"""

import contextlib
import contextvars
import threading
from collections.abc import Awaitable, Callable, Generator, Mapping
from typing import Any

_defaults_lock = threading.RLock()
_default_containers: dict[str, Any] = {}
_scope_var: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "arcreel_runtime_containers",
    default=None,
)


def get_runtime_container[T](slot: str, default_factory: Callable[[], T]) -> T:
    """Return the active container for *slot* in the current context, or the process default."""
    scoped = _scope_var.get()
    if scoped is not None and slot in scoped:
        return scoped[slot]
    with _defaults_lock:
        existing = _default_containers.get(slot)
        if existing is None:
            existing = default_factory()
            _default_containers[slot] = existing
        return existing


def set_runtime_container[T](slot: str, value: T, default_factory: Callable[[], T]) -> T:
    """Replace *slot* in the active scope (or process defaults if unbound) and return the prior owner."""
    scoped = _scope_var.get()
    if scoped is not None:
        previous = scoped.get(slot)
        if previous is None:
            previous = get_runtime_container(slot, default_factory)
        updated = dict(scoped)
        updated[slot] = value
        _scope_var.set(updated)
        return previous
    with _defaults_lock:
        previous = _default_containers.get(slot)
        if previous is None:
            previous = default_factory()
        _default_containers[slot] = value
        return previous


@contextlib.contextmanager
def bind_runtime_containers(updates: Mapping[str, Any]) -> Generator[None]:
    """Atomically bind *updates* into this context's single ContextVar map and reset on exit."""
    current = _scope_var.get()
    next_map = dict(current) if current is not None else {}
    next_map.update(updates)
    token = _scope_var.set(next_map)
    try:
        yield
    finally:
        _scope_var.reset(token)


@contextlib.contextmanager
def bind_default_runtime_containers(updates: Mapping[str, Any]) -> Generator[None]:
    """Replace process-default containers for the duration of a single-process test/CLI scope."""
    with _defaults_lock:
        previous = {slot: _default_containers.get(slot) for slot in updates}
        _default_containers.update(updates)
    try:
        yield
    finally:
        with _defaults_lock:
            for slot, old in previous.items():
                if old is None:
                    _default_containers.pop(slot, None)
                else:
                    _default_containers[slot] = old


# The image runtime owns the concrete signature. Infrastructure cannot import assembly types.
type _AsyncResolver = Callable[..., Awaitable[Any]]


def register_agent_image_resolver(resolver: _AsyncResolver | None) -> _AsyncResolver | None:
    return set_runtime_container("agent_image_resolver", resolver, lambda: None)


def get_agent_image_resolver() -> _AsyncResolver | None:
    return get_runtime_container("agent_image_resolver", lambda: None)


@contextlib.contextmanager
def bind_agent_image_resolver(resolver: _AsyncResolver | None) -> Generator[None]:
    with bind_runtime_containers({"agent_image_resolver": resolver}):
        yield
