"""让普通 pytest 和 xdist 在收集前一致拒绝无效选择。"""

import pytest
from _pytest.main import resolve_collection_argument


def pytest_sessionstart(session: pytest.Session) -> None:
    """在 xdist 启动 worker 前，用 pytest 自身的解析器检查路径、模块名和节点选择。"""
    config = session.config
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
