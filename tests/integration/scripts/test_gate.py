import contextlib
import shutil
import sqlite3
import subprocess
from array import array
from pathlib import Path

import pytest
from testmon.db import DATA_VERSION, DEPS_ARRAY_TYPE, SCHEMA  # deptry: ignore[DEP004]

from scripts.gate import changes, run_domains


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


@pytest.mark.parametrize(("changed", "exit_code"), [("python", 0), ("packages", 1)], ids=["python", "packages"])
def test_changed_testmon_environment_rebuilds_once_under_lock(tmp_path, monkeypatch, changed, exit_code):
    """过期索引即使已有可继承的种子，也不应退回串行全量或覆盖本地文件。"""
    import sys

    from testmon.common import drop_patch_version, get_system_packages  # deptry: ignore[DEP004]

    from scripts import gate

    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    source = tmp_path / "server/ordinary.py"
    source.parent.mkdir()
    source.touch()
    index = tmp_path / ".testmondata"
    packages = drop_patch_version(get_system_packages())
    version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    with contextlib.closing(sqlite3.connect(index)) as db:
        _write_wal_testmondata(db, "local")
        db.execute(
            "UPDATE environment SET environment_name = 'default', python_version = ?, system_packages = ?",
            (version, packages),
        )
        db.commit()
        paths = ["server/ordinary.py"]
        # testmon 的索引只记录三段数字，预发布后缀不能触发重建。
        with monkeypatch.context() as preview:
            preview.setattr(sys, "version", f"{version}rc1")
            (warm,) = gate.select_tests("backend", paths, tmp_path)
        assert warm.argv == (*gate.PYTEST, "--testmon")
        db.execute(
            "UPDATE environment SET python_version = ?, system_packages = ?",
            ("3.13.0" if changed == "python" else version, "old 1.0" if changed == "packages" else packages),
        )
        db.commit()

    base = "a" * 40
    seeds = tmp_path / "seeds"
    seeds.mkdir()
    seed = seeds / f"{base}.testmondata"
    seed.write_bytes(b"other")
    lock = tmp_path / "machine.lock"
    calls = []

    def run(step, root):
        calls.append(step.argv)
        return exit_code

    monkeypatch.setattr(gate, "_run", run)
    assert (
        gate._run_quick_tests("backend", paths, tmp_path, merge_base=base, seed_dir=seeds, lock_path=lock) == exit_code
    )
    assert lock.exists()
    (argv,) = calls
    assert "-n" in argv
    assert "--testmon" in argv
    assert "--testmon-noselect" in argv
    assert "--blocking-guard-expect-all-exemptions" in argv
    assert _read_markers(index) == [("server/ordinary.py", "local")]
    assert seed.read_bytes() == b"other"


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
