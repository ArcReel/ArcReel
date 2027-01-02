"""完整、局部或显式要求检查的 pytest 会话按实际触发情况结算豁免。"""

from pathlib import Path

import pytest

from tests.blocking_guard_probe import EXEMPTIONS, run_probe, write_probe

_SAMPLES = """
async def exempted_read(path):
    return path.read_text()
"""

_PROBE = """
import asyncio

from blocking_samples import exempted_read


async def test_exempted_read(tmp_path):
    path = tmp_path / "input"
    path.write_text("ok")
    assert await exempted_read(path) == "ok"


async def test_offloaded_read(tmp_path):
    path = tmp_path / "input"
    path.write_text("ok")
    assert await asyncio.to_thread(path.read_text) == "ok"
"""


def _make_session_dir(root: Path, exemptions: dict[str, str]) -> Path:
    write_probe(root, samples=_SAMPLES, tests=_PROBE, exemptions=exemptions)
    # 这个临时项目只读写文本文件，无需为每个独立 pytest 会话加载产物清单和版本管理器。
    # 只替换子进程内的项目锁注册，真实文件拦截和豁免结算照常运行。锁规则由 test_blocking_guard 覆盖。
    (root / "conftest.py").write_text(
        "from tests import blocking_guard\nblocking_guard._lock_rules = lambda restore: []\n",
        encoding="utf-8",
    )
    return root


@pytest.mark.parametrize("selection", [("-k", "offloaded"), ("tests",)], ids=["keyword", "glob-subset"])
def test_full_run_fails_on_untriggered_exemptions_but_partial_run_does_not(tmp_path: Path, selection: tuple[str, ...]):
    stale = "lib/blocking_samples.py::never_called"
    root = _make_session_dir(
        tmp_path / "session",
        {stale: "样本：从未触发的豁免", "lib/blocking_samples.py::exempted_read": "样本：始终触发"},
    )
    if selection == ("tests",):
        with (root / "pyproject.toml").open("a", encoding="utf-8") as config:
            config.write('testpaths = ["tests", "extra/test_*_invariants.py"]\n')
        (root / "extra").mkdir()
        (root / "extra/test_entry_invariants.py").write_text("def test_extra(): pass\n", encoding="utf-8")

    full = run_probe(root)
    partial = run_probe(root, *selection)

    assert full.returncode == pytest.ExitCode.TESTS_FAILED, full.stdout
    assert f"永久豁免未触发，请从 {EXEMPTIONS} 删除：{stale}" in full.stdout
    assert partial.returncode == pytest.ExitCode.OK, partial.stdout
    assert stale not in partial.stdout


@pytest.mark.parametrize(
    "selection",
    [("tests/test_probe.py::test_offloaded_read",), ("-k", "offloaded"), ("tests",)],
)
def test_expect_all_exemptions_option_reports_untriggered_exemptions_on_selected_runs(
    tmp_path: Path, selection: tuple[str, ...]
):
    stale = "lib/blocking_samples.py::never_called"
    exemptions = {stale: "样本：从未触发的豁免"}
    if selection == ("tests",):
        exemptions["lib/blocking_samples.py::exempted_read"] = "目录选择也会运行真实的阻塞样本"
    root = _make_session_dir(tmp_path / "session", exemptions)

    run = run_probe(root, "--blocking-guard-expect-all-exemptions", *selection)

    assert "PASSED tests/test_probe.py::test_offloaded_read" in run.stdout, run.stdout
    if selection == ("tests",):
        assert "PASSED tests/test_probe.py::test_exempted_read" in run.stdout, run.stdout
    assert run.returncode == pytest.ExitCode.TESTS_FAILED, run.stdout
    assert f"永久豁免未触发，请从 {EXEMPTIONS} 删除：{stale}" in run.stdout


def test_expect_all_exemptions_option_passes_when_every_exemption_is_triggered(tmp_path: Path):
    root = _make_session_dir(
        tmp_path / "session",
        {"lib/blocking_samples.py::exempted_read": "样本：模拟启动路径上的一次性阻塞"},
    )

    run = run_probe(root, "--blocking-guard-expect-all-exemptions", "tests/test_probe.py::test_exempted_read")

    assert run.returncode == 0, run.stdout
    assert "永久豁免未触发" not in run.stdout


@pytest.mark.parametrize(
    "partial_args",
    [("--ignore=tests/test_probe.py",), ("--ignore-glob=*_probe.py",), ("--collect-only",), ("--setup-only",)],
)
def test_runs_that_skip_or_do_not_execute_tests_do_not_report_untriggered_exemptions(
    tmp_path: Path, partial_args: tuple[str, ...]
):
    stale = "lib/blocking_samples.py::never_called"
    root = _make_session_dir(tmp_path / "session", {stale: "样本：从未触发的豁免"})

    partial = run_probe(root, *partial_args)

    expected = pytest.ExitCode.NO_TESTS_COLLECTED if partial_args[0].startswith("--ignore") else pytest.ExitCode.OK
    assert partial.returncode == expected, partial.stdout + partial.stderr
    assert stale not in partial.stdout, partial.stdout
