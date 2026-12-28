"""项目删除与覆盖导入共用的收尾，以及已删除项目恢复时的记录改回。"""

from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager
from pathlib import Path

from lib.db.engine import AsyncSessionFactory
from lib.db.repositories.project_records import restore_project_records, retire_project_records
from lib.infra.async_thread import EventLoopBridge, run_noninterruptible_async
from lib.material.formal_objects import retiring_project_references
from lib.project.project_manager import get_project_manager
from lib.project.task_project_claim import restore_task_project_claims, revoke_task_project_claims
from server.services.media_evaluation.coordinator import project_file_permit


@asynccontextmanager
async def retiring_project(session_factory: AsyncSessionFactory, project_dir: Path) -> AsyncGenerator[str]:
    """收尾目录 ``project_dir`` 里的现有项目，``async with`` 块拿到墓碑名，在块里把项目目录移成同名的已删除项目。"""
    project_name = project_dir.name
    # 收尾读取会先恢复项目日志。直到目录移走前，不能让新的改名日志随目录进入回收站。
    async with (
        project_file_permit(project_name),
        get_project_manager().model_rename_lock(),
        session_factory() as session,
        retiring_project_references(session, project_name, project_dir),
    ):
        tombstone, running_task_ids = await retire_project_records(session, project_name)
        revoke_task_project_claims(running_task_ids)
        try:
            yield tombstone
            await run_noninterruptible_async(session.commit())
        except BaseException:
            await session.rollback()
            restore_task_project_claims(running_task_ids)
            raise


async def restore_retired_project(
    session_factory: AsyncSessionFactory,
    tombstone: str,
    project_dir: Path,
) -> None:
    """已删除项目恢复到 ``project_dir`` 后，把墓碑名 ``tombstone`` 下的记录改回恢复后的项目名并提交。"""
    async with session_factory() as session:
        await restore_project_records(session, tombstone, project_dir.name)
        await run_noninterruptible_async(session.commit())


type RetireProject = Callable[[Path], AbstractContextManager[str]]


def retire_project_on(bridge: EventLoopBridge, session_factory: AsyncSessionFactory) -> RetireProject:
    @contextmanager
    def _retire(project_dir: Path) -> Generator[str]:
        retirement = retiring_project(session_factory, project_dir)
        tombstone = bridge.run(retirement.__aenter__())
        try:
            yield tombstone
        except BaseException as exc:
            bridge.run(retirement.__aexit__(type(exc), exc, exc.__traceback__))
            raise
        bridge.run(retirement.__aexit__(None, None, None))

    return _retire


__all__ = ["RetireProject", "restore_retired_project", "retire_project_on", "retiring_project"]
