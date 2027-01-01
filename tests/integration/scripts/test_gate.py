import contextlib
import hashlib
import os
import shutil
import sqlite3
import subprocess
from array import array
from functools import partial
from pathlib import Path

import pytest
from testmon.db import DATA_VERSION, DEPS_ARRAY_TYPE, SCHEMA  # deptry: ignore[DEP004]

from scripts import gate
from scripts.gate import DOMAINS, changes, run_domains


def _vcs(root: Path, *args: str) -> None:
    identity = ("-c", "user.name=test", "-c", "user.email=test@example.com")
    subprocess.run(("git", *identity, *args), cwd=root, check=True, capture_output=True)


def _init_repo(root: Path) -> None:
    _vcs(root, "init", "-q", "-b", "main")
    (root / "server").mkdir()
    (root / "server" / "ordinary.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "lib" / "db").mkdir(parents=True)
    (root / "lib" / "db" / "session.py").write_text("DB = 1\n", encoding="utf-8")
    (root / "tests" / "fixtures").mkdir(parents=True)
    (root / "tests" / "fixtures" / "data.json").write_text('{"v": 1}\n', encoding="utf-8")
    (root / "frontend").mkdir()
    (root / "frontend" / "package.json").write_text('{"name": "arcreel"}\n', encoding="utf-8")
    _vcs(root, "add", ".")
    _vcs(root, "commit", "-q", "-m", "base")


def _write_wal_testmondata(con: sqlite3.Connection, marker: str) -> None:
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.executescript(SCHEMA)
    con.execute(f"PRAGMA user_version = {DATA_VERSION}")
    con.execute("INSERT INTO environment (id) VALUES (1)")
    con.execute("INSERT INTO file VALUES (1, 1, 'server/ordinary.py', 'base-checkpointed')")
    con.execute("INSERT INTO fp VALUES (1, 1, X'', 0)")
    deps = array(DEPS_ARRAY_TYPE, [1]).tobytes()
    con.execute("INSERT INTO test VALUES (1, 1, '::test_ok', 0, 0, 0, ?)", (deps,))
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("UPDATE file SET fsha = ? WHERE id = 1", (marker,))
    con.commit()


def _read_markers(db_path: Path) -> list[tuple[str, str]]:
    with contextlib.closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as con:
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        return list(con.execute("SELECT path, fsha FROM file ORDER BY id").fetchall())


def test_new_worktree_inherits_exact_or_ancestor_seed_and_skips_cold_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    monkeypatch.setenv("ARCREEL_GATE_CACHE_DIR", str(tmp_path / "passes"))
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    wt1 = tmp_path / "wt1"
    wt2 = tmp_path / "wt2"
    _vcs(repo, "worktree", "add", "-q", "-b", "topic-1", str(wt1), "main")
    _vcs(repo, "worktree", "add", "-q", "-b", "topic-2", str(wt2), "main")

    (wt1 / "server" / "ordinary.py").write_text("VALUE = 10\n", encoding="utf-8")
    (wt2 / "server" / "ordinary.py").write_text("VALUE = 20\n", encoding="utf-8")

    mb1, paths1 = changes("main", root=wt1)
    mb2, paths2 = changes("main", root=wt2)
    assert mb1 == mb2

    (repo / "server" / "ordinary.py").write_text("VALUE = 99\n", encoding="utf-8")
    _vcs(repo, "commit", "-aqm", "advance main")
    wt3 = tmp_path / "wt3"
    _vcs(repo, "worktree", "add", "-q", "-b", "topic-3", str(wt3), "main")
    (wt3 / "server" / "ordinary.py").write_text("VALUE = 30\n", encoding="utf-8")
    mb3, paths3 = changes("main", root=wt3)
    assert mb3 != mb1

    seed_dir = tmp_path / "seeds"
    calls: list[tuple[tuple[str, ...], Path]] = []
    real_run = subprocess.run

    def fake_run(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        cwd = kwargs.get("cwd")
        assert isinstance(cwd, Path)
        if argv[0] == "git":
            return real_run(argv, cwd=cwd, capture_output=True, text=True, check=True)
        calls.append((argv, cwd))
        if "--testmon-noselect" in argv:
            env = kwargs.get("env")
            assert isinstance(env, dict)
            db_path = Path(env["TESTMON_DATAFILE"])
            con = sqlite3.connect(db_path)
            request.addfinalizer(con.close)
            _write_wal_testmondata(con, f"seed-from-{db_path.parent.name}")
            # 保持写连接存活到种子发布后，单独复制主文件应读不到 WAL 中的新记录。
            main_only = tmp_path / "main-only.db"
            shutil.copyfile(db_path, main_only)
            assert _read_markers(main_only) == [("server/ordinary.py", "base-checkpointed")]
        for arg in argv:
            if arg.startswith("--junitxml="):
                Path(arg.split("=", 1)[1]).write_text(
                    '<testsuite><testcase name="selected"/></testsuite>', encoding="utf-8"
                )
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert (
        run_domains(
            ["backend"], paths1, set(), root=wt1, merge_base=mb1, seed_dir=seed_dir, lock_path=tmp_path / "lock1"
        )
        == 0
    )
    assert any("--testmon-noselect" in argv for argv, _ in calls)
    assert all(cwd == wt1 for _, cwd in calls)

    for root, paths, merge_base, lock in (
        (wt2, paths2, mb2, tmp_path / "lock2"),
        (wt3, paths3, mb3, tmp_path / "lock3"),
    ):
        calls.clear()
        assert (
            run_domains(["backend"], paths, set(), root=root, merge_base=merge_base, seed_dir=seed_dir, lock_path=lock)
            == 0
        )
        assert not any("--testmon-noselect" in argv for argv, _ in calls)
        assert any("--testmon" in argv for argv, _ in calls)
        assert all(cwd == root for _, cwd in calls)
        assert not lock.exists()
        assert _read_markers(root / ".testmondata") == [("server/ordinary.py", "seed-from-wt1")]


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


@pytest.fixture(scope="module")
def gate_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    repo = tmp_path_factory.mktemp("gate-template")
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
    _vcs(repo, "init", "-q", "-b", "main")
    _vcs(repo, "add", "-f", ".")
    _vcs(repo, "commit", "-qm", "base")
    return repo


@pytest.fixture
def gate_repo(tmp_path: Path, gate_template: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """每例复制整个仓库，保留独立的索引、工作区和引用。"""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setenv("ARCREEL_GATE_CACHE_DIR", str(tmp_path / "passes"))
    monkeypatch.setattr(gate, "LOCK_PATH", tmp_path / "gate.lock")
    return shutil.copytree(gate_template, tmp_path / "repo")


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

    git = partial(_vcs, gate_repo)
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
