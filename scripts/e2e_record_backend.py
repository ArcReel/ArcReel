"""录制前端页面级套件接口替身用的后端，由 ``frontend/e2e/record-fixtures.ts`` 启动，不单独运行。

替身只应随代码变化。生产后端有三项输入随录制当天的环境而变，这里在导入应用之前固定：

- 目录数据：读测试目录数据 ``tests/fixtures/catalog.json``（与后端测试共用），不读出厂快照。出厂快照随发版刷新成
  目录数据仓库的最新数据。
- 生命周期判定的「今天」：固定为这份数据的数据集日期，与根 conftest 的 ``use_test_catalog_data`` 一致。
- 应用版本：固定为 :data:`RECORDED_APP_VERSION`。

此外，智能体 CLI 状态与录制机器上装了哪些 CLI 无关，各引擎一律录成「未安装」，见 :func:`pin_agent_clis`。

系统时钟从测试数据集日期起走，避免真实日期越过全部关停日期后，日期漂移检查失效。
``--perturb`` 在固定之前换掉这三项之下的真实来源：系统时钟前移、出厂快照目录置空、pyproject 版本号改写。
``record-fixtures.ts --check`` 用它和不加 ``--perturb`` 的后端各录一次，比对两份替身。
"""

import argparse
import asyncio
import json
import os
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import time_machine

from arcreel_catalog_core import CatalogData, parse_catalog

ROOT = Path(__file__).resolve().parent.parent
TEST_CATALOG_FILE = ROOT / "tests" / "fixtures" / "catalog.json"

#: 录制时的应用版本。取得足够大，目录与端点定义里的最低应用版本门槛都判为满足；版本门槛的其他状态由场景替换。
RECORDED_APP_VERSION = "999.0.0"

#: ``--perturb`` 把系统时钟前移的天数：跨过测试目录数据里登记的关停日期。
PERTURB_CLOCK_SHIFT = timedelta(days=1000)
#: ``--perturb`` 改写成的 pyproject 版本号，低于任何已发布的版本。
PERTURB_APP_VERSION = "0.0.1"


def perturb_sources(workdir: Path) -> None:
    """换掉出厂快照与应用版本的真实来源。须在 :func:`pin_inputs` 与导入 ``server`` 之前调用。"""
    from lib import app_version
    from lib.catalog import query

    empty_snapshot = workdir / "snapshot"
    empty_snapshot.mkdir()
    query.SNAPSHOT_DIR = empty_snapshot

    pyproject = workdir / "pyproject.toml"
    pyproject.write_text(f'[project]\nname = "arcreel"\nversion = "{PERTURB_APP_VERSION}"\n', encoding="utf-8")
    app_version.PYPROJECT_PATH = pyproject


def pin_inputs(data: CatalogData) -> None:
    """固定目录数据、生命周期的「今天」与应用版本。须在导入 ``server`` 之前调用：``server`` 下的模块按名字导入
    ``load_app_version``，导入之后再替换就换不到它们。
    """
    from lib import app_version
    from lib.catalog import lifecycle, query

    today = datetime.fromisoformat(data.dataset_version).date()

    def recorded_catalog() -> CatalogData:
        return data

    def recorded_today() -> date:
        return today

    def recorded_app_version(_pyproject_path: Path) -> str:
        return RECORDED_APP_VERSION

    query.factory_snapshot = recorded_catalog
    lifecycle.utc_today = recorded_today
    app_version.load_app_version = recorded_app_version


def pin_agent_clis() -> None:
    """让 ``/agent/cli/status`` 不随录制机器上装了哪些智能体 CLI 而变：显式路径环境变量与 PATH 查找都视为未安装。

    托管目录在全新的数据目录下本就为空，各引擎都录成「未安装」。
    """
    from lib.agent import cli_lifecycle

    for spec in cli_lifecycle.CLI_ENGINE_SPECS.values():
        os.environ.pop(spec.env_path_var, None)

    def no_cli_on_path(*_args: Any, **_kwargs: Any) -> None:
        return None

    cli_lifecycle._find_in_search_path = no_cli_on_path


def install_progress_recording() -> None:
    from lib.backends.text_backends.base import TextProgress
    from lib.backends.text_backends.streaming import current_text_task
    from lib.generation.generation_queue import GenerationQueue
    from lib.generation.generation_worker import GenerationWorker
    from server import app as backend

    ready = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    class _RecordingQueue(GenerationQueue):
        """Gate worker claims to the explicit progress-recording window.

        Keeping the worker online (lease active) while pausing claims outside
        ``/__record/start-progress`` ensures subsequent submission recordings
        such as ``POST .../script-plan`` always observe the deterministic
        ``queued`` state instead of racing the background worker loop into
        ``running``.
        """

        def __init__(self) -> None:
            super().__init__()
            self.claim_enabled = False

        async def claim_next_task(
            self,
            media_type: str,
            *,
            pool_full_providers: frozenset[str] | None = None,
            owned_task_ids: frozenset[str] = frozenset(),
        ) -> dict[str, Any] | None:
            if not self.claim_enabled:
                return None
            return await super().claim_next_task(
                media_type,
                pool_full_providers=pool_full_providers,
                owned_task_ids=owned_task_ids,
            )

    recording_queue = _RecordingQueue()
    progress_task_id: str | None = None

    async def execute(task: dict[str, Any], *, claimed_provider_id: str | None) -> dict[str, Any]:
        del claimed_provider_id
        context = current_text_task()
        if context is None or context.on_progress is None or task["project_name"] != "progress-demo":
            raise RuntimeError("Unexpected task in fixture recorder")
        context.on_progress(TextProgress("waiting", "claude-sonnet-4"))
        ready.set()
        try:
            await asyncio.wait_for(release.wait(), timeout=15)
            return {}
        finally:
            finished.set()

    backend.create_generation_worker = lambda: GenerationWorker(
        queue=recording_queue,
        executor=execute,
        resume_executor=backend.execute_resume_video_task,
    )

    @backend.app.post("/__record/start-progress", include_in_schema=False)
    async def start_progress() -> None:
        nonlocal progress_task_id
        worker = backend.app.state.generation_worker
        ready.clear()
        release.clear()
        finished.clear()
        recording_queue.claim_enabled = True
        try:
            enqueued = await worker.queue.enqueue_task(
                project_name="progress-demo",
                task_type="text_episode_script",
                media_type="text",
                resource_id="episode-1",
                payload={"episode": 1},
            )
            progress_task_id = str(enqueued["task_id"])
            worker.wake()
            await asyncio.wait_for(ready.wait(), timeout=15)
        finally:
            recording_queue.claim_enabled = False

    @backend.app.post("/__record/finish-progress", include_in_schema=False)
    async def finish_progress() -> None:
        worker = backend.app.state.generation_worker
        recording_queue.claim_enabled = False
        release.set()
        await asyncio.wait_for(finished.wait(), timeout=15)
        if progress_task_id is None:
            return
        deadline = asyncio.get_running_loop().time() + 15.0
        while asyncio.get_running_loop().time() < deadline:
            row = await worker.queue.get_task(progress_task_id)
            if row is not None:
                if row["status"] == "succeeded":
                    return
                if row["status"] in {"failed", "cancelled"}:
                    raise RuntimeError(
                        f"Progress recording task {progress_task_id} ended with {row['status']}: {row.get('error')}"
                    )
            await asyncio.sleep(0.05)
        raise TimeoutError(f"Progress recording task {progress_task_id} did not settle")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--perturb", action="store_true", help="换掉系统时钟、出厂快照与版本号的真实来源")
    args = parser.parse_args()

    os.environ["ARCREEL_SKIP_LEGACY_LOG_MIGRATION"] = "1"

    # 后端启动时拒绝父进程环境里的供应商密钥；录制环境本就没有配置供应商，开发者 shell 里导出的密钥不带进来。
    from lib.config.env_keys import PROVIDER_SECRET_KEYS

    for key in PROVIDER_SECRET_KEYS:
        os.environ.pop(key, None)

    data = parse_catalog(json.loads(TEST_CATALOG_FILE.read_text(encoding="utf-8")))
    clock = datetime.fromisoformat(data.dataset_version)
    if args.perturb:
        clock += PERTURB_CLOCK_SHIFT
    with (
        tempfile.TemporaryDirectory(prefix="arcreel-e2e-record-") as workdir,
        time_machine.travel(clock, tick=True),
    ):
        if args.perturb:
            perturb_sources(Path(workdir))
        pin_inputs(data)

        import uvicorn

        from server.agent_runtime.drivers.claude_code import ClaudeCodeDriver
        from server.app import app
        from server.routers.agent.agent_config import get_driver_registry

        get_driver_registry().register(ClaudeCodeDriver(default_cli_path=str(Path(workdir) / "missing-claude")))
        pin_agent_clis()
        install_progress_recording()
        uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
