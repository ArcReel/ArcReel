"""Application data root resolution.

Centralizes where ArcReel stores per-deployment data (projects, SQLite DB,
generated assets, system config). Decoupling this from the repository layout
lets the same backend code run under varied deployment shapes that don't keep
data alongside the source tree.

Resolution order:
    1. ``ARCREEL_DATA_DIR`` — explicit override
    2. ``AI_ANIME_PROJECTS`` — legacy alias kept for backward compatibility
    3. ``PROJECT_ROOT / "projects"`` — default

Relative paths resolve against :data:`lib.infra.env_init.PROJECT_ROOT`. The directory
is created on first call.
"""

import contextlib
import os
import threading
from collections.abc import Generator
from pathlib import Path

from lib.infra.env_init import PROJECT_ROOT

_ENV_KEYS: tuple[str, ...] = ("ARCREEL_DATA_DIR", "AI_ANIME_PROJECTS")


def _resolve_from_env(project_root: Path) -> Path:
    for env_key in _ENV_KEYS:
        raw = os.environ.get(env_key, "").strip()
        if not raw:
            continue
        path = Path(raw)
        if not path.is_absolute():
            path = project_root / path
        path.mkdir(parents=True, exist_ok=True)
        return path.resolve()
    default = (project_root / "projects").resolve()
    default.mkdir(parents=True, exist_ok=True)
    return default


class AppDataDirStore:
    """Owns the resolved application data root for one runtime lifecycle.

    Resolves lazily on first :meth:`resolve` call so binding a fresh store does not touch
    the filesystem until production code actually accesses the data root.
    """

    def __init__(self, explicit_dir: Path | None = None, *, project_root: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._explicit_dir = explicit_dir
        self._cached_path: Path | None = None
        if explicit_dir is not None:
            root = PROJECT_ROOT if project_root is None else project_root
            path = explicit_dir if explicit_dir.is_absolute() else root / explicit_dir
            path.mkdir(parents=True, exist_ok=True)
            self._cached_path = path.resolve()

    def resolve(self, *, project_root: Path | None = None) -> Path:
        root = PROJECT_ROOT if project_root is None else project_root
        with self._lock:
            if self._cached_path is not None:
                return self._cached_path
            if self._explicit_dir is not None:
                path = self._explicit_dir if self._explicit_dir.is_absolute() else root / self._explicit_dir
                path.mkdir(parents=True, exist_ok=True)
                self._cached_path = path.resolve()
            else:
                self._cached_path = _resolve_from_env(root)
            return self._cached_path


_state_lock = threading.RLock()
from lib.infra.runtime_context import bind_runtime_containers, get_runtime_container, set_runtime_container

_APP_DATA_DIR_SLOT = "app_data_dir"


def get_app_data_dir_store() -> AppDataDirStore:
    """Return the active :class:`AppDataDirStore` instance."""
    return get_runtime_container(_APP_DATA_DIR_SLOT, AppDataDirStore)


def set_app_data_dir_store(store: AppDataDirStore) -> AppDataDirStore:
    """Install *store* as the active data-root owner and return the previous one."""
    return set_runtime_container(_APP_DATA_DIR_SLOT, store, AppDataDirStore)


@contextlib.contextmanager
def bind_app_data_dir(
    path: Path | None = None,
    *,
    store: AppDataDirStore | None = None,
) -> Generator[AppDataDirStore]:
    """Bind an isolated :class:`AppDataDirStore` for the duration of the block."""
    if path is not None and store is not None:
        raise ValueError("Pass either path or store, not both")
    next_store = store if store is not None else AppDataDirStore(path)
    with bind_runtime_containers({_APP_DATA_DIR_SLOT: next_store}):
        yield next_store


def app_data_dir() -> Path:
    """Return the configured application data root (cached per active store)."""
    return get_app_data_dir_store().resolve()
