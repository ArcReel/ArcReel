import contextlib
import hashlib
import os
import sqlite3
import subprocess
import threading
from array import array
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path

import portalocker
import pytest
import yaml
from testmon.db import DATA_VERSION, DEPS_ARRAY_TYPE, SCHEMA  # deptry: ignore[DEP004]

from scripts import gate
from scripts.gate import DOMAINS, TRIGGERS, select_domains

_REPO = Path(__file__).resolve().parents[3]
_CI_FILTER = _REPO / ".github" / "actions" / "domain-filter" / "action.yml"
_CI_WORKFLOW = _REPO / ".github" / "workflows" / "test.yml"


def _ci_filters() -> dict[str, list[str]]:
    action = yaml.safe_load(_CI_FILTER.read_text(encoding="utf-8"))
    filter_step = next(step for step in action["runs"]["steps"] if "filters" in step.get("with", {}))
    return yaml.safe_load(filter_step["with"]["filters"])


def _sample_path(pattern: str) -> str:
    """把 dorny/paths-filter 的 glob 变成一条能命中它的具体路径。"""
    return pattern.replace("**", "sub/leaf.ext").replace("*", "x")


def test_triggers_only_name_known_domains() -> None:
    assert set(TRIGGERS) <= set(DOMAINS)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("desktop/src/main/index.ts", ["desktop"]),
        ("desktop/src/shared/desktop-bridge.ts", ["frontend", "desktop", "e2e-live"]),
        ("desktop/scripts/build.mjs", ["desktop"]),
        ("desktop/scripts/bundle_runtime.py", ["backend", "e2e-live"]),
        ("lib/foo.py", ["backend", "e2e-live"]),
        ("evals/agent_runtime_profile/evals/evals.json", ["backend", "e2e-live"]),
        ("docs/agents/testing.md", []),
        (
            "packages/arcreel-market-core/src/x.py",
            ["backend", "market-core", "e2e-live"],
        ),
        (
            "packages/arcreel-catalog-core/src/x.py",
            ["backend", "catalog-core", "e2e-live"],
        ),
        ("frontend/src/i18n/zh/dashboard.ts", ["frontend", "e2e-live"]),
        ("frontend/e2e/live/backend.py", ["frontend", "e2e-live"]),
        ("frontend/src/a.tsx", ["frontend", "e2e-live"]),
        (
            ".python-version",
            [
                "backend",
                "market-core",
                "catalog-core",
                "e2e-live",
            ],
        ),
        (
            ".github/workflows/test.yml",
            ["backend", "workflows", "frontend", "website", "e2e-live"],
        ),
        ("Dockerfile", []),
        ("CONTRIBUTING.md", ["website"]),
    ],
)
def test_select_domains_follows_domain_order(path: str, expected: list[str]) -> None:
    assert select_domains([path]) == expected


def test_select_domains_merges_paths() -> None:
    assert select_domains(["frontend/src/a.tsx", "alembic.ini"]) == [
        "backend",
        "frontend",
        "e2e-live",
    ]


def test_shared_request_contract_triggers_backend_in_ci_and_locally() -> None:
    patterns = _ci_filters()["backend"]
    for path, shared in [
        ("frontend/src/test/contracts/comfyui-artifact-suffixes.json", True),
        ("frontend/src/data/example-templates/example.json", True),
        ("frontend/src/i18n/en/dashboard.ts", False),
        ("frontend/src/types/workflow.ts", False),
    ]:
        assert ("backend" in select_domains([path])) == shared
        assert any(fnmatchcase(path, pattern) for pattern in patterns) == shared


@pytest.mark.parametrize(
    ("ci_domain", "gate_domain"),
    [("backend", "backend"), ("frontend", "frontend"), ("website", "website"), ("workflow", "workflows")],
)
def test_every_ci_trigger_path_selects_the_matching_gate_domain(ci_domain: str, gate_domain: str) -> None:
    skipped = {".gitignore"}
    for pattern in _ci_filters()[ci_domain]:
        if pattern in skipped:
            continue
        assert any(fnmatchcase(_sample_path(pattern), trigger) for trigger in TRIGGERS[gate_domain]), pattern


@pytest.fixture
def commands(tmp_path, monkeypatch):
    calls = []

    def run(step, root):
        calls.append(step.argv)
        for arg in step.argv:
            if arg.startswith(("--junitxml=", "--outputFile.junit=")):
                Path(arg.split("=", 1)[1]).write_text(
                    '<testsuite><testcase name="selected"/></testsuite>', encoding="utf-8"
                )
        return 0

    monkeypatch.setattr(gate, "_run", run)
    monkeypatch.setattr(gate, "_vcs", lambda *args: "")
    monkeypatch.setattr(gate, "LOCK_PATH", tmp_path / "machine.lock")
    return calls


@pytest.mark.parametrize("args", [["--changed", "HEAD~1"], ["--changed", "--base", "HEAD~1"], ["--base", "HEAD~1"]])
def test_cli_base_selects_changes(args, monkeypatch, commands):
    monkeypatch.setattr(
        gate, "changes", lambda base: ("a" * 40, ["website/docs/index.mdx"] if base == "HEAD~1" else [])
    )
    assert gate.main(args) == 0
    assert commands == [("pnpm", "check:docs")]


@pytest.mark.parametrize(
    "args", [["--changed", "--no-wait"], ["backend", "--lock-timeout", "0"], ["backend", "--lock-timeout", "0.01"]]
)
def test_cli_lock_timeout_reports_holder(args, commands, capsys, monkeypatch):
    monkeypatch.setattr(gate, "changes", lambda base: ("a" * 40, ["pyproject.toml"]))
    with portalocker.Lock(gate.LOCK_PATH, mode="a", encoding="utf-8") as holder:
        holder.write("other-worktree")
        holder.flush()
        assert gate.main(args) == 75
    error = capsys.readouterr().err
    assert "锁已被占用" in error
    assert "other-worktree" in error
    assert gate.BACKEND_SUITE.argv not in commands
    assert gate.main(args) == 0
    assert gate.BACKEND_SUITE.argv in commands


@pytest.mark.parametrize("domain", ["frontend", "desktop", "website"])
def test_missing_node_modules_reports_install_command(domain, tmp_path, capsys, monkeypatch):
    cwd = tmp_path / domain
    cwd.mkdir()
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    step = DOMAINS[domain][0]
    assert gate._run(step, tmp_path) == 1
    assert (
        f"缺少 {domain}/node_modules，请先运行：pnpm --dir {domain} install --frozen-lockfile"
        in capsys.readouterr().err
    )
    assert not calls
    (cwd / "node_modules").mkdir()
    assert gate._run(step, tmp_path) == 0
    assert calls == [step.argv]


@pytest.mark.parametrize(
    ("path", "domains"),
    [
        ("uv.lock", {"backend"}),
        ("pyproject.toml", {"backend"}),
        ("tests/conftest.py", {"backend"}),
        ("alembic/versions/migration.py", {"backend"}),
        ("lib/project/project_migrations/change.py", {"backend"}),
        ("lib/db/session.py", {"backend"}),
        ("server/app.py", {"backend"}),
        ("scripts/entry.py", {"backend"}),
        ("agent_runtime_profile/tools/entry.py", {"backend"}),
        ("lib/pkg/__init__.py", {"backend"}),
        ("frontend/src/types/workflow.ts", {"frontend"}),
        ("frontend/src/test/contracts/example.json", {"backend", "frontend"}),
        ("frontend/src/test/setup.ts", {"frontend"}),
        ("frontend/pnpm-lock.yaml", {"frontend"}),
        ("frontend/vitest.config.ts", {"frontend"}),
        ("frontend/src/branding.ts", {"frontend"}),
        ("frontend/src/new-format.xyz", {"frontend"}),
        ("unknown/entry.py", {"backend", "frontend"}),
    ],
)
def test_shared_and_unknown_inputs_run_complete_suites(path, domains, tmp_path):
    source = tmp_path / path
    source.parent.mkdir(parents=True, exist_ok=True)
    source.touch()
    selected = set(gate.select_domains([path])) & {"backend", "frontend"}
    assert selected == domains
    for name in selected:
        assert gate.select_tests(name, [path], tmp_path) == [gate.DOMAINS[name][-1]]


def test_ci_e2e_live_triggers_match_local_gate() -> None:
    workflow = yaml.safe_load(_CI_WORKFLOW.read_text(encoding="utf-8"))
    condition = workflow["jobs"]["e2e-live"]["if"]
    assert "needs.changes.outputs.backend == 'true'" in condition
    assert "needs.changes.outputs.frontend == 'true'" in condition
    filters = _ci_filters()
    for ci_domain in ("backend", "frontend", "workflow"):
        for pattern in filters[ci_domain]:
            sample = _sample_path(pattern)
            assert "e2e-live" in select_domains([sample]), f"{ci_domain}:{pattern}"


def test_ci_covers_lint_and_docker_inputs() -> None:
    filters = _ci_filters()
    assert any(fnmatchcase(".pre-commit-config.yaml", p) for p in filters["workflow"])
    edge = yaml.load((_CI_WORKFLOW.parent / "docker-edge.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    for path in (
        "Dockerfile",
        ".dockerignore",
        "public/logo.png",
        "LICENSE",
        "NOTICE",
        "LICENSES/GPL-3.0-or-later.txt",
    ):
        assert "e2e-live" not in select_domains([path]), path
        for patterns in (filters["docker"], edge["on"]["push"]["paths"]):
            assert any(fnmatchcase(path, pattern) for pattern in patterns), path


@pytest.mark.parametrize(
    ("args", "full"),
    [
        (["--changed"], False),
        (["--changed", "--full"], True),
        (["backend"], True),
        (["backend", "--changed"], True),
        ([], False),
        (["--full"], True),
    ],
)
def test_cli_depth_for_changed_test(args, full, monkeypatch, commands):
    path = "tests/unit/scripts/test_gate.py"
    monkeypatch.setattr(gate, "changes", lambda base: ("a" * 40, [path]))
    assert gate.main(args) == 0
    assert (gate.BACKEND_SUITE.argv in commands) == full
    assert any(path in argv and "pytest" in argv for argv in commands) != full
    pyright = (*gate.UV, "basedpyright", "--warnings")
    assert (pyright if full else (*pyright, path)) in commands
    assert gate.DOMAINS["backend"][0].argv in commands


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--changed"], "check:docs"),
        (["--changed", "--full"], "check"),
        (["website"], "check"),
        (["website", "--changed"], "check"),
    ],
)
def test_website_cli_depth_for_docs(args, expected, monkeypatch, commands):
    monkeypatch.setattr(gate, "changes", lambda base: ("a" * 40, ["website/docs/index.mdx"]))
    assert gate.main(args) == 0
    assert [argv for argv in commands if argv[0] == "pnpm"] == [("pnpm", expected)]


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ("lib/foo.py", "check:docs"),
        ("website/i18n/en/docusaurus-plugin-content-docs/current/guide/start.md", "check:docs"),
        ("website/i18n/fr/docusaurus-plugin-content-docs/current/index.mdx", "check:docs"),
        ("website/i18n/translation.lock.json", "check:docs"),
        ("website/docs/deleted.md", "check"),
        ("website/docs/guide/_category_.json", "check"),
        ("website/src/index.tsx", "check"),
        ("website/scripts/check-consistency.mjs", "check"),
        ("website/i18n/en/code.json", "check"),
        ("website/i18n/en/docusaurus-plugin-content-docs/current.json", "check"),
        ("website/docusaurus.config.ts", "check"),
        ("website/sidebars.ts", "check"),
        ("website/package.json", "check"),
        ("CONTRIBUTING.md", "check"),
        ("README.md", "check"),
        ("README.en.md", "check"),
        (".github/workflows/test.yml", "check"),
    ],
)
def test_quick_website_requires_only_existing_docs(extra, expected, tmp_path, commands):
    paths = ["website/docs/guide/start.md", extra]
    for path in paths:
        if path != "website/docs/deleted.md":
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).touch()
    assert gate.run_domains(["website"], paths, set(), root=tmp_path) == 0
    assert commands == [("pnpm", expected)]


def test_quick_website_falls_back_when_doc_adds_new_category_subdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, commands
) -> None:
    existing = "website/docs/guide/start.md"
    nested_new = "website/docs/new-cat/sub/page.md"
    for rel in (existing, nested_new):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    existing_dirs = {"website/docs/guide"}

    def fake_vcs(_root: Path, *args: str) -> str:
        assert args[:2] == ("cat-file", "-e")
        _, rel_dir = args[2].split(":", 1)
        if rel_dir in existing_dirs:
            return ""
        raise subprocess.CalledProcessError(1, ("git", *args))

    monkeypatch.setattr(gate, "_vcs", fake_vcs)
    assert gate.run_domains(["website"], [existing], set(), root=tmp_path, merge_base="a" * 40, cache=False) == 0
    assert commands == [("pnpm", "check:docs")]

    commands.clear()
    assert gate.run_domains(["website"], [nested_new], set(), root=tmp_path, merge_base="a" * 40, cache=False) == 0
    assert commands == [("pnpm", "check")]


@pytest.mark.parametrize(
    ("code", "expected", "full", "report"),
    [
        (0, 0, True, '<testsuite tests="0"/>'),
        (0, 0, True, "<testsuite><testcase><skipped/></testcase></testsuite>"),
        (5, 0, True, ""),
        (1, 1, False, ""),
    ],
)
def test_zero_hits_upgrade_and_assertion_failures_stop(code, expected, full, tmp_path, monkeypatch, report):
    commands = []

    def run(argv, **kwargs):
        commands.append(argv)
        for arg in argv:
            if arg.startswith("--junitxml="):
                Path(arg.split("=", 1)[1]).write_text(report, encoding="utf-8")
                return subprocess.CompletedProcess(argv, code)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(gate, "LOCK_PATH", tmp_path / "machine.lock")
    monkeypatch.setattr(subprocess, "run", run)
    assert gate.run_domains(["backend"], ["tests/unit/scripts/test_gate.py"], set()) == expected
    assert (gate.BACKEND_SUITE.argv in commands) == full


def test_frontend_source_and_changed_test_both_run_at_limited_concurrency(commands):
    paths = ["frontend/src/theme.ts", "frontend/src/api.test.ts"]
    assert gate.run_domains(["frontend"], paths, set()) == 0
    assert commands[:2] == [
        ("pnpm", "typecheck"),
        ("pnpm", "exec", "eslint", "src/theme.ts", "src/api.test.ts"),
    ]
    assert ("pnpm", "check:static") not in commands
    assert any(
        argv[:7] == ("pnpm", "exec", "vitest", "related", "--run", "--maxWorkers=3", "src/theme.ts")
        for argv in commands
    )
    assert any(argv[:6] == ("pnpm", "exec", "vitest", "run", "--maxWorkers=1", "src/api.test.ts") for argv in commands)


def test_cold_backend_needs_a_test_for_each_changed_module_or_its_caller(tmp_path, monkeypatch, commands):
    monkeypatch.delenv("CI", raising=False)
    sources = ["lib/episode/timing.py", "server/clock.py"]
    edited = "tests/unit/test_edited.py"
    consumers = {
        "tests/unit/test_time.py": "from lib.episode.timing import duration",
        "tests/integration/test_view.py": "from server import clock as c",
        "tests/integration/test_route.py": "def client():\n    from server import clock as router",
        "tests/unit/test_nested.py": "class TestTime:\n    async def test_clock(self):\n        import server.clock",
        "tests/integration/test_image.py": "def test_image():\n    with capture_http():\n        from server import clock",
        "tests/integration/test_other.py": "import server.clock as clock",
        "tests/unit/test_decoy.py": "if False:\n    import server.clock",
        edited: "pass",
    }
    for path in [*sources, *consumers]:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(consumers.get(path, "pass"))

    def run():
        commands.clear()
        assert gate.run_domains(["backend"], [*sources, edited], set(), tmp_path, cache=False) == 0
        return [cmd for cmd in commands if "pytest" in cmd]

    (direct,) = run()
    assert {arg for arg in direct if arg.endswith(".py")} == set(consumers) - {"tests/unit/test_decoy.py"}
    assert "--testmon" not in direct
    # 只要一项源码找不到测试，不能拿不相关的改动测试充当证据。
    sources.append("server/uncovered.py")
    (tmp_path / sources[-1]).touch()
    # 函数内导入只能补选。未调用的辅助函数不能让缺少测试的模块跳过全量采集。
    (tmp_path / "tests/unit/test_local.py").write_text("def helper():\n    import server.uncovered")
    (cold,) = run()
    assert "--testmon-noselect" in cold
    # 经应用入口才调用的逻辑也能找到对应的集成测试。没有入口测试时仍需要完整采集。
    (tmp_path / "server/api.py").write_text("from server import uncovered")
    assert "--testmon-noselect" in run()[0]
    (tmp_path / "tests/integration/test_api.py").write_text("from server.api import submit")
    (via_api,) = run()
    assert {arg for arg in via_api if arg.endswith(".py")} == (set(consumers) - {"tests/unit/test_decoy.py"}) | {
        "tests/integration/test_api.py",
        "tests/unit/test_local.py",
    }


def test_warm_backend_keeps_edited_files_separate_and_propagates_failure(tmp_path, monkeypatch, commands):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(os, "process_cpu_count", lambda: 8)
    (tmp_path / ".testmondata").touch()
    sources = ["server/clock.py"]
    edited = "tests/unit/test_clock.py"
    for path in [*sources, edited]:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).touch()

    def run():
        commands.clear()
        assert gate.run_domains(["backend"], [*sources, edited], set(), tmp_path, cache=False) == 0
        return [cmd for cmd in commands if "pytest" in cmd]

    # 只改源码时，仍需并行检查所有关联测试，不能排除未改动的测试文件。
    assert gate.run_domains(["backend"], sources, set(), tmp_path, cache=False) == 0
    (source_only,) = [cmd for cmd in commands if "pytest" in cmd]
    assert "--testmon" in source_only
    assert "--dist" in source_only
    assert not any(arg.startswith("--ignore=") for arg in source_only)

    warm, explicit = sorted(run(), key=lambda cmd: "--testmon" not in cmd)
    assert "--testmon" in warm
    assert f"--ignore={edited}" in warm
    assert edited in explicit

    def selected(step, root):
        return (0, f"--ignore={edited}" not in step.argv)

    # 只有改动文件能覆盖源码时，恢复完整索引选择后再判断是否需要整套回退。
    with monkeypatch.context() as patch:
        patch.setattr(gate, "_run_selected", selected)
        assert not run()

    # 索引没有命中时，不能让回退全量覆盖另一组的失败。
    monkeypatch.setattr(gate, "_run_selected", lambda step, root: (1, True) if edited in step.argv else (0, False))
    assert gate.run_domains(["backend"], [*sources, edited], set(), tmp_path, cache=False) == 1


def test_cold_warm_and_deleted_python_source(tmp_path):
    source = tmp_path / "server" / "ordinary.py"
    source.parent.mkdir()
    source.touch()
    paths = ["server/ordinary.py"]
    (cold,) = gate.select_tests("backend", paths, tmp_path)
    assert cold.heavy
    assert "--testmon-noselect" in cold.argv
    (tmp_path / ".testmondata").touch()
    (warm,) = gate.select_tests("backend", paths, tmp_path)
    assert not warm.heavy
    assert "--testmon" in warm.argv
    source.unlink()
    assert gate.select_tests("backend", paths, tmp_path) == [gate.BACKEND_SUITE]


@pytest.mark.parametrize(
    ("extra", "publish"),
    [
        ("docs/guide.md", True),
        ("frontend/src/App.tsx", True),
        ("frontend/package.json", False),
        ("frontend/src/i18n/zh/dashboard.ts", True),
        ("frontend/src/test/contracts/request.json", False),
        ("tests/fixtures/data.json", False),
        ("unknown/input", False),
    ],
)
def test_cold_collection_publishes_only_with_unrelated_docs_or_frontend_source(tmp_path, extra, publish):
    paths = ["server/ordinary.py", extra]
    for path in paths:
        (tmp_path / path).parent.mkdir(parents=True)
        (tmp_path / path).touch()
    (step,) = gate.select_tests("backend", paths, tmp_path)
    assert step.publish_testmon_seed is publish


@pytest.mark.parametrize(("available", "expected"), [("abcd", "a"), ("bcd", "b"), ("d", None)])
def test_restore_seed_prefers_exact_then_nearest_first_parent(tmp_path, monkeypatch, available, expected):
    base, parent, older = (c * 40 for c in "abc")
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    for marker in available:
        (seeds / f"{marker * 40}.testmondata").write_text(marker)

    def history(root, *args):
        assert expected != "a"
        if args == ("rev-list", "--first-parent", "-n", "64", base):
            return "\n".join((base, parent, older))
        assert args == ("diff", "--name-only", "--no-renames", "-z", parent, base)
        return ""

    monkeypatch.setattr(gate, "_vcs", history)
    target = tmp_path / ".testmondata"
    assert gate._restore_testmon_seed(tmp_path, base, seeds) == (expected is not None)
    if expected is None:
        assert not target.exists()
    else:
        assert target.read_text() == expected


@pytest.mark.parametrize("error", [OSError(), subprocess.CalledProcessError(128, "git")])
def test_restore_seed_falls_back_to_cold_start_without_git(tmp_path, monkeypatch, error):
    def unavailable(*args):
        raise error

    monkeypatch.setattr(gate, "_vcs", unavailable)
    assert not gate._restore_testmon_seed(tmp_path, "a" * 40, tmp_path)
    assert not (tmp_path / ".testmondata").exists()


def _write_testmondata(db_path: Path, fsha: str, mutation: str = "") -> None:
    with contextlib.closing(sqlite3.connect(db_path)) as con:
        con.executescript(SCHEMA)
        con.execute(f"PRAGMA user_version = {DATA_VERSION}")
        con.execute("INSERT INTO environment (id) VALUES (1)")
        con.execute("INSERT INTO file VALUES (1, 1, 'server/ordinary.py', ?)", (fsha,))
        con.execute("INSERT INTO fp VALUES (42, 1, X'', 0)")
        deps = array(DEPS_ARRAY_TYPE, [42]).tobytes()
        con.execute("INSERT INTO test VALUES (1, 1, '::test_ok', 0, 0, 0, ?)", (deps,))
        con.execute(mutation)
        con.commit()


@pytest.mark.parametrize(
    "mutation",
    [
        pytest.param("", id="verified"),
        "PRAGMA user_version = 16",
        "DELETE FROM test",
        "UPDATE file SET fsha = 'stale-sha'",
        "UPDATE fp SET stale = 1",
        "UPDATE test SET deps = X'01000000'",
        "UPDATE test SET deps = X'01'",
        "INSERT INTO test VALUES (1, 1, '::test_failed', 0, 1, 0, X'')",
        "INSERT INTO test VALUES (1, 1, '::test_unknown', 0, 0, 0, NULL)",
    ],
)
def test_testmon_zero_hits_upgrade_and_lock_only_for_unverified_source(tmp_path, monkeypatch, mutation):
    source = tmp_path / "server" / "ordinary.py"
    source.parent.mkdir()
    source.write_text('MSG = "中文状态"\n', encoding="utf-8")
    raw = source.read_bytes()
    git_blob = hashlib.sha1(b"blob %d\0" % len(raw) + raw, usedforsecurity=False).hexdigest()
    _write_testmondata(tmp_path / ".testmondata", git_blob, mutation)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        for arg in argv:
            if arg.startswith("--junitxml="):
                Path(arg.split("=", 1)[1]).write_text('<testsuite tests="0"/>', encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)

    lock_file = tmp_path / "machine.lock"
    monkeypatch.setattr(gate, "LOCK_PATH", lock_file)
    monkeypatch.setattr(subprocess, "run", run)

    assert gate.run_domains(["backend"], ["server/ordinary.py"], set(), root=tmp_path) == 0
    assert any("--testmon" in argv and any(arg.startswith("--junitxml=") for arg in argv) for argv in calls)
    assert (gate.BACKEND_SUITE.argv in calls) == bool(mutation)
    assert lock_file.exists() == bool(mutation)


def test_quick_checks_skip_machine_lock_while_full_suites_acquire_it(commands):
    lock_file = gate.LOCK_PATH
    assert gate.run_domains(["frontend"], ["frontend/src/theme.ts"], set()) == 0
    assert not lock_file.exists()
    assert gate.run_domains(["frontend"], ["frontend/src/theme.ts"], {"frontend"}) == 0
    assert lock_file.exists()


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("exit_code", [0, 2])
def test_frontend_static_checks_finish_before_backend_lock(tmp_path, monkeypatch, full, exit_code):
    lock = tmp_path / "machine.lock"
    domains = ["backend", "frontend", "e2e-live"]
    paths = ["server/app.py", "frontend/src/theme.ts"]
    last_check = ("pnpm", "check:static") if full else ("pnpm", "exec", "eslint", "src/theme.ts")
    calls = []
    scans = threading.Barrier(2, timeout=5)

    def run(step, root):
        if full and step.argv in {last_check, gate.BACKEND_TYPECHECK.argv}:
            scans.wait()
        if step.argv == last_check:
            assert not lock.exists()
        calls.append(step.argv)
        return exit_code if step.argv == last_check else 0

    monkeypatch.setattr(gate, "_run", run)
    assert gate.run_domains(domains, paths, set(domains) if full else set(), lock_path=lock, cache=False) == exit_code
    if exit_code:
        assert not lock.exists()
        assert gate.BACKEND_SUITE.argv not in calls
        assert gate.FRONTEND_SUITE.argv not in calls
    else:
        assert calls.index(last_check) < calls.index(gate.BACKEND_SUITE.argv)
        assert lock.exists()


@pytest.mark.parametrize("domains", [["e2e-live"], ["frontend", "e2e-live"]])
def test_live_gate_builds_once_then_uses_current_dist(domains, commands):
    assert gate.main(domains) == 0
    build = ("pnpm", "exec", "vite", "build")
    live = ("env", "E2E_PREBUILT=1", "pnpm", "e2e:live")
    assert commands.count(build) == commands.count(live) == 1
    assert commands.index(build) < commands.index(live)


@pytest.mark.parametrize(
    ("extra", "expected_specs"),
    [
        ("lib/foo.py", ["e2e/live/a.spec.ts", "e2e/live/b.spec.ts"]),
        ("frontend/e2e/live/backend.py", []),
        ("frontend/playwright.config.ts", []),
        ("frontend/e2e/live/deleted.spec.ts", []),
        ("unknown/input", []),
    ],
)
def test_quick_live_filters_only_existing_specs_and_locks(extra, expected_specs, tmp_path, commands):
    specs = ["frontend/e2e/live/a.spec.ts", "frontend/e2e/live/b.spec.ts"]
    (tmp_path / "frontend/e2e/live").mkdir(parents=True)
    for path in specs:
        (tmp_path / path).touch()

    assert gate.run_domains(["e2e-live"], [*specs, extra], set(), root=tmp_path) == 0
    assert commands == [
        ("pnpm", "exec", "vite", "build"),
        ("env", "E2E_PREBUILT=1", "pnpm", "e2e:live", *expected_specs),
    ]
    assert (tmp_path / "machine.lock").is_file()


def test_only_live_specs_keep_static_checks_and_targeted_playwright_without_vitest(tmp_path, commands):
    specs = ["e2e/live/a.spec.ts", "e2e/live/b.spec.ts"]
    (tmp_path / "frontend/e2e/live").mkdir(parents=True)
    for spec in specs:
        (tmp_path / "frontend" / spec).touch()
    paths = ["docs/guide.md", *(f"frontend/{spec}" for spec in specs)]
    assert gate.run_domains(select_domains(paths), paths, set(), root=tmp_path) == 0
    assert commands == [
        ("pnpm", "typecheck"),
        ("pnpm", "exec", "eslint", *specs),
        ("pnpm", "exec", "vite", "build"),
        ("env", "E2E_PREBUILT=1", "pnpm", "e2e:live", *specs),
    ]


@pytest.mark.parametrize(
    "extra",
    [
        "frontend/src/theme.ts",
        "frontend/e2e/live/backend.py",
        "frontend/playwright.config.ts",
        "frontend/e2e/live/deleted.spec.ts",
        "unknown/input",
        ".github/workflows/test.yml",
    ],
)
def test_mixed_or_deleted_live_specs_keep_full_vitest(extra):
    paths = ["frontend/e2e/live/auth.spec.ts", extra]
    assert gate.select_tests("frontend", paths) == [gate.FRONTEND_SUITE]


@pytest.mark.parametrize(
    ("args", "full"),
    [(["--changed"], False), (["--changed", "--full"], True), (["frontend"], True), (["frontend", "--changed"], True)],
)
def test_cli_vitest_depth_for_live_spec(args, full, monkeypatch, commands):
    monkeypatch.setattr(gate, "changes", lambda base: ("a" * 40, ["frontend/e2e/live/auth.spec.ts"]))
    assert gate.main(args) == 0
    assert (gate.FRONTEND_SUITE.argv in commands) == full


def test_quick_live_skips_ordinary_edits_but_full_runs_all(monkeypatch, commands):
    monkeypatch.setattr(
        gate, "changes", lambda base: ("a" * 40, ["tests/unit/scripts/test_gate.py", "frontend/src/theme.ts"])
    )
    assert gate.main(["--changed"]) == 0
    assert not any("vite" in argv or "e2e:live" in argv for argv in commands)
    assert gate.main(["--changed", "--full"]) == 0
    assert ("env", "E2E_PREBUILT=1", "pnpm", "e2e:live") in commands


@pytest.mark.parametrize(
    ("domain", "test"),
    [
        ("market-core", "packages/arcreel-market-core/tests/market/test_entry.py"),
        ("catalog-core", "packages/arcreel-catalog-core/tests/test_cli.py"),
    ],
)
def test_package_test_runs_in_its_own_suite_only_in_quick_mode(domain, test, tmp_path, commands):
    (tmp_path / test).parent.mkdir(parents=True)
    (tmp_path / test).touch()
    domains = gate.select_domains([test])
    assert gate.run_domains(domains, [test], set(), tmp_path) == 0
    assert domain in domains
    assert (*gate.UV, "basedpyright", "--warnings", test) in commands
    assert [argv for argv in commands if "pytest" in argv] == [gate.PYTEST]
    assert gate.run_domains(domains, [test], set(domains), tmp_path) == 0
    assert gate.BACKEND_SUITE.argv in commands


def test_package_source_uses_testmon_but_shared_files_run_full_suite(tmp_path):
    source = "packages/arcreel-market-core/src/arcreel_market_core/market/example.py"
    shared = "packages/arcreel-market-core/src/arcreel_market_core/__init__.py"
    for path in (source, shared):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).touch()
    (tmp_path / ".testmondata").touch()
    (warm,) = gate.select_tests("backend", [source], tmp_path)
    assert warm.argv == (*gate.PYTEST, "--testmon")
    assert warm.testmon_sources == (source,)
    assert gate.select_tests("backend", [source, shared], tmp_path) == [gate.BACKEND_SUITE]


def test_quick_typecheck_covers_changed_sources_and_tests(commands):
    paths = ["lib/infra/content_digest.py", "tests/unit/scripts/test_gate.py"]
    assert gate.run_domains(["backend"], paths, set()) == 0
    assert (*gate.BACKEND_TYPECHECK.argv, *paths) in commands


@pytest.mark.parametrize("extra", ["server/app.py", "tests/unit/deleted/test_gone.py", "unknown/file"])
def test_backend_shared_or_deleted_files_keep_full_typecheck(extra, commands):
    assert gate.run_domains(["backend"], ["tests/unit/scripts/test_gate.py", extra], set()) == 0
    assert (*gate.UV, "basedpyright", "--warnings") in commands


@pytest.mark.parametrize(
    "extra", ["frontend/package.json", "frontend/src/main.tsx", "frontend/src/deleted.ts", "unknown/file"]
)
def test_frontend_config_or_deleted_files_keep_static_checks(extra, commands):
    assert gate.run_domains(["frontend"], ["frontend/src/theme.ts", extra], set()) == 0
    assert ("pnpm", "check:static") in commands


def test_frontend_complete_keeps_static_checks(commands):
    assert gate.run_domains(["frontend"], ["frontend/src/theme.ts"], {"frontend"}) == 0
    assert commands == [("pnpm", "check:static"), ("pnpm", "test")]


def test_testmon_seed_cache_retains_eight_baselines_and_prunes_ninth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_dir = tmp_path / "seeds"
    source_rel = "server/ordinary.py"
    merge_bases = [f"{i:040x}" for i in range(1, 10)]

    def fake_run(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--testmon-noselect" in argv:
            env = kwargs.get("env")
            assert isinstance(env, dict)
            _write_testmondata(Path(env["TESTMON_DATAFILE"]), "sha")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    for index, merge_base in enumerate(merge_bases):
        wt = tmp_path / f"wt-{index}"
        (wt / "server").mkdir(parents=True)
        (wt / source_rel).write_text(f"VALUE = {index}\n", encoding="utf-8")
        assert (
            gate.run_domains(
                ["backend"],
                [source_rel],
                set(),
                root=wt,
                merge_base=merge_base,
                seed_dir=seed_dir,
                lock_path=tmp_path / "machine.lock",
            )
            == 0
        )
        seed_file = seed_dir / f"{merge_base}.testmondata"
        assert seed_file.is_file()
        ts = 1_700_000_000 + index * 10
        os.utime(seed_file, (ts, ts))
        remaining = sorted(p.name for p in seed_dir.glob("*.testmondata"))
        if index < 8:
            assert len(remaining) == index + 1
        else:
            assert len(remaining) == 8
            assert f"{merge_bases[0]}.testmondata" not in remaining
            assert f"{merge_bases[-1]}.testmondata" in remaining


def test_skills_markdown_disables_testmon_seed_publish(tmp_path: Path) -> None:
    for rel in ("server/ordinary.py", "skills/demo/SKILL.md"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (cold,) = gate.select_tests("backend", ["server/ordinary.py", "skills/demo/SKILL.md"], tmp_path)
    assert cold.publish_testmon_seed is False


def test_ancestor_testmon_seed_rejected_when_intermediate_commit_changes_backend_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_dir = tmp_path / "seeds"
    seed_dir.mkdir()
    ancestor = "a" * 40
    merge_base = "b" * 40
    _write_testmondata(seed_dir / f"{ancestor}.testmondata", "sha")

    source = tmp_path / "server" / "ordinary.py"
    source.parent.mkdir(parents=True)
    source.touch()
    contract = tmp_path / "frontend" / "src" / "test" / "contracts" / "sample.json"
    contract.parent.mkdir(parents=True)
    contract.touch()

    diff_paths = ["frontend/src/test/contracts/sample.json"]

    def fake_vcs(_root: Path, *args: str) -> str:
        if args[:1] == ("rev-list",):
            return f"{merge_base}\n{ancestor}\n"
        if args[:1] == ("diff",):
            return "\0".join(diff_paths)
        raise AssertionError(f"unexpected git args: {args}")

    monkeypatch.setattr(gate, "_vcs", fake_vcs)
    assert gate._restore_testmon_seed(tmp_path, merge_base, seed_dir) is False
    assert not (tmp_path / ".testmondata").exists()

    diff_paths[:] = ["server/ordinary.py", "docs/guide.md"]
    assert gate._restore_testmon_seed(tmp_path, merge_base, seed_dir) is True
    assert (tmp_path / ".testmondata").is_file()


@pytest.fixture
def gate_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("ARCREEL_GATE_CACHE_DIR", str(tmp_path / "passes"))
    monkeypatch.setattr(gate, "LOCK_PATH", tmp_path / "gate.lock")
    for path in (
        "server/app.py",
        "frontend/src/types/workflow.ts",
        "frontend/src/test/contracts/example.json",
        "frontend/src/theme.ts",
        "frontend/pnpm-lock.yaml",
        "scripts/gate.py",
        "pyproject.toml",
        "uv.lock",
    ):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_bytes(b"base")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-f", "."], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-qm", "base"],
        cwd=repo,
        check=True,
    )
    return repo


@pytest.fixture
def gate_steps(monkeypatch: pytest.MonkeyPatch) -> list[gate.Step]:
    steps: list[gate.Step] = []

    def run(step: gate.Step, root: Path) -> int:
        steps.append(step)
        return 0

    monkeypatch.setattr(gate, "_run", run)
    return steps


def test_repeat_pass_skips_static_tests_and_lock(gate_repo, gate_steps, capsys):
    assert gate.run_domains(["frontend"], [], {"frontend"}, gate_repo) == 0
    assert gate_steps == list(DOMAINS["frontend"])
    gate.LOCK_PATH.unlink()
    gate_steps.clear()
    assert gate.run_domains(["frontend"], [], {"frontend"}, gate_repo) == 0
    assert not gate_steps
    assert not gate.LOCK_PATH.exists()
    assert "[gate] frontend 输入未变，复用已通过结果" in capsys.readouterr().out


def test_default_quick_requires_full_proof_of_committed_inputs(gate_repo, gate_steps, monkeypatch):
    vcs = gate._vcs
    monkeypatch.setattr(gate, "_vcs", lambda root, *args: vcs(gate_repo, *args))
    monkeypatch.setattr(gate, "run_domains", partial(gate.run_domains, root=gate_repo))

    def selected(step, root):
        gate_steps.append(step)
        return 0, True

    monkeypatch.setattr(gate, "_run_selected", selected)

    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", *args], cwd=gate_repo, check=True
        )

    git("branch", "origin/main")
    lockfile = gate_repo / "frontend/pnpm-lock.yaml"
    lockfile.write_bytes(b"changed")
    git("commit", "-qam", "lockfile")
    # 只做快检不足以证明提交完整通过。
    assert gate.main([]) == 0
    test = gate_repo / "frontend/src/theme.test.ts"
    test.write_bytes(b"edit")
    gate_steps.clear()
    assert gate.main([]) == 0
    assert gate.FRONTEND_SUITE in gate_steps
    test.unlink()
    assert gate.main(["--changed", "--full"]) == 0
    test.write_bytes(b"another edit")
    gate_steps.clear()
    assert gate.main(["--changed"]) == 0
    assert any("src/theme.test.ts" in step.argv for step in gate_steps)
    assert gate.FRONTEND_SUITE not in gate_steps
    assert DOMAINS["e2e-live"][-1] not in gate_steps
    # 显式基线、禁用缓存、完整模式均不得被自动缩小。
    for args in (["--changed", "origin/main"], ["--base", "origin/main"], ["--no-cache"], ["--full"]):
        test.write_bytes(str(args).encode())
        gate_steps.clear()
        assert gate.main(args) == 0
        assert gate.FRONTEND_SUITE in gate_steps
    lockfile.write_bytes(b"unverified")
    git("commit", "-qam", "new dependency")
    gate_steps.clear()
    assert gate.main([]) == 0
    assert gate.FRONTEND_SUITE in gate_steps


def test_staging_the_same_worktree_does_not_repeat_the_full_gate(gate_repo, gate_steps):
    source = gate_repo / "frontend/src/theme.ts"
    source.write_bytes(b"changed")
    (gate_repo / "frontend/src/types/workflow.ts").unlink()
    (gate_repo / "frontend/src/新增 文件.ts").write_bytes(b"added")
    assert gate.run_domains(["frontend"], [], {"frontend"}, gate_repo) == 0
    assert gate_steps == list(DOMAINS["frontend"])

    subprocess.run(["git", "add", "-A", "frontend"], cwd=gate_repo, check=True)
    gate_steps.clear()
    assert gate.run_domains(["frontend"], [], {"frontend"}, gate_repo) == 0
    assert not gate_steps


def test_new_workflow_runs_again_once_pre_commit_can_see_it(gate_repo, gate_steps):
    workflow = gate_repo / ".github/workflows/check.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("name: check")
    assert gate.run_domains(["workflows"], [], {"workflows"}, gate_repo) == 0
    subprocess.run(["git", "add", str(workflow)], cwd=gate_repo, check=True)
    gate_steps.clear()
    assert gate.run_domains(["workflows"], [], {"workflows"}, gate_repo) == 0
    assert gate_steps == list(DOMAINS["workflows"])


def test_cache_tracks_staged_unstaged_deleted_and_untracked_bytes(gate_repo, gate_steps):
    def expect_miss():
        gate_steps.clear()
        assert gate.run_domains(["frontend"], [], {"frontend"}, gate_repo) == 0
        assert gate_steps == list(DOMAINS["frontend"])

    expect_miss()
    source = gate_repo / "frontend/src/theme.ts"
    source.write_bytes(b"staged")
    subprocess.run(["git", "add", str(source)], cwd=gate_repo, check=True)
    expect_miss()
    source.write_bytes(b"unstaged")
    expect_miss()
    source.write_bytes(b"changed again")
    expect_miss()
    source.unlink()
    expect_miss()
    added = gate_repo / "frontend/src/新增 文件.ts"
    added.write_bytes(b"first")
    expect_miss()
    added.write_bytes(b"second")
    expect_miss()


@pytest.mark.parametrize(
    ("domain", "path"),
    [
        ("frontend", "frontend/pnpm-lock.yaml"),
        ("backend", "pyproject.toml"),
        ("backend", ".github/scripts/is-latest-stable.sh"),
        ("backend", ".release-please-config.json"),
        ("backend", "skills/demo/SKILL.md"),
        ("website", "scripts/gate.py"),
        ("market-core", "uv.lock"),
        ("catalog-core", "pyproject.toml"),
        ("workflows", ".github/hooks/uv.lock"),
        ("desktop", "desktop/pnpm-lock.yaml"),
        ("e2e-live", "frontend/src/theme.ts"),
        ("e2e-live", "server/app.py"),
    ],
)
def test_cache_includes_domain_inputs(domain, path, gate_repo, gate_steps):
    assert gate.run_domains([domain], [], {domain}, gate_repo) == 0
    gate_steps.clear()
    assert gate.run_domains([domain], [], {domain}, gate_repo) == 0
    assert not gate_steps
    source = gate_repo / path
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"changed")
    assert gate.run_domains([domain], [], {domain}, gate_repo) == 0
    assert gate_steps == list(DOMAINS[domain])


def test_only_pytest_reruns_when_a_backend_test_changes(gate_repo, gate_steps):
    test_file = "tests/unit/lib/test_cost.py"
    (gate_repo / test_file).parent.mkdir(parents=True)
    domains = gate.select_domains([test_file])
    assert domains == ["backend", "e2e-live"]
    assert gate.run_domains(domains, [test_file], set(domains), gate_repo) == 0
    assert DOMAINS["e2e-live"][-1] in gate_steps

    for path, expected in [
        (test_file, ["backend"]),
        ("tests/unit/lib/support.py", domains),
        ("frontend/e2e/live/backend.py", ["e2e-live"]),
    ]:
        source = gate_repo / path
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b"changed")
        gate_steps.clear()
        assert gate.run_domains(domains, [path], set(domains), gate_repo) == 0
        assert [step for step in gate_steps if step.heavy] == [DOMAINS[name][-1] for name in expected]


def test_cache_isolates_domains_except_shared_contract(gate_repo, gate_steps):
    domains = ["backend", "frontend"]
    assert gate.run_domains(domains, [], set(domains), gate_repo) == 0
    for path, expected in [
        ("server/app.py", ["backend"]),
        ("frontend/src/theme.ts", ["frontend"]),
        ("frontend/src/types/workflow.ts", ["frontend"]),
        ("frontend/src/test/contracts/example.json", domains),
    ]:
        (gate_repo / path).write_bytes(b"changed")
        gate_steps.clear()
        assert gate.run_domains(domains, [path], set(domains), gate_repo) == 0
        assert {step for step in gate_steps if step.heavy} == {gate.FULL_SUITES[name] for name in expected}


def test_quick_pass_depends_on_changed_paths_and_only_full_covers_both_modes(gate_repo, gate_steps, monkeypatch):
    def selected(step, root):
        gate_steps.append(step)
        return 0, True

    monkeypatch.setattr(gate, "_run_selected", selected)
    paths = ["frontend/src/theme.ts"]
    (gate_repo / "frontend/src/theme.test.ts").write_bytes(b"test")
    assert gate.run_domains(["frontend"], paths, set(), gate_repo) == 0
    gate_steps.clear()
    assert gate.run_domains(["frontend"], [*paths, "server/app.py"], set(), gate_repo) == 0
    assert not gate_steps
    assert gate.run_domains(["frontend"], ["frontend/src/theme.test.ts"], set(), gate_repo) == 0
    assert any("src/theme.test.ts" in step.argv and "vitest" in step.argv for step in gate_steps)
    gate_steps.clear()
    assert gate.run_domains(["frontend"], paths, {"frontend"}, gate_repo) == 0
    assert gate_steps == list(DOMAINS["frontend"])
    gate_steps.clear()
    assert gate.run_domains(["frontend"], ["frontend/src/types/workflow.ts"], set(), gate_repo) == 0
    assert not gate_steps


def test_shared_edit_reuses_full_checks_but_still_runs_live_before_push(gate_repo, gate_steps):
    paths = ["server/app.py", "frontend/pnpm-lock.yaml", "desktop/package.json"]
    (gate_repo / "desktop").mkdir()
    (gate_repo / "desktop/package.json").write_text("{}")
    domains = gate.select_domains(paths)
    assert gate.run_domains(domains, paths, set(), gate_repo) == 0
    assert [step for step in gate_steps if step.heavy] == [gate.BACKEND_SUITE, gate.FRONTEND_SUITE]
    assert DOMAINS["desktop"][-1] in gate_steps
    gate_steps.clear()
    assert gate.run_domains(domains, paths, set(domains), gate_repo) == 0
    assert gate_steps == list(DOMAINS["e2e-live"])


@pytest.mark.parametrize("bypass", ["--no-cache", "CI"])
def test_cache_bypass_skips_reads_and_writes(bypass, gate_repo, gate_steps, monkeypatch):
    monkeypatch.setattr(gate, "run_domains", partial(gate.run_domains, root=gate_repo))
    assert gate.main(["frontend"]) == 0
    gate_steps.clear()
    with monkeypatch.context() as patch:
        args = ["frontend"]
        if bypass == "CI":
            patch.setenv("CI", "1")
        else:
            args.append("--no-cache")
        assert gate.main(args) == 0
        assert gate_steps == list(DOMAINS["frontend"])
        (gate_repo / "frontend/src/theme.ts").write_bytes(b"not cached")
        assert gate.main(args) == 0
    gate_steps.clear()
    assert gate.main(["frontend"]) == 0
    assert gate_steps == list(DOMAINS["frontend"])


@pytest.mark.parametrize("domain", ["frontend", "e2e-live"])
def test_failed_test_after_static_pass_does_not_cache_domain(domain, gate_repo, gate_steps, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(gate, "_run", lambda step, root: 2 if step.heavy else 0)
        assert gate.run_domains([domain], [], {domain}, gate_repo) == 2
    assert gate.run_domains([domain], [], {domain}, gate_repo) == 0
    assert gate_steps == list(DOMAINS[domain])


def test_unknown_paths_and_environment_invalidate_pass(gate_repo, gate_steps, monkeypatch):
    assert gate.run_domains(["backend"], [], {"backend"}, gate_repo) == 0
    gate_steps.clear()
    monkeypatch.setenv("ARCREEL_GATE_LOCK", "elsewhere")
    assert gate.run_domains(["backend"], [], {"backend"}, gate_repo) == 0
    assert not gate_steps
    assert gate.run_domains(["backend"], ["new.config"], {"backend"}, gate_repo) == 0
    assert gate_steps
    for name in ("AUTH_ENABLED", "PYTEST_ADDOPTS", "DATABASE_URL", "FC_PROFILE", "E2E_PORT", "ARCREEL_DATA_DIR"):
        gate_steps.clear()
        monkeypatch.setenv(name, "changed")
        assert gate.run_domains(["backend"], [], {"backend"}, gate_repo) == 0
        assert gate_steps == list(DOMAINS["backend"])


def test_quick_failure_keeps_only_completed_domain(gate_repo, gate_steps, monkeypatch):
    paths = ["server/app.py", "frontend/src/theme.ts"]
    domains = ["backend", "frontend"]
    with monkeypatch.context() as patch:
        patch.setattr(gate, "_run", lambda step, root: 1 if step.junit_runner == "vitest" else 0)
        assert gate.run_domains(domains, paths, set(), gate_repo) == 1
    assert gate.run_domains(domains, paths, set(), gate_repo) == 0
    assert gate_steps
    assert all(step.cwd == gate.FRONT for step in gate_steps)


def test_inputs_changed_during_run_are_not_cached(gate_repo, gate_steps, monkeypatch):
    source = gate_repo / "frontend/src/theme.ts"

    def edit_during_tests(step, root):
        if step.heavy:
            source.write_bytes(b"changed while testing")
        return 0

    with monkeypatch.context() as patch:
        patch.setattr(gate, "_run", edit_during_tests)
        assert gate.run_domains(["frontend"], [], {"frontend"}, gate_repo) == 0
    for content in (b"changed while testing", b"base"):
        source.write_bytes(content)
        gate_steps.clear()
        assert gate.run_domains(["frontend"], [], {"frontend"}, gate_repo) == 0
        assert gate_steps == list(DOMAINS["frontend"])


def test_unreliable_index_and_missing_git_always_run(gate_repo, gate_steps):
    subprocess.run(["git", "update-index", "--assume-unchanged", "server/app.py"], cwd=gate_repo, check=True)
    for root in (gate_repo, gate_repo.parent):
        for _ in range(2):
            gate_steps.clear()
            assert gate.run_domains(["backend"], [], {"backend"}, root) == 0
            assert gate_steps == list(DOMAINS["backend"])


def test_cache_prunes_oldest_verdict_only(gate_repo, gate_steps, tmp_path):
    directory = tmp_path / "passes"
    directory.mkdir()
    for i in range(128):
        verdict = directory / f"{i:064x}.pass"
        verdict.write_bytes(f"{i:064x}".encode())
        stamp = 1_700_000_000 + i
        os.utime(verdict, (stamp, stamp))
    unrelated = directory / "notes.txt"
    unrelated.touch()
    assert gate.run_domains(["website"], [], {"website"}, gate_repo) == 0
    assert gate_steps == list(DOMAINS["website"])
    assert len(list(directory.glob("*.pass"))) == 128
    assert not (directory / f"{0:064x}.pass").exists()
    assert unrelated.exists()
