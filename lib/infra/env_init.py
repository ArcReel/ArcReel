"""
环境初始化模块

加载 .env 文件。

provider 密钥的真相源是 DB。如果 .env 残留 provider key 写入 os.environ，
父进程派生的智能体或第三方 MCP 子进程可能会继承到，违反安全红线 — 由
`server.app.assert_no_provider_secrets_in_environ()` 在 lifespan 启动期 fail-fast。
"""

import contextlib
import logging
import os
import threading
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import find_dotenv
    from dotenv.main import DotEnv
except ImportError:  # pragma: no cover - python-dotenv 是运行依赖，缺失时不加载 .env
    DotEnv = None
    find_dotenv = None

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EnvFileLoad:
    """最近一次读取 .env 的结果，供启动后补记告警（读取发生在 import 期，日志尚未配置）。"""

    path: Path | None
    diverged_keys: tuple[str, ...]


class EnvFileState:
    """Owns the `.env` load outcome for one runtime lifecycle."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._last_load = EnvFileLoad(path=None, diverged_keys=())

    @property
    def last_load(self) -> EnvFileLoad:
        with self._lock:
            return self._last_load

    def load_env_file(self, env_path: Path) -> tuple[str, ...]:
        """把 ``env_path`` 中的变量载入进程环境，返回与进程环境取值不一致的键名。"""
        if DotEnv is None:
            return ()
        if os.environ.get("PYTHON_DOTENV_DISABLED", "").casefold() in {"1", "true", "t", "yes", "y"}:
            return ()
        try:
            file_values = DotEnv(env_path, encoding="utf-8", override=False).dict()
        except OSError:
            return ()
        diverged: list[str] = []
        for key, value in file_values.items():
            if value is None:
                continue
            current = os.environ.get(key)
            if current is None or (current == "" and value):
                os.environ[key] = value
            elif current and current != value:
                diverged.append(key)
        loaded = EnvFileLoad(path=Path(env_path), diverged_keys=tuple(diverged))
        with self._lock:
            self._last_load = loaded
        return loaded.diverged_keys

    def warn_if_diverges(self) -> None:
        """进程环境与 .env 取值不一致时记一条警告；只列键名，不输出取值。"""
        last = self.last_load
        if not last.diverged_keys:
            return
        logger.warning(
            "进程环境变量与 %s 中的取值不一致，按进程环境变量生效：%s。"
            "Docker 部署修改 .env 后需在 Compose 目录执行 docker compose up -d 重建容器，"
            "docker compose restart 不会重新载入 .env",
            last.path,
            ", ".join(last.diverged_keys),
        )


from lib.infra.runtime_context import bind_runtime_containers, get_runtime_container, set_runtime_container

_ENV_FILE_STATE_SLOT = "env_file_state"


def get_env_file_state() -> EnvFileState:
    """Return the active :class:`EnvFileState` container."""
    return get_runtime_container(_ENV_FILE_STATE_SLOT, EnvFileState)


def set_env_file_state(state: EnvFileState) -> EnvFileState:
    """Install *state* as the active `.env` state owner and return the previous one."""
    return set_runtime_container(_ENV_FILE_STATE_SLOT, state, EnvFileState)


@contextlib.contextmanager
def bind_env_file_state(state: EnvFileState | None = None) -> Generator[EnvFileState]:
    """Bind an isolated :class:`EnvFileState` for the duration of the block."""
    next_state = state if state is not None else EnvFileState()
    with bind_runtime_containers({_ENV_FILE_STATE_SLOT: next_state}):
        yield next_state


def load_env_file(env_path: Path) -> tuple[str, ...]:
    """把 ``env_path`` 中的变量载入进程环境，返回与进程环境取值不一致的键名。

    覆盖规则：
    - 进程环境里不存在的键，取 .env 中的值（含空值）；
    - 进程环境里为空串的键视为未设置，.env 中的非空值生效。Docker Compose 的 ``env_file``
      会把模板里的 ``AUTH_PASSWORD=`` 注入为空串，不这样处理时 .env 里后来写入的值永远进不来；
    - 进程环境里显式设置的非空值优先，不被 .env 覆盖。与文件值不同的键名记入返回值。

    文件读不了（权限受限或不存在）或 PYTHON_DOTENV_DISABLED 开启时，返回空元组。
    """
    return get_env_file_state().load_env_file(env_path)


def warn_if_env_diverges_from_file() -> None:
    """进程环境与 .env 取值不一致时记一条警告；只列键名，不输出取值。"""
    get_env_file_state().warn_if_diverges()


def init_environment():
    """初始化项目环境：定位项目根 + load .env。

    在受限权限或未挂载 ``.env`` 的子进程环境里，``env_path.exists()`` 或读取可能抛
    OSError。子进程不依赖 .env —— 智能体接入变量已由多引擎运行时按会话显式注入。
    这里吞掉 OSError，任何文件访问失败都视为 ``.env`` 不可用并继续 import。
    """
    lib_dir = Path(__file__).parent.parent
    project_root = lib_dir.parent

    if find_dotenv is None:
        return project_root

    env_path = project_root / ".env"
    try:
        if not env_path.exists():
            found = find_dotenv()
            env_path = Path(found) if found else None
        if env_path is not None:
            load_env_file(env_path)
    except OSError:
        pass

    return project_root


PROJECT_ROOT = init_environment()
