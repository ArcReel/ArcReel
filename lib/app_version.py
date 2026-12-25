"""ArcReel 的应用版本：取自仓库根的 ``pyproject.toml``（release-please 维护）。"""

import threading
import tomllib
from collections.abc import Callable
from pathlib import Path

PYPROJECT_PATH = Path(__file__).resolve().parents[1] / "pyproject.toml"


def load_app_version(pyproject_path: Path) -> str:
    """从给定 pyproject 读版本号；不缓存。读不到或为空时抛错。"""
    with pyproject_path.open("rb") as f:
        data = tomllib.load(f)

    version = str(data["project"]["version"]).strip()
    if not version:
        raise RuntimeError("project.version is empty")
    return version


class AppVersionStore:
    """Owns the cached application version for one runtime lifecycle."""

    def __init__(
        self,
        *,
        version: str | None = None,
        pyproject_path: Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._explicit_version = version
        self._pyproject_path = pyproject_path
        self._cached_key: tuple[Path, Callable[[Path], str]] | None = None
        self._cached_version: str | None = None

    def version(self) -> str:
        with self._lock:
            if self._explicit_version is not None:
                return self._explicit_version
            path = PYPROJECT_PATH if self._pyproject_path is None else self._pyproject_path
            loader = load_app_version
            key = (path, loader)
            if self._cached_key == key and self._cached_version is not None:
                return self._cached_version
            resolved = loader(path)
            self._cached_key = key
            self._cached_version = resolved
            return resolved


from lib.infra.runtime_context import get_runtime_container

_APP_VERSION_SLOT = "app_version"


def get_app_version_store() -> AppVersionStore:
    """Return the active :class:`AppVersionStore` container."""
    return get_runtime_container(_APP_VERSION_SLOT, AppVersionStore)


def app_version() -> str:
    """当前应用版本，按当前生命周期容器缓存一次。"""
    return get_app_version_store().version()
