"""Full server+lib runtime scope coordinating lifecycle-owned instance containers."""

import contextlib
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

from lib.app_version import AppVersionStore
from lib.catalog.official_sync import OfficialSyncState
from lib.catalog.query import CatalogRuntime
from lib.infra.app_data_dir import AppDataDirStore
from lib.infra.content_digest import FileDigestCache
from lib.infra.env_init import EnvFileState
from lib.infra.ffmpeg import FfmpegRuntime
from lib.runtime_scope import LibRuntimeScope, bind_lib_runtime
from server.http.auth import AuthRuntimeState, bind_auth_runtime
from server.services.tasks.generation_context import BackendCache, bind_backend_cache


@dataclass(frozen=True, slots=True)
class ServerRuntimeScope:
    """Handle to all lifecycle-owned ``lib`` and ``server`` containers active in a scope."""

    lib: LibRuntimeScope
    auth: AuthRuntimeState
    backend_cache: BackendCache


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
    auth_runtime: AuthRuntimeState | None = None,
    backend_cache: BackendCache | None = None,
) -> Generator[ServerRuntimeScope]:
    """Bind isolated ``lib`` and ``server`` runtime containers for the duration of the block."""
    with (
        bind_lib_runtime(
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
        ) as lib_scope,
        bind_auth_runtime(auth_runtime) as auth_state,
        bind_backend_cache(backend_cache) as cache,
    ):
        yield ServerRuntimeScope(lib=lib_scope, auth=auth_state, backend_cache=cache)
