"""Context-isolated runtime scope coordinating lifecycle-owned ``lib`` containers.

Provides a single immutable :class:`LibRuntimeScope` object installed atomically
through a ``ContextVar`` so concurrent async tasks, ``asyncio.to_thread`` /
``run_sync_transaction`` workers, and explicitly bound worker threads never
observe another scope's containers or corrupt teardown when exiting out of order.
"""

import contextlib
from collections.abc import Callable, Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from lib.app_version import AppVersionStore, get_app_version_store
from lib.artifacts.manifest_read_cache import ManifestReadCache
from lib.catalog.official_sync import OfficialSyncState
from lib.catalog.query import CatalogRuntime
from lib.infra.app_data_dir import AppDataDirStore
from lib.infra.content_digest import FileDigestCache
from lib.infra.env_init import EnvFileState
from lib.infra.ffmpeg import FfmpegRuntime, get_ffmpeg_runtime
from lib.infra.runtime_context import bind_runtime_containers
from lib.project.project_store import ProjectManagerStore

R = TypeVar("R")


@dataclass(frozen=True, slots=True)
class LibRuntimeScope:
    """Immutable bundle of all lifecycle-owned ``lib`` runtime containers."""

    app_data_dir: AppDataDirStore
    file_digest_cache: FileDigestCache
    env_file_state: EnvFileState
    catalog: CatalogRuntime
    official_sync: OfficialSyncState
    app_version: AppVersionStore
    ffmpeg: FfmpegRuntime
    project_manager: ProjectManagerStore
    manifest_read_cache: ManifestReadCache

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
    ) -> LibRuntimeScope:
        if data_dir is not None and app_data_dir_store is not None:
            raise ValueError("Pass either data_dir or app_data_dir_store, not both")
        return cls(
            app_data_dir=app_data_dir_store if app_data_dir_store is not None else AppDataDirStore(data_dir),
            file_digest_cache=file_digest_cache if file_digest_cache is not None else FileDigestCache(),
            env_file_state=env_file_state if env_file_state is not None else EnvFileState(),
            catalog=catalog_runtime if catalog_runtime is not None else CatalogRuntime(),
            official_sync=official_sync_state if official_sync_state is not None else OfficialSyncState(),
            app_version=(
                app_version_store
                if app_version_store is not None
                else (AppVersionStore() if isolate_app_version else get_app_version_store())
            ),
            ffmpeg=(
                ffmpeg_runtime
                if ffmpeg_runtime is not None
                else (FfmpegRuntime() if isolate_ffmpeg else get_ffmpeg_runtime())
            ),
            project_manager=(project_manager_store if project_manager_store is not None else ProjectManagerStore()),
            manifest_read_cache=(manifest_read_cache if manifest_read_cache is not None else ManifestReadCache()),
        )

    def as_mapping(self) -> dict[str, Any]:
        return {
            "app_data_dir": self.app_data_dir,
            "file_digest_cache": self.file_digest_cache,
            "env_file_state": self.env_file_state,
            "catalog": self.catalog,
            "official_sync": self.official_sync,
            "app_version": self.app_version,
            "ffmpeg_runtime": self.ffmpeg,
            "project_manager_store": self.project_manager,
            "manifest_read_cache": self.manifest_read_cache,
        }

    @contextlib.contextmanager
    def bind(self) -> Generator[LibRuntimeScope]:
        """Atomically bind all 9 ``lib`` containers in the current execution context."""
        with bind_runtime_containers(self.as_mapping()):
            yield self

    def run(self, fn: Callable[..., R], *args: Any, **kwargs: Any) -> R:
        """Execute *fn* inside this runtime scope (for explicit propagation to worker threads)."""
        with self.bind():
            return fn(*args, **kwargs)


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
    project_manager_store: ProjectManagerStore | None = None,
    manifest_read_cache: ManifestReadCache | None = None,
) -> Generator[LibRuntimeScope]:
    """Atomically bind fresh lifecycle-owned ``lib`` containers in this execution context."""
    scope = LibRuntimeScope.create(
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
    with scope.bind():
        yield scope
