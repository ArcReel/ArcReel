"""定向测试选择含不存在的路径时，根 conftest 在收集前报用法错误。

不带 -n 时 pytest 自带「file or directory not found」；xdist 下 controller 只汇总 worker
结果，缺失路径与同批真实文件一起被丢，只剩「no tests ran」与退出码 5。两种模式都要
以退出码 4 与明确的错误行终止，真实文件也不得被静默跑过。``--pyargs`` 下位置参数按
模块名判定，存在的模块照常收集，缺失的模块、``consider_namespace_packages`` 关闭时的
namespace package，以及 ``::`` 之前为空的选择（如 ``::test_x``）同样在收集前报错。
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_EXISTING = "tests/integration/test_imports.py"
_MISSING = "tests/integration/does_not_exist_test.py"
_EXISTING_MODULE = "tests.integration.test_imports"
_MISSING_MODULE = "tests.integration.does_not_exist_test"
_NODE_ONLY = "::test_does_not_exist"
_NAMESPACE_PKG = "arcreel_guard_ns_pkg"
_USAGE_ERROR_EXIT = 4


def _run_pytest(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    # 子进程只加载根配置声明与普通、xdist 两种选择模式需要的插件。
    child_env = os.environ.copy()
    child_env.update(env or {})
    child_env.pop("PYTEST_ADDOPTS", None)
    child_env.pop("PYTEST_PLUGINS", None)
    # 保留根配置的收集正例和 xdist 缺失路径反例。其余选择只需真实解析器、xdist 和选择插件。
    plugins = (
        []
        if "--collect-only" in args or ("-n" in args and _MISSING in args)
        else ["--noconftest", "-p", "tests.pytest_selection"]
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--disable-plugin-autoload",
            "-p",
            "pytest_asyncio.plugin",
            "-p",
            "pytest_timeout",
            "-p",
            "xdist.plugin",
            "-p",
            "no:cacheprovider",
            *plugins,
            *args,
        ],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=child_env,
    )


def test_pyargs_existing_module_is_collected():
    completed = _run_pytest("--pyargs", _EXISTING_MODULE, "--collect-only")

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert f"{_EXISTING}::test_video_backend_contract_first_import_stays_light" in completed.stdout.splitlines()


def _assert_rejected(completed: subprocess.CompletedProcess[str], selector: str) -> None:
    assert completed.returncode == _USAGE_ERROR_EXIT, completed.stdout + completed.stderr
    assert selector in completed.stderr
    assert "passed" not in completed.stdout


@pytest.mark.parametrize("dist_args", [(), ("-n", "2", "--dist", "loadfile")], ids=["plain", "xdist"])
@pytest.mark.parametrize(
    ("args", "selector"),
    [
        ((_EXISTING,), _MISSING),
        ((_EXISTING,), _NODE_ONLY),
        (("--pyargs", _EXISTING_MODULE), _MISSING_MODULE),
    ],
)
def test_invalid_selection_fails_before_collection(dist_args: tuple[str, ...], args: tuple[str, ...], selector: str):
    _assert_rejected(_run_pytest(*dist_args, *args, selector), selector)


@pytest.mark.parametrize("dist_args", [(), ("-n", "2", "--dist", "loadfile")], ids=["plain", "xdist"])
def test_pyargs_unusable_namespace_package_fails_before_collection(dist_args: tuple[str, ...], tmp_path: Path):
    (tmp_path / _NAMESPACE_PKG).mkdir()
    (tmp_path / _NAMESPACE_PKG / "mod.py").write_text("", encoding="utf-8")

    completed = _run_pytest(
        *dist_args,
        "--pyargs",
        _EXISTING_MODULE,
        _NAMESPACE_PKG,
        env={"PYTHONPATH": str(tmp_path)},
    )

    _assert_rejected(completed, _NAMESPACE_PKG)
