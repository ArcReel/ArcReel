import os
import subprocess
import threading
from fnmatch import fnmatchcase
from pathlib import Path

import portalocker
import pytest
import yaml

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
    pyright = gate.BACKEND_TYPECHECK.argv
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
    assert set(commands[:4]) == {
        ("pnpm", "typecheck"),
        ("pnpm", "lint"),
        ("pnpm", "knip"),
        ("pnpm", "lint:deps"),
    }
    assert any(
        argv[:7] == ("pnpm", "exec", "vitest", "related", "--run", "--maxWorkers=3", "src/theme.ts")
        for argv in commands
    )
    assert any(argv[:6] == ("pnpm", "exec", "vitest", "run", "--maxWorkers=1", "src/api.test.ts") for argv in commands)


def test_cold_warm_and_deleted_python_source(tmp_path, commands):
    source = tmp_path / "server" / "ordinary.py"
    source.parent.mkdir()
    source.touch()
    paths = ["server/ordinary.py"]
    # 即使存在直接导入，缺索引时仍须完整采集，不能把猜测的子集记成通过。
    related = tmp_path / "tests/unit/test_import.py"
    related.parent.mkdir(parents=True)
    related.write_text("import server.ordinary\n", encoding="utf-8")
    assert gate.run_domains(["backend"], paths, set(), root=tmp_path, cache=False) == 0
    (cold,) = gate.select_tests("backend", paths, tmp_path)
    assert cold.argv in commands
    assert cold.heavy
    assert "--testmon-noselect" in cold.argv
    (tmp_path / ".testmondata").touch()
    warm, explicit = gate.select_tests("backend", [*paths, "tests/unit/test_import.py"], tmp_path)
    assert "tests/unit/test_import.py" in explicit.argv
    assert "--testmon" not in explicit.argv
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
    env_tag = gate._testmon_env_tag(tmp_path)
    # 较远的祖先故意更新时间更晚，选种子应按提交距离，不能按文件时间。
    for index, marker in enumerate(available):
        path = seeds / f"{marker * 40}-{env_tag}.testmondata"
        path.write_text(marker)
        stamp = 1_700_000_000 + index * 10
        os.utime(path, (stamp, stamp))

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


def test_restore_seed_ignores_seed_from_different_lockfile(tmp_path, monkeypatch):
    base = "a" * 40
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    (tmp_path / "uv.lock").write_text("lock-v1\n", encoding="utf-8")
    old_tag = gate._testmon_env_tag(tmp_path)
    (seeds / f"{base}-{old_tag}.testmondata").write_text("old")

    monkeypatch.setattr(gate, "_vcs", lambda *args: base)
    (tmp_path / "uv.lock").write_text("lock-v2\n", encoding="utf-8")
    assert not gate._restore_testmon_seed(tmp_path, base, seeds)
    assert not (tmp_path / ".testmondata").exists()


@pytest.mark.parametrize("error", [OSError(), subprocess.CalledProcessError(128, "git")])
def test_restore_seed_falls_back_to_cold_start_without_git(tmp_path, monkeypatch, error):
    def unavailable(*args):
        raise error

    monkeypatch.setattr(gate, "_vcs", unavailable)
    assert not gate._restore_testmon_seed(tmp_path, "a" * 40, tmp_path)
    assert not (tmp_path / ".testmondata").exists()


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
    last_check = ("pnpm", "lint")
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
    # 另一份门禁正在使用 dist 时，不能先改写它再等锁。
    with portalocker.Lock(gate.LOCK_PATH, mode="a", encoding="utf-8"):
        assert gate.main([*domains, "--no-wait"]) == 75
    assert ("pnpm", "exec", "vite", "build") not in commands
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
    assert set(commands[:4]) == {
        ("pnpm", "typecheck"),
        ("pnpm", "lint"),
        ("pnpm", "knip"),
        ("pnpm", "lint:deps"),
    }
    assert commands[4:] == [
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
    assert (*gate.BACKEND_TYPECHECK.argv, test) in commands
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
    assert "--testmon" in warm.argv
    assert "--testmon-noselect" not in warm.argv
    assert gate.select_tests("backend", [source, shared], tmp_path) == [gate.BACKEND_SUITE]


def test_quick_typecheck_covers_changed_sources_and_tests(commands):
    paths = ["lib/infra/content_digest.py", "tests/unit/scripts/test_gate.py"]
    assert gate.run_domains(["backend"], paths, set()) == 0
    assert (*gate.BACKEND_TYPECHECK.argv, *paths) in commands


@pytest.mark.parametrize("extra", ["server/app.py", "tests/unit/deleted/test_gone.py", "unknown/file"])
def test_backend_shared_or_deleted_files_keep_full_typecheck(extra, commands):
    assert gate.run_domains(["backend"], ["tests/unit/scripts/test_gate.py", extra], set()) == 0
    assert gate.BACKEND_TYPECHECK.argv in commands


@pytest.mark.parametrize(
    "extra", ["frontend/package.json", "frontend/src/main.tsx", "frontend/src/deleted.ts", "unknown/file"]
)
def test_frontend_config_or_deleted_files_keep_static_checks(extra, commands):
    assert gate.run_domains(["frontend"], ["frontend/src/theme.ts", extra], set()) == 0
    assert {("pnpm", "typecheck"), ("pnpm", "lint"), ("pnpm", "knip"), ("pnpm", "lint:deps")} <= set(commands)


def test_frontend_complete_keeps_static_checks(commands):
    assert gate.run_domains(["frontend"], ["frontend/src/theme.ts"], {"frontend"}) == 0
    assert set(commands[:4]) == {
        ("pnpm", "typecheck"),
        ("pnpm", "lint"),
        ("pnpm", "knip"),
        ("pnpm", "lint:deps"),
    }
    assert commands[4:] == [("pnpm", "test")]


def test_skills_markdown_disables_testmon_seed_publish(tmp_path: Path) -> None:
    for rel in ("server/ordinary.py", "skills/demo/SKILL.md"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (cold,) = gate.select_tests("backend", ["server/ordinary.py", "skills/demo/SKILL.md"], tmp_path)
    assert cold.publish_testmon_seed is False
