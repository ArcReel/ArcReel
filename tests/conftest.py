"""Shared pytest fixtures for the ArcReel test suite.

本文件只放 fixture、收集期钩子与会话启动期的定向选择校验，不被任何模块 import；
替身实现放在 `tests/fakes.py`，测试输入构造器放在 `tests/factories.py`。

DB fixture 一律派生自唯一的 engine 构造点 `make_test_engine`：

- `session_factory` / `async_session` 方言感知，`DATABASE_URL` 指向 PostgreSQL 时走真实 PostgreSQL；
  `concurrent_session_factory` 同样方言感知，并为 SQLite 提供允许独立连接的 WAL 文件库；
  `file_session_factory` 恒为文件 SQLite，消费方是标了 `sqlite_only` 的边界用例。
  四者由 `pytest_collection_modifyitems` 注入 `uses_db`，构成需要数据库的选择集；
  PostgreSQL 兼容 job 取其中 `uses_db and not sqlite_only` 的部分。
- `db_engine` / `db_session` / `db_factory`（内存）与 `file_db_factory`（文件）固定走 SQLite、
  不带 `uses_db`，供不进该选择集的 models 与 repositories 单测使用。
- 唯一的例外是 `async_session` 的 PostgreSQL 分支：它绑定 CI job 已 `alembic upgrade head` 建好的
  public schema，隔离原语是外层事务 + SAVEPOINT，与 `make_test_engine` 的 per-test schema +
  `create_all` 不同，故自建 engine。
"""

from __future__ import annotations

import asyncio
import atexit
import functools
import ipaddress
import itertools
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import uuid as _uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from _pytest.main import resolve_collection_argument
from sqlalchemy import create_mock_engine, event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from tests.memory_db_guard import install_shared_connection_write_guard

# `lib.db.engine` 的模块级 engine 在 import 期就按 `DATABASE_URL` 绑定，进程内不再重建，
# 所以覆写必须发生在下方任何会传染到该模块的 import 之前。未显式指定时它落在仓库根的
# `projects/arcreel.db`：一份文件被 xdist 的多个 worker 共用，且 schema 只由某个先跑到
# 的用例顺带建出——用例间因此存在隐式顺序依赖。钉到本进程独占的临时库上，schema 由
# `shared_db_schema` 显式建立。DATABASE_URL 已由外部给定（postgres-compat job、
# 逐个用例 monkeypatch 的 alembic 用例）时不介入。
#
# xdist 的 worker 从 controller 继承 environ，会连这里写下的 URL 一起带过去；
# `_OWNED_DB_MARKER` 让 worker 认出「这是测试自己铸的、不是外部给的」，各自另铸一份，
# 从而每个进程都独占一个库。
_OWNED_DB_MARKER = "ARCREEL_TEST_OWNED_DB"
_OWNED_TEST_DB_DIR: str | None = None
_OWNED_TEST_DB_OWNER_PID = os.getpid()


def _remove_owned_test_db_dir() -> None:
    """fork 子进程继承 atexit 回调，只有创建者可回收临时库。"""
    if _OWNED_TEST_DB_DIR is None or os.getpid() != _OWNED_TEST_DB_OWNER_PID:
        return
    shutil.rmtree(_OWNED_TEST_DB_DIR, ignore_errors=True)


if not os.environ.get("DATABASE_URL", "").strip() or os.environ.get(_OWNED_DB_MARKER) == "1":
    _OWNED_TEST_DB_DIR = tempfile.mkdtemp(prefix="arcreel-test-db-")
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_OWNED_TEST_DB_DIR}/arcreel.db"
    os.environ[_OWNED_DB_MARKER] = "1"
    # 回收挂在 atexit 而非 fixture teardown 上：`--collect-only`（CI 的分类 marker 闸门）
    # 与收集期中断都只 import conftest、不跑 fixture。
    atexit.register(_remove_owned_test_db_dir)

# 数据根与 Claude SDK 配置目录同理：默认值是仓库根下的 `projects/` 与用户的 `~/.claude`，
# 布局迁移会在其上挪目录、改会话目录。收集期 import `server.app` 就会建出 Assistant 服务
# 单例并按当时的数据根固定下来，所以须在任何 import 之前钉到本进程独占的临时目录；
# 每个用例再由 `isolated_data_root` 换成各自的空数据根。
_OWNED_TEST_HOME_DIR = tempfile.mkdtemp(prefix="arcreel-test-home-")
os.environ["ARCREEL_DATA_DIR"] = str(Path(_OWNED_TEST_HOME_DIR) / "data")
os.environ["HYPOTHESIS_STORAGE_DIRECTORY"] = str(Path(_OWNED_TEST_HOME_DIR) / "hypothesis")
os.environ["CLAUDE_CONFIG_DIR"] = str(Path(_OWNED_TEST_HOME_DIR) / "claude-config")
os.environ.pop("AI_ANIME_PROJECTS", None)

# 未设置 AUTH_TOKEN_SECRET 时，签名密钥由 lifespan 在启动期从数据根读出或生成，之后缓存在进程内。
# 不经 lifespan 直接签发 token 的用例会在事件循环上首次读写密钥文件，缓存又跨用例共享，
# 哪条用例撞上首次读写取决于执行顺序。钉一个固定值；验证密钥持久化的用例自行 delenv。
if not os.environ.get("AUTH_TOKEN_SECRET"):
    os.environ["AUTH_TOKEN_SECRET"] = "arcreel-test-token-secret-0123456789abcdef"

# `import lib` 时 `lib.infra.env_init` 读取 .env：项目根没有 .env 就向上回溯，`.worktrees/` 下的
# worktree 会读到主检出的 .env，其中的 provider 密钥让走 lifespan 的用例被启动期密钥检查拦下。
# 测试结果不应依赖 checkout 里外的 .env，故整个测试进程（含其子进程）不读 .env；
# 验证读取规则的用例自行 delenv。
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

# lifespan 的 `ensure_auth_password` 在 AUTH_PASSWORD 未设置时生成口令并回写项目根的 .env。
# 钉一个固定值，未替换该步骤的 lifespan 用例不再改写仓库里的 .env；验证生成与回写的用例
# 自行清掉 AUTH_PASSWORD 并传入 tmp 下的 env_path。
if not os.environ.get("AUTH_PASSWORD"):
    os.environ["AUTH_PASSWORD"] = "arcreel-test-password"


def _remove_owned_test_home_dir() -> None:
    """只在创建临时目录的进程里回收（pid 守卫的理由同 ``_remove_owned_test_db_dir``）。"""
    if os.getpid() == _OWNED_TEST_DB_OWNER_PID:
        shutil.rmtree(_OWNED_TEST_HOME_DIR, ignore_errors=True)


atexit.register(_remove_owned_test_home_dir)

from lib.db.base import Base
from lib.db.engine import register_sqlite_functions

if TYPE_CHECKING:
    from lib.generation.video_request_facts import VideoRequestFacts, VideoRequestFactsFailure
    from server.agent_runtime.session_manager import SessionManager
    from server.agent_runtime.session_store import SessionMetaStore

pytest_plugins = ["tests.blocking_guard", "tests.hang_watchdog", "tests.invariant_profiles"]


@pytest.fixture
def set_admission_video_request_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[VideoRequestFacts | VideoRequestFactsFailure], None]:
    """让批量准入消费测试显式提供的视频请求事实。"""
    from server.services.admission import video_batch_admission

    def configure(facts: VideoRequestFacts | VideoRequestFactsFailure) -> None:
        monkeypatch.setattr(video_batch_admission, "read_video_request_facts", AsyncMock(return_value=facts))

        async def pair(_project, *, include_end_frame=False, **_kwargs):
            return facts, facts if include_end_frame else None

        monkeypatch.setattr(video_batch_admission, "read_video_facts_pair", AsyncMock(side_effect=pair))

    return configure


type VideoRequestFactsResult = VideoRequestFacts | VideoRequestFactsFailure


@pytest.fixture
def set_video_request_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[VideoRequestFactsResult | Mapping[str, VideoRequestFactsResult]], None]:
    """让视频能力消费方读取测试构造的事实结果，求值测试仍使用真实解析器。

    传单个结果时所有桶同一份；传按任务类型桶（``"i2v"`` / ``"r2v"``）索引的映射时按桶作答，
    供两桶配置不同的消费方用例。
    """
    from lib.generation import video_request_facts as facts_mod
    from lib.script import script_generator
    from lib.script.reference_video import request_projection
    from lib.video_runtime import resolution as video_resolution
    from server.services.admission import cost_estimation
    from server.services.tasks import video_caps

    def configure(facts: VideoRequestFactsResult | Mapping[str, VideoRequestFactsResult]) -> None:
        by_bucket = dict(facts) if isinstance(facts, Mapping) else None

        def _pick(generation_type: str) -> VideoRequestFactsResult:
            if by_bucket is not None:
                return by_bucket[generation_type]
            assert not isinstance(facts, Mapping)
            return facts

        async def evaluate(_project, *, generation_type="i2v", **_kwargs):
            return _pick(generation_type)

        async def evaluate_pair(_project, *, generation_type="i2v", include_end_frame=False, **_kwargs):
            result = _pick(generation_type)
            return result, result if include_end_frame else None

        def sync_evaluate(_snapshot, _project, *, generation_type="i2v", **_kwargs):
            return _pick(generation_type)

        fake = AsyncMock(side_effect=evaluate) if by_bucket is not None else AsyncMock(return_value=facts)
        fake_pair = AsyncMock(side_effect=evaluate_pair)
        for consumer in (video_resolution, script_generator, request_projection, video_caps):
            monkeypatch.setattr(consumer, "read_video_request_facts", fake)
        monkeypatch.setattr(cost_estimation, "read_video_facts_pair", fake_pair)
        monkeypatch.setattr(facts_mod, "snapshot_video_request_facts", sync_evaluate)

        orig_read_bucket = video_resolution.VideoRuntime.read_bucket

        async def _read_bucket(self, project, bucket, *, payload=None):
            if hasattr(self.resolver, "fake_video_read_snapshot"):
                return self.resolver.fake_video_read_snapshot(project, bucket)
            return await orig_read_bucket(self, project, bucket, payload=payload)

        from tests.fakes import use_video_read_bucket

        use_video_read_bucket(monkeypatch, _read_bucket)

    return configure


@pytest.fixture
def video_request_facts(set_video_request_facts) -> None:
    """为无关时长分支的消费方用例提供确定的 i2v 档位。"""
    from tests.factories import make_video_request_facts

    set_video_request_facts(make_video_request_facts(route="reference_video", generation_type="i2v"))


@pytest.fixture
def set_error_handler_sessions(monkeypatch: pytest.MonkeyPatch) -> Callable[[async_sessionmaker[AsyncSession]], None]:
    """让 app 级错误处理器加载显示名目录时用测试给定的会话工厂。

    错误处理器拿不到依赖注入，自开会话（见 ``server.i18n.request_display_names``），
    ``dependency_overrides[get_async_session]`` 管不到它；经运行期单点绑定接缝统一切换。
    """
    from tests.fakes import bind_session_factory

    def configure(sessions: async_sessionmaker[AsyncSession]) -> None:
        bind_session_factory(monkeypatch, sessions)

    return configure


def _discard_pooled_connections_in_forked_child() -> None:
    """fork 出的子进程丢弃已创建 engine 池里从父进程继承的连接。

    aiosqlite 每个连接由一条专属工作线程驱动，fork 只复制调用线程，子进程里池中
    连接的工作线程不存在，经它发出的任何查询都永远等不到结果。``close=False``
    只丢引用不关连接，父进程可继续使用原连接；未创建引擎时不做惰性初始化。
    """
    engine_module = sys.modules.get("lib.db.engine")
    if engine_module is None:
        return
    engine_module.dispose_pool(close=False)


_fork_hook_registered = False


@pytest.fixture(scope="session", autouse=True)
def discard_pooled_connections_after_fork() -> None:
    """fork 钩子不可注销，同一进程内的多个 pytest 会话共用一次注册。"""
    global _fork_hook_registered
    if _fork_hook_registered or not hasattr(os, "register_at_fork"):
        return
    os.register_at_fork(after_in_child=_discard_pooled_connections_in_forked_child)
    _fork_hook_registered = True


_TEST_FAILED_KEY = pytest.StashKey[bool]()
_DATA_ROOT_KEY = pytest.StashKey[Path]()
_DATA_ROOT_COUNTER = itertools.count()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[object]):
    report = yield
    if report.failed:
        item.stash[_TEST_FAILED_KEY] = True
    if report.when == "teardown":
        data_root = item.stash.get(_DATA_ROOT_KEY, None)
        if data_root is not None and not item.stash.get(_TEST_FAILED_KEY, False) and data_root.exists():
            shutil.rmtree(data_root, ignore_errors=True)
    return report


@pytest.fixture(autouse=True)
def isolated_data_root(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
):
    """每个用例默认使用一个逻辑独占的临时数据根，按需由生产代码创建并在通过时回收。

    ``app_data_dir()`` 与 ``get_project_manager()`` 在进程内缓存，用例前后都清掉，
    用例自己 setenv ``ARCREEL_DATA_DIR`` 后首次调用即按新值解析。会 import 应用模块的
    autouse fixture 须声明依赖本 fixture，其间触发的解析才落在临时根上。
    """
    from lib.infra.app_data_dir import reset_for_tests
    from lib.project.project_manager import reset_project_manager_for_tests

    data_root = tmp_path_factory.getbasetemp() / f"data-root-{next(_DATA_ROOT_COUNTER)}"
    request.node.stash[_DATA_ROOT_KEY] = data_root
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_root))
    reset_for_tests()
    reset_project_manager_for_tests()
    try:
        yield
    finally:
        reset_for_tests()
        reset_project_manager_for_tests()


_TEST_CATALOG_FILE = Path(__file__).parent / "fixtures" / "catalog.json"


@functools.cache
def _test_catalog_data():
    """测试目录数据：进程内只读一次，各用例共用同一个对象，目录查询的索引缓存因此跨用例有效。"""
    from arcreel_catalog_core import parse_catalog

    return parse_catalog(json.loads(_TEST_CATALOG_FILE.read_text(encoding="utf-8")))


@pytest.fixture(autouse=True)
def use_test_catalog_data(monkeypatch):
    """目录查询读测试目录数据 ``tests/fixtures/catalog.json``，不读出厂快照。

    出厂快照由发版 PR 刷新成目录数据仓库的最新数据，那边改数据时不跑本仓的测试；用例若读出厂快照，
    数据一变就在发版 PR 上失败。用例自己装入的目录数据（``install_catalog``）在本 fixture 之后生效。
    只有 ``tests/unit/lib/catalog/test_factory_snapshot.py`` 换回出厂快照，核对它本身的格式与可加载性。

    生命周期判定的「今天」同时固定为这份数据的数据集日期：数据冻结后，其中登记的关停日期不能随真实日期到来而让
    用例改判已下线。需要跨过关停日期的用例自己调用 ``set_catalog_today``。
    """
    from tests.catalog_support import install_catalog, set_catalog_today

    data = _test_catalog_data()
    install_catalog(monkeypatch, data)
    set_catalog_today(monkeypatch, datetime.fromisoformat(data.dataset_version).date())


@pytest.fixture(autouse=True)
def installed_bare_provider_models():
    """v19→v20 迁移的补全来源换成测试目录此刻的推荐（不查停用状态），用例结束后还原。

    生产环境由应用启动装入升级前的推荐（``lib.config.pre_upgrade_recommendations``）；只走迁移链、不起应用的用例
    没有这一步。要验证补全来源本身的用例自己装入（``install_bare_provider_models``）或传入。
    """
    from lib.catalog import query as catalog
    from lib.project.project_migrations import v19_to_v20_bare_provider_models as v19_to_v20

    previous = v19_to_v20.installed_bare_provider_models()
    v19_to_v20.install_bare_provider_models(catalog.default_model)
    yield
    v19_to_v20.install_bare_provider_models(previous)


@pytest.fixture
def app_lifespan_stubs(isolated_data_root, monkeypatch):
    """真实应用 lifespan 用例跳过宿主沙箱探测，用可取消的空循环替代后台轮询。"""
    import server.app as app_module
    from lib.asset_library import ingest
    from lib.material import maintenance

    def start_offline(*args, **kwargs) -> asyncio.Task[bool]:
        return asyncio.get_running_loop().create_task(asyncio.Event().wait(), name="catalog-official-sync-offline")

    class _IdleRunner(ingest.AssetIngestRunner):
        async def _loop(self) -> None:
            await asyncio.Event().wait()

    def start_idle(session_factory) -> ingest.AssetIngestRunner:
        runner = _IdleRunner(session_factory)
        runner.start()
        return runner

    class _IdleMaintenance(maintenance.MaterialMaintenance):
        async def _loop(self) -> None:
            await asyncio.Event().wait()

    def start_idle_maintenance(
        session_factory, projects_dir, deleted_projects_dir=None, data_root=None
    ) -> maintenance.MaterialMaintenance:
        runner = _IdleMaintenance(session_factory, projects_dir, deleted_projects_dir, data_root)
        runner.start()
        return runner

    monkeypatch.setattr(app_module, "check_sandbox_available", lambda: True)
    monkeypatch.setattr(app_module, "start_official_sync", start_offline)
    monkeypatch.setattr(app_module, "start_asset_ingest", start_idle)
    monkeypatch.setattr(app_module, "start_material_maintenance", start_idle_maintenance)


#: 测试内主机名统一解析到的地址（TEST-NET-3，公网段、不可路由）。
_OFFLINE_DNS_ADDRESS = "203.0.113.10"


def _is_localhost(host: str | bytes) -> bool:
    return host.lower() in ("localhost", b"localhost")


def _parse_ip(host: str | bytes) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.decode() if isinstance(host, bytes) else host)
    except ValueError:
        return None


def _is_loopback_host(host: object) -> bool:
    if not isinstance(host, (str, bytes)):
        return False
    if _is_localhost(host):
        return True
    ip = _parse_ip(host)
    return ip is not None and ip.is_loopback


def _block_outbound_network(address: object) -> None:
    raise AssertionError(
        f"Non-loopback network blocked for {address!r}. "
        "Use a network test double or a loopback server. Put live external requests in tests/e2e/."
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item):
    """Guard Python socket calls across the entire test, including fixture setup and teardown."""
    if item.get_closest_marker("e2e") is not None:
        return (yield)

    unix_socket_family = getattr(socket, "AF_UNIX", None)

    def check_destination(sock: socket.socket, address: object) -> None:
        if sock.family == unix_socket_family:
            return
        if isinstance(address, tuple) and address and _is_loopback_host(address[0]):
            return
        _block_outbound_network(address)

    def guard_connect(connect):
        def checked_connect(sock, address, /):
            check_destination(sock, address)
            return connect(sock, address)

        return checked_connect

    sendto = socket.socket.sendto
    getaddrinfo = socket.getaddrinfo
    gethostbyname = socket.gethostbyname
    getnameinfo = socket.getnameinfo

    def checked_sendto(sock, data, *args):
        if args:
            check_destination(sock, args[-1])
        return sendto(sock, data, *args)

    def checked_getaddrinfo(host, port, *args, **kwargs):
        if host is not None and not _is_localhost(host) and _parse_ip(host) is None:
            _block_outbound_network(host)
        return getaddrinfo(host, port, *args, **kwargs)

    def checked_gethostbyname(host, /):
        if not _is_localhost(host) and not isinstance(_parse_ip(host), ipaddress.IPv4Address):
            _block_outbound_network(host)
        return gethostbyname(host)

    def guard_host_lookup(lookup):
        def checked_lookup(host, /):
            if not _is_loopback_host(host):
                _block_outbound_network(host)
            return lookup(host)

        return checked_lookup

    def checked_getnameinfo(address, flags, /):
        numeric_flags = socket.NI_NUMERICHOST | socket.NI_NUMERICSERV
        if flags & numeric_flags != numeric_flags and not (
            isinstance(address, tuple) and address and _is_loopback_host(address[0])
        ):
            _block_outbound_network(address)
        return getnameinfo(address, flags)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", guard_connect(socket.socket.connect))
        patch.setattr(socket.socket, "connect_ex", guard_connect(socket.socket.connect_ex))
        patch.setattr(socket.socket, "sendto", checked_sendto)
        patch.setattr(socket, "getaddrinfo", checked_getaddrinfo)
        patch.setattr(socket, "gethostbyname", checked_gethostbyname)
        patch.setattr(socket, "gethostbyname_ex", guard_host_lookup(socket.gethostbyname_ex))
        patch.setattr(socket, "gethostbyaddr", guard_host_lookup(socket.gethostbyaddr))
        patch.setattr(socket, "getnameinfo", checked_getnameinfo)
        if hasattr(socket.socket, "sendmsg"):
            sendmsg = socket.socket.sendmsg

            def checked_sendmsg(sock, buffers, ancdata=(), flags=0, address=None, /):
                if address is not None:
                    check_destination(sock, address)
                return sendmsg(sock, buffers, ancdata, flags, address)

            patch.setattr(socket.socket, "sendmsg", checked_sendmsg)
        return (yield)


@pytest.fixture(autouse=True)
def offline_dns(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest):
    """事件循环的 ``getaddrinfo`` 对主机名一律回 ``_OFFLINE_DNS_ADDRESS``，不发真实 DNS 查询。

    产物下载入口在每次请求前解析目标主机；出站流量由 respx 在 transport 层拦截，解析这一步
    却会落到本机解析器上。IP 字面量与 ``localhost``（本地数据库、测试服务器）仍走真实解析。
    """
    if request.node.get_closest_marker("e2e") is not None:
        return

    real_getaddrinfo = asyncio.base_events.BaseEventLoop.getaddrinfo

    async def getaddrinfo(self, host, port, *args, **kwargs):
        if host is None or _is_localhost(host) or _parse_ip(host) is not None:
            return await real_getaddrinfo(self, host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (_OFFLINE_DNS_ADDRESS, port or 0))]

    monkeypatch.setattr(asyncio.base_events.BaseEventLoop, "getaddrinfo", getaddrinfo)


@pytest.fixture(scope="session", autouse=True)
def profile_env(tmp_path_factory):
    """Provide one minimal runtime profile per pytest worker.

    Tests exercising another profile location set ``ARCREEL_PROFILE_DIR`` explicitly.
    """
    profile_dir = tmp_path_factory.mktemp("agent-runtime-profile")
    (profile_dir / "CLAUDE.md").write_text("", encoding="utf-8")

    previous = os.environ.get("ARCREEL_PROFILE_DIR")
    os.environ["ARCREEL_PROFILE_DIR"] = str(profile_dir)
    yield
    if previous is None:
        os.environ.pop("ARCREEL_PROFILE_DIR", None)
    else:
        os.environ["ARCREEL_PROFILE_DIR"] = previous


@pytest.fixture
def fd_count():
    """Return a callable that reports the current process file-descriptor count.

    Returns -1 on platforms where /dev/fd and /proc/self/fd are unavailable.
    """

    def _count() -> int:
        for fd_dir in ("/dev/fd", "/proc/self/fd"):
            try:
                return len(os.listdir(fd_dir))
            except OSError:
                continue
        return -1

    return _count


@pytest.fixture(scope="session", autouse=True)
def shared_db_schema():
    """把模块级 engine 所指的库迁到 head，使任何用例都能直接用它。

    只对本 conftest 自建的临时库执行：外部给定 DATABASE_URL 时（postgres-compat job）
    schema 由该 job 的 alembic 步骤负责。走 alembic 而非 ``create_all``，因为
    ``lib.db.init_db()`` 对「有表无 alembic_version」的库会先 stamp base 再 upgrade，
    预置的 create_all schema 会让它重复建表。
    """
    if _OWNED_TEST_DB_DIR is None:
        return

    from alembic.config import Config

    from alembic import command

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent.parent / "alembic"))
    command.upgrade(cfg, "head")


def _pg_url_from_env() -> str | None:
    """Return DATABASE_URL iff it's a PostgreSQL+asyncpg URL, else None."""
    url = os.environ.get("DATABASE_URL")
    if url and url.startswith("postgresql+asyncpg://"):
        return url
    return None


# Test fixtures attribute writes to a small set of fixed user_ids; seed them
# on PG so FK constraints (which SQLite tests bypass via PRAGMA foreign_keys=OFF)
# don't reject inserts.
_PG_TEST_USER_IDS = ("default", "u1", "conformance", "e2e", "crash-recover", "long-turn")


async def _seed_pg_users(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        for uid in _PG_TEST_USER_IDS:
            await conn.execute(
                text(
                    "INSERT INTO users (id, username, role, is_active, created_at, updated_at) "
                    "VALUES (:id, :username, 'user', true, NOW(), NOW()) "
                    "ON CONFLICT (id) DO NOTHING"
                ),
                {"id": uid, "username": uid},
            )


def _register_models() -> None:
    """把全部 ORM 模型登记到 ``Base.metadata``。

    不这么做时建表范围取决于被测模块的 import 链，同一 fixture 在不同文件下建出的
    schema 不同。
    """
    from lib.agent.agent_session_store.models import register_models as register_agent_session_models
    from lib.db.models import register_models as register_db_models

    register_agent_session_models()
    register_db_models()


@functools.cache
def _sqlite_schema_ddl() -> str:
    """仅缓存 ORM 生成的 SQLite 建表语句，每例在自己的空库中执行。"""
    _register_models()
    statements: list[str] = []

    def collect(statement, _parameters):
        statements.append(str(statement.compile(dialect=compiler.dialect)))

    compiler = create_mock_engine("sqlite+aiosqlite://", collect)
    Base.metadata.create_all(compiler, checkfirst=False)
    return ";\n".join(statements) + ";"


_SQLITE_TEMPLATE_LOCK = threading.Lock()
_SQLITE_TEMPLATE_PATH: Path | None = None


def _worker_sqlite_template() -> Path:
    """为当前 pytest worker 预建一份空表结构 SQLite 模板库，关闭后仅作只读复制源。"""
    global _SQLITE_TEMPLATE_PATH
    with _SQLITE_TEMPLATE_LOCK:
        if _SQLITE_TEMPLATE_PATH is None:
            template_path = Path(_OWNED_TEST_HOME_DIR) / "sqlite-schema-template.sqlite3"
            conn = sqlite3.connect(template_path)
            try:
                conn.executescript("BEGIN;\n" + _sqlite_schema_ddl() + "\nCOMMIT;")
            finally:
                conn.close()
            _SQLITE_TEMPLATE_PATH = template_path
        return _SQLITE_TEMPLATE_PATH


@asynccontextmanager
async def make_test_engine(*, dialect_aware: bool = True, file_path: Path | None = None) -> AsyncGenerator[AsyncEngine]:
    """DB fixture 的 engine 构造点，唯一例外是 `async_session` 的 PostgreSQL 分支。

    那条分支绑定 CI job 已 `alembic upgrade head` 建好的 public schema，隔离原语是外层
    事务 + SAVEPOINT，与这里的 per-test schema + `create_all` 不同，故自建 engine。

    ``dialect_aware`` 且 ``DATABASE_URL`` 指向 PG 时先完成方言分流：建 per-test schema
    并按 search_path 建表、播种 FK 依赖的 user 行，退出时 ``DROP SCHEMA CASCADE``——
    方言相关代码路径（partial unique index + ON CONFLICT、SELECT ... FOR UPDATE）由此被真实覆盖。

    其余情况建 SQLite：``file_path`` 为 None 时用内存库并挂 ``tests.memory_db_guard``
    的并发写检查；给了路径则从 worker 级只读空库模板复制起步，使用对齐生产的标准异步队列连接池
    （用例结束统一 dispose）与 ``PRAGMA synchronous=OFF``，供必须绕开 StaticPool 串行化的并发用例。
    ``dialect_aware=False`` 固定走 SQLite，postgres-compat job 里也不改道——unit 档用例不该被拉去跑 PG。
    """
    pg_url = _pg_url_from_env() if dialect_aware else None
    if pg_url:
        schema = f"test_{_uuid.uuid4().hex[:12]}"
        engine = create_async_engine(pg_url, connect_args={"server_settings": {"search_path": schema}})
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
        async with engine.begin() as conn:
            _register_models()
            await conn.run_sync(Base.metadata.create_all)
        await _seed_pg_users(engine)
        try:
            yield engine
        finally:
            async with engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            await engine.dispose()
        return

    write_guard = None
    if file_path is None:
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        # 内存库所有 session 共用一个连接，多个任务并发写时直接失败并指向对应的文件库夹具。
        write_guard = install_shared_connection_write_guard(
            engine, file_fixture="concurrent_session_factory" if dialect_aware else "file_db_factory"
        )
    else:
        template = await asyncio.to_thread(_worker_sqlite_template)
        await asyncio.to_thread(shutil.copyfile, template, file_path)
        engine = create_async_engine(f"sqlite+aiosqlite:///{file_path}")

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_conn, _record):
        register_sqlite_functions(dbapi_conn)
        if file_path is None:
            return
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=OFF")
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.close()

    try:
        if file_path is None:
            async with engine.connect() as conn:
                raw = await conn.get_raw_connection()
                await raw.driver_connection.executescript("BEGIN;\n" + _sqlite_schema_ddl() + "\nCOMMIT;")
        yield engine
    finally:
        await engine.dispose()
    if write_guard is not None:
        write_guard.raise_if_violated()


@pytest.fixture(scope="module")
async def example_database():
    """每个生成样例从 worker 级空库模板复制起步，避免每次重新建表。"""

    @asynccontextmanager
    async def open_database(path: Path):
        async with make_test_engine(dialect_aware=False, file_path=path) as engine:
            yield async_sessionmaker(engine, expire_on_commit=False)

    return open_database


@pytest.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    """内存 SQLite engine —— models / repositories 单测的共享入口。"""
    async with make_test_engine(dialect_aware=False) as engine:
        yield engine


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """``db_engine`` 上的 AsyncSession。"""
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as session:
        yield session


@pytest.fixture
async def file_db_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """文件 SQLite（标准异步队列连接池）的 factory —— 需要独立连接的并发用例用它。

    与 ``file_session_factory`` 的差别只在不带 `uses_db`：unit 档的并发用例
    不该被拉进 postgres-compat 选集。
    """
    async with make_test_engine(dialect_aware=False, file_path=tmp_path / "concurrency.db") as engine:
        yield async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def db_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """``db_engine`` 上的 session factory。"""
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest.fixture
async def custom_providers_app_session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """``custom_providers_app`` 绑定的 session factory；用例也直接用它预置端点与模型行。"""
    return async_sessionmaker(db_engine, expire_on_commit=False)


@pytest.fixture
def custom_providers_app(custom_providers_app_session_factory):
    """只挂自定义供应商路由、绑内存库、以管理员身份免鉴权的 FastAPI 应用。

    三个测试文件（协议无关的 CRUD、能力覆盖、ComfyUI 协议）按行为域分文件，共用的是同一个
    被测应用。import 放在函数体内：根 conftest 由整个测试会话加载，不该为三个文件把 server
    包拉进每一次收集。
    """
    from fastapi import FastAPI

    from lib.db import get_async_session
    from server.auth import CurrentUserInfo, get_current_user
    from server.error_handlers import register_error_handlers
    from server.routers import custom_providers
    from tests.auth_deps import AUTH_DEPENDENCIES

    app = FastAPI()

    async def _override_session():
        async with custom_providers_app_session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_async_session] = _override_session
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="test", sub="test", role="admin")
    app.include_router(custom_providers.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    return app


@pytest.fixture
async def session_factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """方言敏感的 session factory：PG 下走 per-test schema，否则内存 SQLite。"""
    async with make_test_engine() as engine:
        yield async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def concurrent_session_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """方言敏感且允许独立连接：PG 走真实 schema，本地 SQLite 走 WAL 文件库。"""
    async with make_test_engine(file_path=tmp_path / "concurrency-aware.db") as engine:
        yield async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def file_session_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """File-backed SQLite with the standard async queue pool — each concurrent session gets an independent connection.

    Required for concurrency tests that must NOT serialize via StaticPool
    (which is the default for ``sqlite+aiosqlite:///:memory:``).

    Always SQLite regardless of ``DATABASE_URL`` — tests that depend on this
    fixture are SQLite-specific edge cases marked ``@pytest.mark.sqlite_only``.
    """
    async with make_test_engine(dialect_aware=False, file_path=tmp_path / "concurrency.db") as engine:
        yield async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def meta_store(db_factory: async_sessionmaker[AsyncSession]) -> SessionMetaStore:
    """Create an async SessionMetaStore backed by in-memory SQLite."""
    from server.agent_runtime.session_store import SessionMetaStore

    return SessionMetaStore(session_factory=db_factory)


@pytest.fixture
async def session_manager(tmp_path: Path, meta_store: SessionMetaStore) -> SessionManager:
    """Create a SessionManager wired to *tmp_path* and *meta_store*."""
    from server.agent_runtime.session_manager import SessionManager

    return SessionManager(
        project_root=tmp_path,
        meta_store=meta_store,
    )


TESTS_ROOT = Path(__file__).parent
CLASSIFICATION_MARKS = ("unit", "integration", "e2e")


@functools.cache
def _tier_from_path(path: Path) -> str | None:
    """用例所在的档位目录名（`tests/unit|integration|e2e/…` 的第一段）；子包测试归入 `unit`。"""
    if path.is_relative_to(TESTS_ROOT.parent / "packages/arcreel-catalog-core/tests"):
        return "unit"
    if path.is_relative_to(TESTS_ROOT):
        tier = path.relative_to(TESTS_ROOT).parts[0]
        return tier if tier in CLASSIFICATION_MARKS else None
    return None


def _validate_selection_args(config: pytest.Config) -> None:
    """把每个命令行位置参数交给 pytest 自身的解析器，缺失的路径或模块抛 UsageError。

    判据完全取自 ``resolve_collection_argument``：路径存在性、``--pyargs`` 的模块解析
    （含 namespace package 是否按 ``consider_namespace_packages`` 接受）、目录不得带
    ``::`` 选择段、``[]`` 参数化的位置，都与收集期一致。
    """
    invocation_path = config.invocation_params.dir
    as_pypath = bool(config.getoption("pyargs"))
    consider_namespace_packages = bool(config.getini("consider_namespace_packages"))
    for index, arg in enumerate(config.args):
        resolve_collection_argument(
            invocation_path,
            arg,
            index,
            as_pypath=as_pypath,
            consider_namespace_packages=consider_namespace_packages,
        )


def pytest_sessionstart(session: pytest.Session) -> None:
    """定向选择里有不存在的路径或模块时直接报用法错误。

    不带 -n 时 pytest 自己会在收集期报出同样的 UsageError 并以 4 退出；xdist 下
    controller 只从 worker 汇总结果，缺失选择连同同批的真实文件一起丢掉，只留下
    「no tests ran」与退出码 5，没有任何错误行。两种模式统一为收集前 fail loud。
    """
    _validate_selection_args(session.config)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """按目录注入分类 marker，再按 fixture 来源注入 `uses_db`，最后跑收集期校验。

    分类 marker 由用例所在的 `tests/unit|integration|e2e/` 段决定，不手写。
    `uses_db` 只在用例消费本 conftest 的方言敏感 fixture（`async_session` /
    `session_factory` / `concurrent_session_factory` / `file_session_factory`）时注入；用例在本地覆写同名 fixture
    为硬编码 SQLite engine 时不注入，使 postgres-compat job 只运行真正走方言敏感连接的用例。
    """
    for item in items:
        tier = _tier_from_path(item.path)
        if tier is not None:
            item.add_marker(getattr(pytest.mark, tier))

    target_fixtures = {"async_session", "session_factory", "concurrent_session_factory", "file_session_factory"}
    canonical_modules = {"tests.conftest"}
    uses_db = pytest.mark.uses_db
    for item in items:
        info = getattr(item, "_fixtureinfo", None)
        if info is None:
            continue
        fixturenames = set(getattr(item, "fixturenames", ()) or ())
        for fname in target_fixtures & fixturenames:
            # `name2fixturedefs[fname]` is pytest's fixture override chain
            # (general → specific). The last element is the definition that
            # actually wins for this test; only it determines whether the
            # test really hits a dialect-sensitive engine.
            defs = info.name2fixturedefs.get(fname) or ()
            if not defs:
                continue
            active = defs[-1]
            if getattr(active.func, "__module__", "") in canonical_modules:
                item.add_marker(uses_db)
                break

    _enforce_classification_markers(items)
    _skip_local_port_tests_without_bind_permission(items)


def _skip_local_port_tests_without_bind_permission(items: list[pytest.Item]) -> None:
    """环境禁止绑定 127.0.0.1 时，把 `local_port` 用例标成带原因的 skip。

    Agent 沙箱可能拒绝绑定本地端口；这类用例在那里只会以 `PermissionError` 失败，
    跳过并注明原因，提示到允许绑定端口的环境里再跑一次。
    """
    port_items = [item for item in items if item.get_closest_marker("local_port") is not None]
    if not port_items:
        return
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
    except PermissionError:
        skip = pytest.mark.skip(reason="当前环境禁止绑定 127.0.0.1 上的端口；在允许绑定本地端口的环境中运行此用例")
        for item in port_items:
            item.add_marker(skip)


def _enforce_classification_markers(items: list[pytest.Item]) -> None:
    """收集期强制：分类 marker 恰好一个且来自目录，`unit` 档不得触达真实数据库。

    分类 marker 由目录注入，所以「缺失」等价于用例不在三个档位目录之下，「多标」
    等价于文件里还留着与目录相冲突的手写 marker——两者都拦在收集期，不进 CI。
    `uses_db` ∧ `unit` 是档位边界本身：unit 档禁真实 DB，命中说明用例放错了目录。
    """
    missing = []
    conflicting = []
    db_in_unit = []
    for item in items:
        marks = {m.name for m in item.iter_markers()}
        classify = marks & set(CLASSIFICATION_MARKS)
        if not classify:
            missing.append(item.nodeid)
        elif len(classify) > 1:
            conflicting.append(f"{item.nodeid}（{'/'.join(sorted(classify))}）")
        if "uses_db" in marks and "unit" in classify:
            db_in_unit.append(item.nodeid)
    problems = []
    if missing:
        listing = "\n".join(f"  - {nodeid}" for nodeid in missing)
        problems.append(
            f"{len(missing)} 个测试用例不在档位目录下（分类 marker 由目录注入）：\n{listing}\n"
            "把文件移到 tests/unit|integration|e2e/<源码目录镜像>/ 下。"
        )
    if conflicting:
        listing = "\n".join(f"  - {entry}" for entry in conflicting)
        problems.append(
            f"{len(conflicting)} 个测试用例带多个分类 marker（三者互斥）：\n{listing}\n"
            "删掉用例/类/模块三层中手写的分类 marker，档位只由目录决定。"
        )
    if db_in_unit:
        listing = "\n".join(f"  - {nodeid}" for nodeid in db_in_unit)
        problems.append(
            f"{len(db_in_unit)} 个 unit 档用例触达真实数据库（`uses_db`）：\n{listing}\n"
            "unit 档禁真实 DB，把文件移到 tests/integration/ 下的镜像位置。"
        )
    if problems:
        raise pytest.UsageError("\n".join(problems))


@pytest.fixture
async def async_session():
    """Generic AsyncSession for repository tests.

    PG (DATABASE_URL=postgresql+...): trusts that ``alembic upgrade head`` has
    already created the schema (CI job does this before pytest). Each test
    opens a fresh NullPool engine, an outer transaction, and uses SAVEPOINT
    semantics so any `session.commit()` is contained — teardown ROLLBACKs the
    outer transaction, so data writes never persist.

    SQLite (default): each test gets a fresh in-memory engine + ORM
    ``create_all`` — engine is throwaway, no isolation primitive needed.
    """
    url = os.environ.get("DATABASE_URL", "")
    if url.startswith("postgresql"):
        # 唯一不走 `make_test_engine` 的分支：它绑定 CI job 已 alembic 建好的 public schema，
        # 而 `make_test_engine` 建 per-test schema 并 create_all，两者的隔离原语不同。
        # Per-test engine with NullPool: avoids cross-event-loop reuse of
        # asyncpg connections (each pytest-asyncio test runs on a fresh loop).
        from sqlalchemy.pool import NullPool

        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                outer = await conn.begin()
                try:
                    factory = async_sessionmaker(
                        bind=conn,
                        expire_on_commit=False,
                        join_transaction_mode="create_savepoint",
                    )
                    async with factory() as session:
                        yield session
                finally:
                    await outer.rollback()
        finally:
            await engine.dispose()
        return

    async with make_test_engine(dialect_aware=False) as engine:
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            yield session


@pytest.fixture
async def generation_queue(db_factory: async_sessionmaker[AsyncSession]):
    """Create an async GenerationQueue backed by in-memory SQLite.

    Automatically resets the module singleton on teardown.
    """
    import lib.generation.generation_queue as generation_queue_module

    queue = generation_queue_module.GenerationQueue(session_factory=db_factory)
    generation_queue_module._QUEUE_INSTANCE = queue
    yield queue
    generation_queue_module._QUEUE_INSTANCE = None


@pytest.fixture
def poll_clock():
    """``bounded_poll_clock`` 的 fixture 形态：整条用例的轮询与退避等待都走假表。

    压缩语义与超时兜底与上下文管理器形态完全一致，适用于整条用例都需要假表的场景。
    """
    from tests.fakes import bounded_poll_clock

    with bounded_poll_clock():
        yield


@pytest.fixture
def timeline_project(tmp_path: Path):
    """参考生视频模式的项目 ``demo``：第 1 集含 E1U1、E1U2 两个视频单元，尚无视频；返回其 ProjectManager。"""
    from lib.project.project_manager import ProjectManager

    manager = ProjectManager(tmp_path / "projects")
    manager.create_project("demo")
    manager.create_project_metadata("demo", "Demo", "Anime", "narration")
    manager.update_project("demo", lambda project: project.update({"generation_mode": "reference_video"}))
    manager.save_script(
        "demo",
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "summary": "摘要",
            "novel": {"title": "小说", "chapter": "第一章"},
            "video_units": [
                {"unit_id": unit_id, "text": f"镜头 {unit_id}", "duration_seconds": 4} for unit_id in ("E1U1", "E1U2")
            ],
        },
        "episode_1.json",
    )
    return manager
