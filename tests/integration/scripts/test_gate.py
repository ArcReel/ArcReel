from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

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
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS test_execution (id INTEGER PRIMARY KEY, failed INTEGER);
            CREATE TABLE IF NOT EXISTS file_fp (id INTEGER PRIMARY KEY, filename TEXT, fsha TEXT);
            CREATE TABLE IF NOT EXISTS test_execution_file_fp (test_execution_id INTEGER, fingerprint_id INTEGER);
            """
        )
        con.execute("INSERT OR REPLACE INTO test_execution VALUES (1, 0)")
        con.execute("INSERT OR REPLACE INTO file_fp VALUES (1, 'server/ordinary.py', 'base-checkpointed')")
        con.execute("INSERT OR REPLACE INTO test_execution_file_fp VALUES (1, 1)")
        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("INSERT OR REPLACE INTO file_fp VALUES (2, 'server/ordinary.py', ?)", (marker,))
        con.execute("INSERT OR REPLACE INTO test_execution_file_fp VALUES (1, 2)")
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
        return list(con.execute("SELECT filename, fsha FROM file_fp ORDER BY id").fetchall())


def test_changed_paths_lists_moves_untracked_files_and_non_ascii_names_verbatim(tmp_path: Path) -> None:
    _vcs(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "server").mkdir()
    (tmp_path / "server" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "frontend").mkdir()
    (tmp_path / "frontend" / "说明.md").write_text("旧\n", encoding="utf-8")
    _vcs(tmp_path, "add", "server/a.py", "frontend/说明.md")
    _vcs(tmp_path, "commit", "-q", "-m", "base")
    _vcs(tmp_path, "checkout", "-q", "-b", "topic")
    _vcs(tmp_path, "commit", "--allow-empty", "-qm", "topic commit")
    _vcs(tmp_path, "checkout", "-q", "main")
    (tmp_path / "base-only.txt").touch()
    _vcs(tmp_path, "add", "base-only.txt")
    _vcs(tmp_path, "commit", "-qm", "base advanced")
    _vcs(tmp_path, "checkout", "-q", "topic")
    (tmp_path / "docs").mkdir()
    _vcs(tmp_path, "mv", "server/a.py", "docs/a.py")
    (tmp_path / "frontend" / "说明.md").write_text("新\n", encoding="utf-8")
    (tmp_path / "lib").mkdir()
    _vcs(tmp_path, "commit", "-qm", "move across domains")
    (tmp_path / "lib" / "新建.py").write_text("y = 2\n", encoding="utf-8")

    assert changed_paths("main", root=tmp_path) == ["docs/a.py", "frontend/说明.md", "lib/新建.py", "server/a.py"]


def test_cold_start_collection_publishes_consistent_seed_only_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _vcs(repo, "checkout", "-q", "-b", "topic")
    (repo / "server" / "ordinary.py").write_text("VALUE = 2\n", encoding="utf-8")

    merge_base = resolve_merge_base("main", root=repo)
    assert merge_base is not None
    paths = changed_paths("main", root=repo)
    seed_dir = tmp_path / "seeds"
    lock_path = tmp_path / "gate.lock"

    exit_code = 1
    with contextlib.ExitStack() as stack:

        def fake_run(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
            if "--testmon-noselect" in argv:
                env = kwargs.get("env")
                assert isinstance(env, dict)
                db_path = Path(env["TESTMON_DATAFILE"])
                con = _write_wal_testmondata(db_path, "wal-only-marker", hold_open=True)
                assert con is not None
                stack.callback(con.close)
                return subprocess.CompletedProcess(argv, exit_code)
            return subprocess.CompletedProcess(argv, 0)

        monkeypatch.setattr(subprocess, "run", fake_run)

        assert (
            run_domains(
                ["backend"], paths, set(), root=repo, merge_base=merge_base, seed_dir=seed_dir, lock_path=lock_path
            )
            == 1
        )
        assert not seed_dir.exists() or list(seed_dir.glob("*.testmondata")) == []

    for suffix in ("", "-wal", "-shm"):
        Path(f"{repo / '.testmondata'}{suffix}").unlink(missing_ok=True)

    exit_code = 0
    with contextlib.ExitStack() as stack:

        def fake_run_success(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
            if "--testmon-noselect" in argv:
                env = kwargs.get("env")
                assert isinstance(env, dict)
                db_path = Path(env["TESTMON_DATAFILE"])
                con = _write_wal_testmondata(db_path, "wal-only-marker", hold_open=True)
                assert con is not None
                stack.callback(con.close)
                wal_path = Path(f"{db_path}-wal")
                assert wal_path.is_file()
                assert wal_path.stat().st_size > 0
                raw_copy = tmp_path / "raw-copy-without-wal.sqlite3"
                shutil.copyfile(db_path, raw_copy)
                assert ("server/ordinary.py", "wal-only-marker") not in _read_markers(raw_copy)
                return subprocess.CompletedProcess(argv, exit_code)
            return subprocess.CompletedProcess(argv, 0)

        monkeypatch.setattr(subprocess, "run", fake_run_success)

        assert (
            run_domains(
                ["backend"], paths, set(), root=repo, merge_base=merge_base, seed_dir=seed_dir, lock_path=lock_path
            )
            == 0
        )

    seed = seed_dir / f"{merge_base}.testmondata"
    assert seed.is_file()
    assert sorted(p.name for p in seed_dir.iterdir()) == [seed.name]
    assert _read_markers(seed) == [
        ("server/ordinary.py", "base-checkpointed"),
        ("server/ordinary.py", "wal-only-marker"),
    ]


@pytest.mark.parametrize(
    ("changed_files", "complete", "preseed_local"),
    [
        (("server/ordinary.py",), {"backend"}, True),
        (("lib/db/session.py",), set(), True),
        (("tests/fixtures/data.json",), set(), True),
        (("server/ordinary.py", "frontend/package.json"), set(), False),
    ],
)
def test_non_collection_shared_and_non_python_changes_do_not_publish_seed(
    changed_files: tuple[str, ...],
    complete: set[str],
    preseed_local: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _vcs(repo, "checkout", "-q", "-b", "topic")
    for changed_file in changed_files:
        (repo / changed_file).write_text("changed\n", encoding="utf-8")
    if preseed_local:
        _write_wal_testmondata(repo / ".testmondata", "pre-existing-stale")

    merge_base = resolve_merge_base("main", root=repo)
    assert merge_base is not None
    paths = changed_paths("main", root=repo)
    seed_dir = tmp_path / "seeds"
    lock_path = tmp_path / "gate.lock"

    def fake_run(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--testmon-noselect" in argv:
            env = kwargs.get("env")
            assert isinstance(env, dict)
            _write_wal_testmondata(Path(env["TESTMON_DATAFILE"]), "mixed-change-snapshot")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert (
        run_domains(
            ["backend"], paths, complete, root=repo, merge_base=merge_base, seed_dir=seed_dir, lock_path=lock_path
        )
        == 0
    )
    assert not seed_dir.exists() or list(seed_dir.glob("*.testmondata")) == []


def test_new_worktree_inherits_matching_merge_base_seed_and_skips_cold_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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

    def fake_run(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        cwd = kwargs.get("cwd")
        assert isinstance(cwd, Path)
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
        ("server/ordinary.py", "base-checkpointed"),
        ("server/ordinary.py", "seed-from-wt1"),
    ]

    calls.clear()
    lock3 = tmp_path / "lock3"
    assert run_domains(["backend"], paths3, set(), root=wt3, merge_base=mb3, seed_dir=seed_dir, lock_path=lock3) == 0
    assert any("--testmon-noselect" in argv for argv, _ in calls)
    assert all(cwd == wt3 for _, cwd in calls)
    assert lock3.exists()


def test_publishing_seed_prunes_expired_baselines_keeping_most_recent_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    _vcs(repo, "checkout", "-q", "-b", "topic")
    (repo / "server" / "ordinary.py").write_text("VALUE = 3\n", encoding="utf-8")

    merge_base = resolve_merge_base("main", root=repo)
    assert merge_base is not None
    paths = changed_paths("main", root=repo)

    seed_dir = tmp_path / "seeds"
    seed_dir.mkdir()
    oldest = seed_dir / f"{'a' * 40}.testmondata"
    recent = seed_dir / f"{'b' * 40}.testmondata"
    unrelated = seed_dir / "manual-backup.testmondata"
    oldest.write_bytes(b"old")
    recent.write_bytes(b"recent")
    unrelated.write_bytes(b"keep-me")
    os.utime(oldest, (1_000_000, 1_000_000))
    os.utime(recent, (2_000_000, 2_000_000))
    os.utime(unrelated, (500_000, 500_000))

    def fake_run(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if "--testmon-noselect" in argv:
            env = kwargs.get("env")
            assert isinstance(env, dict)
            _write_wal_testmondata(Path(env["TESTMON_DATAFILE"]), "newest-sha")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert (
        run_domains(
            ["backend"],
            paths,
            set(),
            root=repo,
            merge_base=merge_base,
            seed_dir=seed_dir,
            lock_path=tmp_path / "gate.lock",
        )
        == 0
    )
    remaining = {p.name for p in seed_dir.glob("*.testmondata")}
    assert remaining == {f"{merge_base}.testmondata", recent.name, unrelated.name}
    assert not oldest.exists()
