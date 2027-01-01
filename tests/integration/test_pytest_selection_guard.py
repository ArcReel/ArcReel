"""无效选择应在启动 worker 之前就返回退出码 4，并指出具体的错误选择器。

即使 xdist 能将 worker 的用法错误传回控制进程，等到启动后报错仍会重复加载整个项目。
用实际根配置验证入口和启动时机，其余组合单独加载选择插件验证 pytest 参数语义。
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


def _run_pytest(
    *args: str, env: dict[str, str] | None = None, root_config: bool = False
) -> subprocess.CompletedProcess[str]:
    # 子进程只加载根配置声明与普通、xdist 两种选择模式需要的插件。
    child_env = os.environ.copy()
    child_env.update(env or {})
    child_env.pop("PYTEST_ADDOPTS", None)
    child_env.pop("PYTEST_PLUGINS", None)
    plugins = [] if root_config else ["--noconftest", "-p", "tests.pytest_selection"]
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
    completed = _run_pytest("--pyargs", _EXISTING_MODULE, "--collect-only", root_config=True)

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
def test_invalid_selection_fails_before_collection(
    dist_args: tuple[str, ...], args: tuple[str, ...], selector: str, tmp_path
):
    if dist_args and selector == _MISSING:
        probe = tmp_path / "worker_probe.py"
        probe.write_text(
            "from pathlib import Path\n"
            "def pytest_xdist_setupnodes():\n"
            "    Path(__file__).with_suffix('.started').touch()\n",
            encoding="utf-8",
        )
        completed = _run_pytest(
            "-p", "worker_probe", *dist_args, *args, selector, env={"PYTHONPATH": str(tmp_path)}, root_config=True
        )
        _assert_rejected(completed, selector)
        assert not probe.with_suffix(".started").exists()
    else:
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
