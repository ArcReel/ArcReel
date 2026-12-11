"""Full server+lib runtime scope coordinating lifecycle-owned instance containers.

Installs all 11 ``lib`` and ``server`` containers atomically in a single
``ContextVar`` swap and provides ASGI middleware propagation so every request
and lifespan task runs inside the application's bound runtime object.
"""

import contextlib
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from lib.app_version import AppVersionStore
from lib.artifacts.manifest_read_cache import ManifestReadCache
from lib.catalog.official_sync import OfficialSyncState
from lib.catalog.query import CatalogRuntime
from lib.infra.app_data_dir import AppDataDirStore
from lib.infra.content_digest import FileDigestCache
from lib.infra.env_init import EnvFileState
from lib.infra.ffmpeg import FfmpegRuntime
from lib.infra.runtime_context import bind_runtime_containers
from lib.project.project_store import ProjectManagerStore
from lib.runtime_scope import LibRuntimeScope
from server.http.auth import AuthRuntimeState
from server.services.tasks.generation_context import BackendCache

R = TypeVar("R")


@dataclass(frozen=True, slots=True)
class ServerRuntimeScope:
    """Immutable bundle of all lifecycle-owned ``lib`` and ``server`` containers."""

    lib: LibRuntimeScope
    auth: AuthRuntimeState
    backend_cache: BackendCache

    @classmethod
    def create(
        cls,
        *,
        data_dir: Path | None = None,
        app_data_dir_store: AppDataDirStore | None = None,
        file_digest_cache: FileDigestCache | None = None,
        env_file_state: EnvFileState | None = None,
        catalog_runtime: CatalogRuntime | None = None,
        official_sync_state: OfficialSyncState | None = None,
        app_version_store: AppVersionStore | None = None,
        isolate_app_version: bool = False,
        ffmpeg_runtime: FfmpegRuntime | None = None,
        isolate_ffmpeg: bool = False,
        project_manager_store: ProjectManagerStore | None = None,
        manifest_read_cache: ManifestReadCache | None = None,
        auth_runtime: AuthRuntimeState | None = None,
        backend_cache: BackendCache | None = None,
    ) -> ServerRuntimeScope:
        lib_scope = LibRuntimeScope.create(
            data_dir=data_dir,
            app_data_dir_store=app_data_dir_store,
            file_digest_cache=file_digest_cache,
            env_file_state=env_file_state,
            catalog_runtime=catalog_runtime,
            official_sync_state=official_sync_state,
            app_version_store=app_version_store,
            isolate_app_version=isolate_app_version,
            ffmpeg_runtime=ffmpeg_runtime,
            isolate_ffmpeg=isolate_ffmpeg,
            project_manager_store=project_manager_store,
            manifest_read_cache=manifest_read_cache,
        )
        return cls(
            lib=lib_scope,
            auth=auth_runtime if auth_runtime is not None else AuthRuntimeState(),
            backend_cache=backend_cache if backend_cache is not None else BackendCache(),
        )

    def as_mapping(self) -> dict[str, Any]:
        return {
            **self.lib.as_mapping(),
            "auth": self.auth,
            "backend_cache": self.backend_cache,
        }

    @contextlib.contextmanager
    def bind(self) -> Generator[ServerRuntimeScope]:
        """Atomically bind all 11 ``lib`` + ``server`` containers in the current execution context."""
        with bind_runtime_containers(self.as_mapping()):
            yield self

    def run(self, fn: Callable[..., R], *args: Any, **kwargs: Any) -> R:
        """Execute *fn* inside this runtime scope (for explicit propagation to worker threads)."""
        with self.bind():
            return fn(*args, **kwargs)


class RuntimeScopeMiddleware:
    """Pure ASGI middleware propagating an app-bound :class:`ServerRuntimeScope` to every request/lifespan task."""

    def __init__(self, app: Any, *, runtime: ServerRuntimeScope | None = None) -> None:
        self._app = app
        self._runtime = runtime

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        runtime = self._runtime
        if runtime is None:
            asgi_app = scope.get("app")
            state = getattr(asgi_app, "state", None)
            candidate = getattr(state, "runtime", None)
            if isinstance(candidate, ServerRuntimeScope):
                runtime = candidate
        if runtime is None:
            await self._app(scope, receive, send)
            return
        with runtime.bind():
            await self._app(scope, receive, send)


def attach_server_runtime(app: Any, runtime: ServerRuntimeScope) -> ServerRuntimeScope:
    """Attach *runtime* to a FastAPI/Starlette *app* and ensure ASGI middleware propagates it."""
    app.state.runtime = runtime
    if not getattr(app.state, "_runtime_scope_middleware_attached", False):
        app.add_middleware(RuntimeScopeMiddleware)
        app.state._runtime_scope_middleware_attached = True
    return runtime


@contextlib.contextmanager
def bind_server_runtime(
    *,
    data_dir: Path | None = None,
    app_data_dir_store: AppDataDirStore | None = None,
    file_digest_cache: FileDigestCache | None = None,
    env_file_state: EnvFileState | None = None,
    catalog_runtime: CatalogRuntime | None = None,
    official_sync_state: OfficialSyncState | None = None,
    app_version_store: AppVersionStore | None = None,
    isolate_app_version: bool = False,
    ffmpeg_runtime: FfmpegRuntime | None = None,
    isolate_ffmpeg: bool = False,
    project_manager_store: ProjectManagerStore | None = None,
    manifest_read_cache: ManifestReadCache | None = None,
    auth_runtime: AuthRuntimeState | None = None,
    backend_cache: BackendCache | None = None,
) -> Generator[ServerRuntimeScope]:
    """Atomically bind isolated ``lib`` and ``server`` runtime containers in this execution context."""
    scope = ServerRuntimeScope.create(
        data_dir=data_dir,
        app_data_dir_store=app_data_dir_store,
        file_digest_cache=file_digest_cache,
        env_file_state=env_file_state,
        catalog_runtime=catalog_runtime,
        official_sync_state=official_sync_state,
        app_version_store=app_version_store,
        isolate_app_version=isolate_app_version,
        ffmpeg_runtime=ffmpeg_runtime,
        isolate_ffmpeg=isolate_ffmpeg,
        project_manager_store=project_manager_store,
        manifest_read_cache=manifest_read_cache,
        auth_runtime=auth_runtime,
        backend_cache=backend_cache,
    )
    with scope.bind():
        yield scope
