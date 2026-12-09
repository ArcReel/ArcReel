"""Process-level runtime scope coordinating lifecycle-owned ``lib`` containers.

Provides a single context manager to bind isolated data-root, digest-cache,
env-file, catalog, official-sync, app-version, and optional ffmpeg containers
without relying on global reset hooks.
"""

import contextlib
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

from lib.app_version import AppVersionStore, bind_app_version, get_app_version_store
from lib.catalog.official_sync import OfficialSyncState, bind_official_sync_state
from lib.catalog.query import CatalogRuntime, bind_catalog_runtime
from lib.infra.app_data_dir import AppDataDirStore, bind_app_data_dir
from lib.infra.content_digest import FileDigestCache, bind_file_digest_cache
from lib.infra.env_init import EnvFileState, bind_env_file_state
from lib.infra.ffmpeg import FfmpegRuntime, bind_ffmpeg_runtime, get_ffmpeg_runtime


@dataclass(frozen=True, slots=True)
class LibRuntimeScope:
    """Handle to all lifecycle-owned ``lib`` runtime containers active in a scope."""

    app_data_dir: AppDataDirStore
    file_digest_cache: FileDigestCache
    env_file_state: EnvFileState
    catalog: CatalogRuntime
    official_sync: OfficialSyncState
    app_version: AppVersionStore
    ffmpeg: FfmpegRuntime


@contextlib.contextmanager
def bind_lib_runtime(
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
) -> Generator[LibRuntimeScope]:
    """Bind fresh lifecycle-owned ``lib`` containers for the duration of the block."""
    with contextlib.ExitStack() as stack:
        data_store = stack.enter_context(bind_app_data_dir(data_dir, store=app_data_dir_store))
        digest_cache = stack.enter_context(bind_file_digest_cache(file_digest_cache))
        env_state = stack.enter_context(bind_env_file_state(env_file_state))
        catalog_rt = stack.enter_context(bind_catalog_runtime(catalog_runtime))
        sync_state = stack.enter_context(bind_official_sync_state(official_sync_state))
        if app_version_store is not None or isolate_app_version:
            version_store = stack.enter_context(bind_app_version(store=app_version_store))
        else:
            version_store = get_app_version_store()
        if ffmpeg_runtime is not None or isolate_ffmpeg:
            ffmpeg_rt = stack.enter_context(bind_ffmpeg_runtime(ffmpeg_runtime))
        else:
            ffmpeg_rt = get_ffmpeg_runtime()
        yield LibRuntimeScope(
            app_data_dir=data_store,
            file_digest_cache=digest_cache,
            env_file_state=env_state,
            catalog=catalog_rt,
            official_sync=sync_state,
            app_version=version_store,
            ffmpeg=ffmpeg_rt,
        )
