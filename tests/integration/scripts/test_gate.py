import contextlib
import sqlite3
import subprocess
from array import array
from pathlib import Path

import pytest
from testmon.db import DATA_VERSION, DEPS_ARRAY_TYPE, SCHEMA  # deptry: ignore[DEP004]

from scripts.gate import changed_paths, resolve_merge_base, run_domains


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


def _write_wal_testmondata(db_path: Path, marker: str, *, hold_open: bool = False) -> sqlite3.Connection | None:
    con = sqlite3.connect(db_path)
    try:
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
    except BaseException:
        con.close()
        raise
    if hold_open:
        return con
    con.close()
    return None


def _read_markers(db_path: Path) -> list[tuple[str, str]]:
    with contextlib.closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)) as con:
        assert con.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        return list(con.execute("SELECT path, fsha FROM file ORDER BY id").fetchall())


def test_new_worktree_inherits_exact_or_ancestor_seed_and_skips_cold_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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

    mb1 = resolve_merge_base("main", root=wt1)
    mb2 = resolve_merge_base("main", root=wt2)
    assert mb1 is not None
    assert mb1 == mb2
    paths1 = changed_paths("main", root=wt1)
    paths2 = changed_paths("main", root=wt2)

    (repo / "server" / "ordinary.py").write_text("VALUE = 99\n", encoding="utf-8")
    _vcs(repo, "commit", "-aqm", "advance main")
    wt3 = tmp_path / "wt3"
    _vcs(repo, "worktree", "add", "-q", "-b", "topic-3", str(wt3), "main")
    (wt3 / "server" / "ordinary.py").write_text("VALUE = 30\n", encoding="utf-8")
    mb3 = resolve_merge_base("main", root=wt3)
    assert mb3 is not None
    assert mb3 != mb1
    paths3 = changed_paths("main", root=wt3)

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
            _write_wal_testmondata(
                Path(env["TESTMON_DATAFILE"]), f"seed-from-{Path(env['TESTMON_DATAFILE']).parent.name}"
            )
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

    calls.clear()
    lock2 = tmp_path / "lock2"
    assert run_domains(["backend"], paths2, set(), root=wt2, merge_base=mb2, seed_dir=seed_dir, lock_path=lock2) == 0
    assert not any("--testmon-noselect" in argv for argv, _ in calls)
    assert any("--testmon" in argv for argv, _ in calls)
    assert all(cwd == wt2 for _, cwd in calls)
    assert not lock2.exists()
    assert _read_markers(wt2 / ".testmondata") == [
        ("server/ordinary.py", "seed-from-wt1"),
    ]

    calls.clear()
    lock3 = tmp_path / "lock3"
    assert run_domains(["backend"], paths3, set(), root=wt3, merge_base=mb3, seed_dir=seed_dir, lock_path=lock3) == 0
    assert not any("--testmon-noselect" in argv for argv, _ in calls)
    assert any("--testmon" in argv for argv, _ in calls)
    assert all(cwd == wt3 for _, cwd in calls)
    assert not lock3.exists()
    assert _read_markers(wt3 / ".testmondata") == [("server/ordinary.py", "seed-from-wt1")]
