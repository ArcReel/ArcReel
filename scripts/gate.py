#!/usr/bin/env python3
"""按改动快检，或运行受影响域的完整闸门。

    uv run python scripts/gate.py --changed            # 开发快检
    uv run python scripts/gate.py --changed --full     # push 前完整闸门
    uv run python scripts/gate.py backend frontend     # 点名的域要求完整检查
    uv run python scripts/gate.py --list               # 触发路径与完整步骤

全量 pytest / Vitest 和 e2e-live 测试跨 worktree 排队。ARCREEL_GATE_LOCK 可覆盖机器锁路径，
ARCREEL_TESTMON_SEED_DIR 可覆盖增量测试种子缓存目录。
"""

import argparse
import ast
import contextlib
import fnmatch
import hashlib
import math
import os
import stat
import subprocess
import sys
import time
from array import array
from collections.abc import Generator, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO, TYPE_CHECKING, Literal

if TYPE_CHECKING:
    import portalocker

ROOT = Path(__file__).resolve().parent.parent
LOCK_PATH = Path(os.environ.get("ARCREEL_GATE_LOCK") or Path.home() / ".cache" / "arcreel" / "gate.lock")
TESTMON_SEED_DIR = Path(
    os.environ.get("ARCREEL_TESTMON_SEED_DIR") or Path.home() / ".cache" / "arcreel" / "testmon-seeds"
)
TESTMON_SEED_KEEP = 8
_TESTMON_SEED_SUFFIX = ".testmondata"
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_PYTEST_NO_TESTS_COLLECTED = 5


@dataclass(frozen=True)
class Step:
    argv: tuple[str, ...]
    cwd: Path = ROOT
    heavy: bool = False
    junit_runner: Literal["pytest", "vitest"] | None = None
    testmon_sources: tuple[str, ...] = ()
    publish_testmon_seed: bool = False

    def describe(self) -> str:
        command = " ".join(self.argv)
        return command if self.cwd == ROOT else f"{command}    # cwd={self.cwd.relative_to(ROOT)}"


UV = ("uv", "run")
PYTEST = (*UV, "python", "-m", "pytest")
# 按文件收集顺序先跑集成测试，让大量短单测填补长迁移和进程用例的收尾空档。
_BACKEND_WORKERS = "6" if not os.environ.get("CI") and (os.process_cpu_count() or 1) >= 8 else "4"
BACKEND_SUITE = Step(
    (*PYTEST, "-n", _BACKEND_WORKERS, "--dist", "loadfile", "--no-loadscope-reorder", "--max-worker-restart=0"),
    heavy=True,
)
BACKEND_TYPECHECK = Step((*UV, "basedpyright", "--warnings"))
FRONT = ROOT / "frontend"
FRONTEND_SUITE = Step(("pnpm", "test"), FRONT, heavy=True)
FULL_SUITES: dict[str, Step] = {
    "backend": BACKEND_SUITE,
    "frontend": FRONTEND_SUITE,
}

DOMAINS: dict[str, tuple[Step, ...]] = {
    "backend": (
        Step((*UV, "ruff", "check", ".")),
        Step((*UV, "ruff", "format", "--check", ".")),
        BACKEND_TYPECHECK,
        Step((*UV, "lint-imports")),
        Step((*UV, "deptry", "lib", "server", "alembic", "scripts", "tests")),
        BACKEND_SUITE,
    ),
    "market-core": (
        Step((*UV, "deptry", "src", "tests"), ROOT / "packages" / "arcreel-market-core"),
        Step((*UV, "python", "-m", "pytest"), ROOT / "packages" / "arcreel-market-core"),
    ),
    "catalog-core": (
        Step((*UV, "deptry", "src", "tests"), ROOT / "packages" / "arcreel-catalog-core"),
        Step((*UV, "python", "-m", "pytest"), ROOT / "packages" / "arcreel-catalog-core"),
    ),
    "workflows": (
        Step((*UV, "--project", ".github/hooks", "--locked", "pre-commit", "run", "--all-files", "actionlint")),
        Step((*UV, "--project", ".github/hooks", "--locked", "pre-commit", "run", "--all-files", "zizmor")),
    ),
    "frontend": (Step(("pnpm", "check:static"), FRONT), FRONTEND_SUITE),
    "desktop": (Step(("pnpm", "typecheck"), ROOT / "desktop"), Step(("pnpm", "test"), ROOT / "desktop")),
    "website": (Step(("pnpm", "check"), ROOT / "website"),),
    "e2e-live": (
        Step(("pnpm", "exec", "vite", "build"), FRONT),
        Step(("env", "E2E_PREBUILT=1", "pnpm", "e2e:live"), FRONT, heavy=True),
    ),
}

# 域 → 触发路径，fnmatch 通配（`*` 也跨目录分隔符）。与 CI 的 .github/actions/domain-filter/action.yml
# 对照维护：CI 的 backend 域对应这里的 backend、market-core 与 catalog-core，workflow 域对应 workflows；
BACKEND_TRIGGERS = (
    "lib/*",
    "server/*",
    "alembic/*",
    "alembic.ini",
    "conftest.py",
    "scripts/*",
    "desktop/scripts/*.py",
    "tests/*",
    "agent_runtime_profile/*",
    "packages/*",
    "pyproject.toml",
    "uv.lock",
    ".python-version",
    ".gitignore",
    "frontend/src/data/example-templates/*",
    "frontend/src/test/contracts/*",
)
DOCKER_ONLY_PATHS = ("Dockerfile", ".dockerignore", "public/*", "LICENSE", "NOTICE", "LICENSES/*")

TRIGGERS: dict[str, tuple[str, ...]] = {
    "backend": (*BACKEND_TRIGGERS, "evals/*"),
    "market-core": ("packages/arcreel-market-core/*", ".python-version"),
    "catalog-core": ("packages/arcreel-catalog-core/*", ".python-version"),
    "workflows": (".github/*", ".pre-commit-config.yaml"),
    "frontend": ("frontend/*", "desktop/src/shared/desktop-bridge.ts"),
    "desktop": ("desktop/*",),
    "website": ("website/*", "CONTRIBUTING.md", "README.md", "README.en.md"),
}

# 各 JS 域的目录通配已包含 pnpm-lock.yaml，workflows 的 .github/* 包含 hooks 的依赖文件。
_BACKEND_CACHE_INPUTS = (*TRIGGERS["backend"], ".github/*", ".release-please-config.json", "skills/*")
_CACHE_INPUTS = {
    **TRIGGERS,
    "backend": _BACKEND_CACHE_INPUTS,
    # 实机由 frontend/e2e/live/backend.py 启动，不加载 pytest 测试模块。
    # 仅从 Git 指纹中排除这些模块，保留共享数据、辅助代码和实机启动器。
    "e2e-live": (*_BACKEND_CACHE_INPUTS, *TRIGGERS["frontend"], ":(exclude)tests/*/test_*.py"),
    **{name: (*TRIGGERS[name], "pyproject.toml", "uv.lock") for name in ("market-core", "catalog-core")},
}
_CACHE_ENV = {"AUTH_ENABLED", "DATABASE_URL", "PYTEST_ADDOPTS", "HYPOTHESIS_PROFILE", "NODE_OPTIONS", "NODE_ENV"}
_CACHE_EXCLUDED = {"ARCREEL_GATE_LOCK", "ARCREEL_TESTMON_SEED_DIR", "ARCREEL_GATE_CACHE_DIR"}


def _matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def _unknown(path: str) -> bool:
    if path.endswith(".md") or path.startswith("docs/") or _matches(path, DOCKER_ONLY_PATHS):
        return False
    return not any(_matches(path, patterns) for patterns in TRIGGERS.values())


def select_domains(paths: Iterable[str]) -> list[str]:
    """按改动路径选域，顺序与 DOMAINS 一致。"""
    changed = list(paths)
    hit = {
        name
        for name, patterns in TRIGGERS.items()
        if any(fnmatch.fnmatchcase(path, pattern) for path in changed for pattern in patterns)
    }
    if not any(path.startswith("desktop/") and not _matches(path, ("desktop/scripts/*.py",)) for path in changed):
        hit.discard("desktop")
    if "workflows" in hit or ".gitignore" in changed:
        hit.update(("backend", "frontend", "website"))
    if any(_unknown(path) for path in changed):
        hit.update(("backend", "frontend"))
    if "backend" in hit or "frontend" in hit:
        hit.add("e2e-live")
    return [name for name in DOMAINS if name in hit]


def _vcs(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ("git", *args),  # noqa: S607 -- 开发者环境的 git 本就经 PATH 查找
        cwd=root,
        capture_output=True,
        check=True,
    )
    # NUL 分隔的 Git 路径可含回车，不能用 text=True 归一化换行。
    return os.fsdecode(completed.stdout or b"")


def changes(base: str, root: Path = ROOT) -> tuple[str, list[str]]:
    """相对 base 与 HEAD 公共祖先的全部改动：已提交、未提交与未跟踪的都算。

    关掉重命名识别，移动的文件新旧路径都列出来：旧路径所在域可能因此少了文件而失败。
    按 NUL 分隔读取，含非 ASCII 字符的路径才是原文而不是加引号的转义串。
    """
    merge_base = _vcs(root, "merge-base", base, "HEAD").strip()
    tracked = _vcs(root, "diff", "--name-only", "--no-renames", "-z", merge_base).split("\0")
    untracked = _vcs(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    return merge_base, sorted({*tracked, *untracked} - {""})


def _holder_note(lock_path: Path = LOCK_PATH) -> str:
    try:
        note = lock_path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return f"（当前持有者：{note}）" if note else ""


def _write_holder(handle: IO[str] | None, note: str) -> None:
    """锁文件的内容就是持有者说明，排队方据此打印是谁在跑。"""
    if handle is None:
        return
    handle.seek(0)
    handle.truncate()
    handle.write(note)
    handle.flush()


class GateLockTimeoutError(TimeoutError):
    """在指定时间内未能拿到机器级锁。"""


def _acquire_gate_lock(lock_path: Path = LOCK_PATH, *, timeout: float | None = None) -> portalocker.Lock:
    """拿到机器级锁后返回；别人持有时每秒重试，只在开始排队时打印一次。"""
    import portalocker

    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = portalocker.Lock(lock_path, mode="a", encoding="utf-8")
    waited_from = time.monotonic()
    announced = False
    while True:
        try:
            lock.acquire(timeout=0, fail_when_locked=True)
        except portalocker.AlreadyLocked:
            remaining = timeout - (time.monotonic() - waited_from) if timeout is not None else None
            if remaining is not None and remaining <= 0:
                raise GateLockTimeoutError(
                    f"[gate] 锁已被占用 {lock_path} {_holder_note(lock_path)}，等待超时（{timeout:g}s）"
                ) from None
            if not announced:
                print(f"[gate] 另一份闸门正在运行，排队等待 {lock_path} {_holder_note(lock_path)}", flush=True)
                announced = True
            time.sleep(1.0 if remaining is None else min(1.0, remaining))
            continue
        if announced:
            print(f"[gate] 等待 {time.monotonic() - waited_from:.0f}s 后拿到锁", flush=True)
        return lock


def _run(step: Step, root: Path = ROOT) -> int:
    started = time.monotonic()
    print(f"\n$ {step.describe()}", flush=True)
    env = {**os.environ, "TESTMON_DATAFILE": str(root / ".testmondata")} if "--testmon" in step.argv else None
    cwd = root / step.cwd.relative_to(ROOT) if step.cwd.is_relative_to(ROOT) else step.cwd
    if "pnpm" in step.argv and not (cwd / "node_modules").is_dir():
        rel = cwd.relative_to(root)
        print(f"[gate] 缺少 {rel}/node_modules，请先运行：pnpm --dir {rel} install --frozen-lockfile", file=sys.stderr)
        return 1
    code = subprocess.run(step.argv, cwd=cwd, env=env, check=False).returncode
    print(f"[gate] {'ok' if code == 0 else f'exit {code}'} in {time.monotonic() - started:.0f}s", flush=True)
    return code


def _execute(step: Step, root: Path = ROOT, *, lock_path: Path | None = None, lock_timeout: float | None = None) -> int:
    if not step.heavy:
        return _run(step, root)
    lock = _acquire_gate_lock(LOCK_PATH if lock_path is None else lock_path, timeout=lock_timeout)
    try:
        _write_holder(lock.fh, f"pid {os.getpid()} · {root} · {step.describe()}")
        return _run(step, root)
    finally:
        _write_holder(lock.fh, "")
        lock.release()


PACKAGE_TESTS = ("packages/*/tests/test_*.py", "packages/*/tests/*/test_*.py")
BACKEND_TESTS = ("tests/*/test_*.py", *PACKAGE_TESTS)
BACKEND_SOURCES = ("server/*.py", "lib/*.py", "packages/*/src/*.py")
BACKEND_SHARED = (
    "*/__init__.py",
    "*/__main__.py",
    "lib/db/*",
    "lib/i18n/*",
    "lib/config/*",
    "lib/project/project_migrations/*",
    "lib/project/data_validator.py",
    "lib/artifacts/artifact_manifest.py",
    "server/app.py",
    "server/http/shutdown.py",
    "server/http/i18n.py",
    "server/mcp/remote_mcp.py",
)
FRONTEND_SOURCES = ("frontend/src/*.ts", "frontend/src/*.tsx")
FRONTEND_LINT = (*FRONTEND_SOURCES, "frontend/e2e/*.ts", "frontend/e2e/*.mjs")
FRONTEND_SHARED = (
    "frontend/src/i18n/*",
    "frontend/src/types/workflow.ts",
    "frontend/src/branding.*",
    "frontend/src/test/*",
    "frontend/src/__mocks__/*",
    "frontend/src/main.tsx",
    *BACKEND_TRIGGERS,
)


def _only_live_specs(paths: list[str], root: Path) -> bool:
    return bool(paths) and all(
        fnmatch.fnmatchcase(p, "frontend/e2e/live/*.spec.ts") and (root / p).is_file() for p in paths
    )


def _is_backend_seed_safe_path(path: str, root: Path) -> bool:
    if _unknown(path):
        return False
    if not _matches(path, TRIGGERS["backend"]):
        return ((path.startswith("docs/") or path.endswith(".md")) and not path.startswith("skills/")) or _matches(
            path, FRONTEND_LINT
        )
    if not (root / path).is_file():
        return False
    return _matches(path, BACKEND_TESTS) or (_matches(path, BACKEND_SOURCES) and not _matches(path, BACKEND_SHARED))


def select_tests(name: str, paths: list[str], root: Path = ROOT) -> list[Step]:
    """为已命中的前端或后端域选择定向测试，遇到共享边界返回完整套件。"""
    suite = FULL_SUITES[name]
    if name == "frontend" and _only_live_specs([p for p in paths if name in select_domains([p])], root):
        return []
    sources = []
    tests = []
    has_package_tests = False
    all_backend_eligible = True
    for path in paths:
        if _unknown(path):
            return [suite]
        if not _matches(path, TRIGGERS[name]):
            if name == "backend" and not _is_backend_seed_safe_path(path, root):
                all_backend_eligible = False
            continue
        if not (root / path).is_file():
            return [suite]
        if name == "backend":
            if _matches(path, PACKAGE_TESTS):
                has_package_tests = True  # 子包域已单独运行 pytest。
            elif _matches(path, BACKEND_TESTS):
                tests.append(path)
            elif _matches(path, BACKEND_SOURCES) and not _matches(path, BACKEND_SHARED):
                sources.append(path)
            else:
                return [suite]
        elif not _matches(path, FRONTEND_SOURCES) or _matches(path, FRONTEND_SHARED):
            return [suite]
        elif _matches(path, ("*.test.ts", "*.test.tsx")):
            tests.append(path.removeprefix("frontend/"))
        else:
            sources.append(path.removeprefix("frontend/"))
    steps = []
    if name == "backend":
        if sources and not (root / ".testmondata").is_file():
            return [
                replace(
                    suite,
                    argv=(*suite.argv, "--testmon", "--testmon-noselect", "--blocking-guard-expect-all-exemptions"),
                    publish_testmon_seed=all_backend_eligible,
                    testmon_sources=tuple(sources),
                )
            ]
        if sources:
            steps.append(Step((*PYTEST, "--testmon"), junit_runner="pytest", testmon_sources=tuple(sources)))
        if tests:
            steps.append(Step((*PYTEST, *tests), junit_runner="pytest"))
    else:
        vitest = ("pnpm", "exec", "vitest")
        if sources:
            steps.append(Step((*vitest, "related", "--run", "--maxWorkers=3", *sources), FRONT, junit_runner="vitest"))
        if tests:
            steps.append(Step((*vitest, "run", "--maxWorkers=1", *tests), FRONT, junit_runner="vitest"))
    return steps if steps or has_package_tests else [suite]


def _source_fshas(path: Path) -> set[str]:
    """计算与 testmon 兼容的文件指纹（覆盖 git blob 与 read_source_sha 两种格式）。"""
    raw = path.read_bytes()
    git_blob = hashlib.sha1(b"blob %d\0" % len(raw) + raw, usedforsecurity=False).hexdigest()
    normalized = raw.replace(b"\f", b" ").replace(b"\r\n", b"\n")
    text = normalized.decode("utf-8", "replace")
    testmon_blob = hashlib.sha1(b"blob %d\0" % len(text) + normalized, usedforsecurity=False).hexdigest()
    return {git_blob, testmon_blob}


def _testmon_covers_current_sources(sources: Iterable[str], root: Path = ROOT) -> bool:
    """确认改动源码均已在 .testmondata 中以当前内容通过覆盖且库中无失败用例。"""
    import sqlite3

    pending = set(sources)
    db_path = root / ".testmondata"
    if not pending or not db_path.is_file():
        return False
    try:
        with contextlib.closing(sqlite3.connect(db_path)) as con:
            # pytest-testmon 2.4.2 将每条测试覆盖的 fp.id 存为无符号整数数组。
            if con.execute("PRAGMA user_version").fetchone() != (17,):
                return False
            passing_fps: set[int] = set()
            for failed, deps in con.execute("SELECT failed, deps FROM test"):
                if failed != 0 or not isinstance(deps, bytes):
                    return False
                passing_fps.update(array("I", deps))
            rows = con.execute(
                """
                SELECT f.path, f.fsha, fp.id, fp.stale
                FROM file f JOIN fp ON fp.file_id = f.id
                WHERE f.fsha IS NOT NULL
                """
            )
            for path, fsha, fp_id, stale in rows:
                if path in pending and stale == 0 and fp_id in passing_fps and fsha in _source_fshas(root / path):
                    pending.remove(path)
    except sqlite3.Error, OSError, ValueError:
        return False
    return not pending


def _is_hex_sha(value: str) -> bool:
    return len(value) in {40, 64} and all(ch in _HEX_DIGITS for ch in value)


def _seed_path(seed_dir: Path, merge_base: str) -> Path | None:
    if not _is_hex_sha(merge_base):
        return None
    return seed_dir / f"{merge_base}{_TESTMON_SEED_SUFFIX}"


@contextlib.contextmanager
def _atomic_destination(destination: Path) -> Generator[Path]:
    import tempfile

    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        yield tmp_path
        os.replace(tmp_path, destination)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def _snapshot_sqlite(source: Path, destination: Path) -> None:
    import sqlite3

    with (
        _atomic_destination(destination) as tmp_path,
        contextlib.closing(sqlite3.connect(source)) as src_con,
        contextlib.closing(sqlite3.connect(tmp_path)) as dst_con,
    ):
        src_con.backup(dst_con)


def _copy_atomic(source: Path, destination: Path) -> None:
    import shutil

    with _atomic_destination(destination) as tmp_path:
        shutil.copyfile(source, tmp_path)


def _prune_testmon_seeds(seed_dir: Path, *, keep: int = TESTMON_SEED_KEEP, preserve: Path | None = None) -> None:
    if keep < 1 or not seed_dir.is_dir():
        return
    candidates: list[tuple[int, str, Path]] = []
    for entry in seed_dir.glob(f"*{_TESTMON_SEED_SUFFIX}"):
        if not _is_hex_sha(entry.name.removesuffix(_TESTMON_SEED_SUFFIX)):
            continue
        if preserve is not None and entry == preserve:
            continue
        try:
            mtime_ns = entry.stat().st_mtime_ns
        except OSError:
            continue
        candidates.append((mtime_ns, entry.name, entry))
    candidates.sort(reverse=True)
    allowed_others = keep - 1 if preserve is not None else keep
    for _, _, stale in candidates[allowed_others:]:
        with contextlib.suppress(OSError):
            stale.unlink()


def _restore_testmon_seed(root: Path, merge_base: str | None, seed_dir: Path) -> bool:
    if not merge_base:
        return False
    seed = _seed_path(seed_dir, merge_base)
    if seed is None or not seed_dir.is_dir():
        return False
    if not seed.is_file():
        try:
            history = _vcs(root, "rev-list", "--first-parent", "-n", "64", merge_base)
        except subprocess.CalledProcessError, OSError:
            return False
        for sha in history.splitlines():
            candidate = _seed_path(seed_dir, sha)
            if candidate is None or not candidate.is_file():
                continue
            if sha != merge_base:
                try:
                    between = [
                        p
                        for p in _vcs(root, "diff", "--name-only", "--no-renames", "-z", sha, merge_base).split("\0")
                        if p
                    ]
                except subprocess.CalledProcessError, OSError:
                    return False
                if not all(_is_backend_seed_safe_path(p, root) for p in between):
                    return False
            seed = candidate
            break
        else:
            return False
    target = root / ".testmondata"
    try:
        _copy_atomic(seed, target)
    except OSError as error:
        print(f"[gate] 继承增量测试种子失败，回退冷启动：{error}", flush=True)
        return False
    print(f"[gate] 已从共享缓存继承 {seed.stem[:12]} 增量测试种子", flush=True)
    return True


def _publish_testmon_seed(
    root: Path,
    merge_base: str | None,
    seed_dir: Path,
    *,
    keep: int = TESTMON_SEED_KEEP,
) -> Path | None:
    import sqlite3

    if not merge_base:
        return None
    source = root / ".testmondata"
    seed = _seed_path(seed_dir, merge_base)
    if seed is None or not source.is_file():
        return None
    try:
        _snapshot_sqlite(source, seed)
        _prune_testmon_seeds(seed_dir, keep=keep, preserve=seed)
    except (sqlite3.Error, OSError) as error:
        print(f"[gate] 发布增量测试种子失败：{error}", flush=True)
        return None
    print(f"[gate] 已发布 {merge_base[:12]} 增量测试种子到 {seed}", flush=True)
    return seed


def _run_selected(step: Step, root: Path = ROOT) -> tuple[int, bool]:
    """运行定向测试并返回 (退出码, 是否实际执行了至少一条用例)。"""
    import tempfile
    import xml.etree.ElementTree as ET

    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "selected.xml"
        options = (
            ("--passWithNoTests", "--reporter=default", "--reporter=junit", f"--outputFile.junit={report}")
            if step.junit_runner == "vitest"
            else (f"--junitxml={report}",)
        )
        code = _run(replace(step, argv=(*step.argv, *options)), root)
        if code:
            return code, False
        ran_tests = report.is_file() and any(case.find("skipped") is None for case in ET.parse(report).iter("testcase"))
        return 0, ran_tests


def _absolute_imports(body: Iterable[ast.AST]) -> set[str]:
    imports: set[str] = set()
    for node in body:
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            imports.add(node.module)
            imports.update(f"{node.module}.{alias.name}" for alias in node.names)
    return imports


def _importers(
    root: Path, modules: set[str], files: Iterable[Path], *, extra_tests: set[str] | None = None
) -> dict[str, set[str]]:
    """顶层导入用于判断覆盖入口。测试或夹具内的局部导入只补选，不取代调用方或全量回退。"""
    targets: dict[str, set[str]] = {module: set() for module in modules}
    stems = {name.rsplit(".", 1)[-1].encode() for name in modules}
    for file in files:
        source = file.read_bytes()
        if not any(stem in source for stem in stems):
            continue
        tree = ast.parse(source, filename=str(file))
        path = file.relative_to(root).as_posix()
        for module in modules & _absolute_imports(tree.body):
            targets[module].add(path)
        if extra_tests is not None and any(
            not modules.isdisjoint(_absolute_imports(ast.walk(node)))
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ):
            extra_tests.add(path)
    return targets


def _cold_backend_tests(root: Path, sources: tuple[str, ...], paths: list[str]) -> list[str]:
    """优先找直接测试。没有直接测试的模块只追到它的下一层调用方。"""
    if not sources or any(not path.startswith(("lib/", "server/")) for path in sources):
        return []

    def module(path: str) -> str:
        return path.removesuffix(".py").replace("/", ".")

    selected = {path for path in paths if _matches(path, BACKEND_TESTS) and path.startswith("tests/")}
    try:
        tests = [p for p in (root / "tests").rglob("*.py") if p.name.startswith("test_") or p.name.endswith("_test.py")]
        direct = _importers(root, {module(path) for path in sources}, tests, extra_tests=selected)
        selected.update(*direct.values())
        missing = {name for name, hits in direct.items() if not hits}
        if missing:
            callers = _importers(root, missing, (f for pkg in ("lib", "server") for f in (root / pkg).rglob("*.py")))
            consumers = _importers(
                root, {module(p) for group in callers.values() for p in group}, tests, extra_tests=selected
            )
            for group in callers.values():
                if not any(consumers[module(p)] for p in group):
                    return []
            selected.update(*consumers.values())
    except OSError, SyntaxError:
        return []
    return sorted(selected)


def _run_indexed_backend(indexed: Step, edited: Step | None = None, *, root: Path) -> tuple[int, bool]:
    """testmon 按文件并行选测。显式改过的测试另跑，只有 testmon 写索引。"""
    parallel = (*indexed.argv, "-n", "4", "--dist", "loadfile", "--max-worker-restart=0")
    if edited is None:
        return _run_selected(replace(indexed, argv=parallel), root)
    excluded = (f"--ignore={path}" for path in edited.argv[len(PYTEST) :])
    related = replace(indexed, argv=(*parallel, *excluded))
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(_run_selected, related, root)
        explicit = _run_selected(edited, root)
        affected = future.result()
    print(f"[gate] 并行选测用时 {time.monotonic() - started:.2f}s", flush=True)
    # 一组零命中时不能让回退全量掩盖另一组的失败。
    for code, _ in (explicit, affected):
        if code not in {0, _PYTEST_NO_TESTS_COLLECTED}:
            return code, False
    if not explicit[1]:
        return _PYTEST_NO_TESTS_COLLECTED, False
    if not affected[1]:
        # 唯一受影响的用例可能恰好在排除的文件里。让原命令辨别，再沿用原有的零命中处理。
        return _run_selected(indexed, root)
    return affected


def _run_quick_tests(
    name: str,
    paths: list[str],
    root: Path = ROOT,
    *,
    merge_base: str | None = None,
    seed_dir: Path | None = None,
    lock_path: Path | None = None,
    lock_timeout: float | None = None,
) -> int:
    effective_seed_dir = TESTMON_SEED_DIR if seed_dir is None else seed_dir
    steps = select_tests(name, paths, root)
    if name == "backend" and len(steps) == 1 and "--testmon-noselect" in steps[0].argv:
        cold = steps[0]
        if _restore_testmon_seed(root, merge_base, effective_seed_dir):
            steps = select_tests(name, paths, root)
        elif cold.publish_testmon_seed and not os.environ.get("CI"):
            selected = _cold_backend_tests(root, cold.testmon_sources, paths)
            if selected:
                print("[gate] 无增量索引，按静态导入选测并运行已改测试，推送前仍需 --full", flush=True)
                command = BACKEND_SUITE.argv if len(selected) >= 8 else PYTEST
                steps = [Step((*command, *selected), junit_runner="pytest")]
    if len(steps) == 1 and steps[0].heavy:
        step = steps[0]
        code = _execute(step, root, lock_path=lock_path, lock_timeout=lock_timeout)
        if code == 0 and step.publish_testmon_seed:
            _publish_testmon_seed(root, merge_base, effective_seed_dir)
        return code

    results: Iterable[tuple[Step, tuple[int, bool]]]
    if (
        name == "backend"
        and steps
        and steps[0].testmon_sources
        and not os.environ.get("CI")
        and (os.process_cpu_count() or 1) >= 8
    ):
        results = [(steps[0], _run_indexed_backend(*steps, root=root))]
    else:
        results = ((step, _run_selected(step, root)) for step in steps)
    for step, (code, ran_tests) in results:
        if code == 0 and ran_tests:
            continue
        if code == 0 and step.testmon_sources and _testmon_covers_current_sources(step.testmon_sources, root):
            print(f"[gate] {name} 增量缓存已覆盖当前改动，无需重跑", flush=True)
            continue
        if code in {0, _PYTEST_NO_TESTS_COLLECTED}:
            print(f"[gate] {name} 零命中，运行完整测试", flush=True)
            return _execute(FULL_SUITES[name], root, lock_path=lock_path, lock_timeout=lock_timeout)
        return code
    return 0


def _quick_static_steps(name: str, paths: list[str], root: Path) -> tuple[Step, ...]:
    steps = tuple(step for step in DOMAINS[name] if not step.heavy)
    changed = [p for p in paths if name in select_domains([p])]
    if not changed:
        return steps
    if name == "backend":
        if not all(_is_backend_seed_safe_path(p, root) for p in changed):
            return steps
        scoped = Step((*BACKEND_TYPECHECK.argv, *changed))
        return tuple(scoped if step == BACKEND_TYPECHECK else step for step in steps)
    if not all(
        _matches(p, FRONTEND_LINT) and not _matches(p, FRONTEND_SHARED) and (root / p).is_file() for p in changed
    ):
        return steps
    # 依赖图与未使用导出由完整闸门和 CI 统一检查。
    files = (p.removeprefix("frontend/") for p in changed)
    return (
        Step(("pnpm", "typecheck"), FRONT),
        Step(("pnpm", "exec", "eslint", *files), FRONT),
    )


def _website_doc_subdirs(path: str) -> tuple[str, ...]:
    if path.startswith("website/docs/"):
        base = "website/docs"
        rel = path.removeprefix("website/docs/")
    elif "/docusaurus-plugin-content-docs/current/" in path:
        prefix, rel = path.split("/docusaurus-plugin-content-docs/current/", 1)
        base = f"{prefix}/docusaurus-plugin-content-docs/current"
    else:
        return ()
    parts = rel.split("/")[:-1]
    return tuple("/".join((base, *parts[: i + 1])) for i in range(len(parts)))


def _subdirs_exist_in_base(paths: Iterable[str], root: Path, merge_base: str | None) -> bool:
    if not merge_base:
        return True
    subdirs = sorted({subdir for path in paths for subdir in _website_doc_subdirs(path)})
    if not subdirs:
        return True
    for subdir in subdirs:
        try:
            _vcs(root, "cat-file", "-e", f"{merge_base}:{subdir}")
        except subprocess.CalledProcessError, OSError:
            return False
    return True


def _quick_website_steps(paths: list[str], root: Path, *, merge_base: str | None = None) -> tuple[Step, ...]:
    docs = (
        "website/docs/*.md",
        "website/docs/*.mdx",
        "website/i18n/*/docusaurus-plugin-content-docs/*.md",
        "website/i18n/*/docusaurus-plugin-content-docs/*.mdx",
        "website/i18n/translation.lock.json",
    )
    changed = [p for p in paths if "website" in select_domains([p])]
    if (
        changed
        and all(_matches(p, docs) and (root / p).is_file() for p in changed)
        and _subdirs_exist_in_base(changed, root, merge_base)
    ):
        return (Step(("pnpm", "check:docs"), ROOT / "website"),)
    return DOMAINS["website"]


def _quick_live_steps(paths: list[str], root: Path) -> tuple[Step, ...]:
    build, live = DOMAINS["e2e-live"]
    triggers = [p for p in paths if _matches(p, ("frontend/e2e/*", "frontend/playwright.config.ts")) or _unknown(p)]
    if not triggers:
        return ()
    if _only_live_specs(triggers, root):
        specs = (p.removeprefix("frontend/") for p in triggers)
        live = replace(live, argv=(*live.argv, *specs))
    return build, live


def _input_digest(domain: str, entries: dict[str, str]):
    env = sorted(
        (k, v)
        for k, v in os.environ.items()
        if (k in _CACHE_ENV or k.startswith(("ARCREEL_", "E2E_", "FC_"))) and k not in _CACHE_EXCLUDED
    )
    digest = hashlib.sha256(repr(("gate-v1", domain, sys.version_info[:3], env)).encode())
    for path, value in sorted(entries.items()):
        digest.update(os.fsencode(path) + b"\0" + value.encode() + b"\0")
    return digest


def _domain_fingerprint(domain: str, root: Path, *, full: bool, paths: list[str]) -> tuple[str, ...] | None:
    """按复用优先级返回完整、快检的键。最后一个键用于记录本次通过结果。"""
    if any(_unknown(path) for path in paths):
        return None
    patterns = (*_CACHE_INPUTS[domain], "scripts/gate.py")
    try:
        # -v 区分未跟踪文件 (?)，并暴露 assume-unchanged / skip-worktree 等不可信索引项。
        listing = _vcs(root, "ls-files", "-sv", "-z", "--others", "--exclude-standard", "--", *patterns)
        if not listing:
            return None
        dirty = set(_vcs(root, "diff", "--no-renames", "--name-only", "-z", "--", *patterns).split("\0"))
        entries: dict[str, str] = {}
        for entry in listing.split("\0"):
            if not entry:
                continue
            if entry.startswith("? "):
                # pre-commit --all-files 只检查已跟踪文件，新增工作流暂存前不能复用。
                if domain == "workflows":
                    return None
                dirty.add(entry[2:])
                continue
            metadata, path = entry.split("\t", 1)
            if not metadata.startswith(("H 100644 ", "H 100755 ")) or not metadata.endswith(" 0"):
                return None
            entries[path] = metadata
        # 让暂存前后的同一份内容共用结果。工作区走与索引一致的 Git blob 标识，
        # 不应用 clean 过滤器。删除项与暂存删除后的索引一样，不再参与指纹。
        modes: dict[str, str] = {}
        for path in dirty - {""}:
            file = root / path
            try:
                mode = file.lstat().st_mode
            except FileNotFoundError:
                entries.pop(path, None)
                continue
            if not stat.S_ISREG(mode):
                return None
            modes[path] = "100755" if mode & stat.S_IXUSR else "100644"
        if modes:
            blobs = _vcs(root, "hash-object", "--no-filters", "--", *modes).splitlines()
            for (path, git_mode), blob in zip(modes.items(), blobs, strict=True):
                entries[path] = f"H {git_mode} {blob} 0"
    except subprocess.CalledProcessError, OSError, ValueError:
        return None

    digest = _input_digest(domain, entries)
    full_key = digest.hexdigest()
    if full:
        return (full_key,)
    relevant = sorted(p for p in paths if domain in select_domains([p]))
    digest.update(b"quick\0" + repr(relevant).encode())
    return full_key, digest.hexdigest()


def _cached_pass(directory: Path, keys: tuple[str, ...]) -> str | None:
    for key in keys:
        with contextlib.suppress(OSError):
            if (directory / f"{key}.pass").read_bytes() == key.encode():
                return key
    return None


def _cache_dir() -> Path:
    return Path(os.environ.get("ARCREEL_GATE_CACHE_DIR") or Path.home() / ".cache" / "arcreel" / "gate-pass-cache")


def _checked_head(base: str, paths: list[str]) -> tuple[str, list[str]] | None:
    """仅完整通过的提交可作为下一次默认快检的基线。"""
    cache_dir = _cache_dir()
    if not paths or not cache_dir.is_dir() or any(_unknown(p) for p in paths):
        return None
    try:
        head, edits = changes("HEAD")
        if head == base or not edits or "scripts/gate.py" in edits or any(_unknown(p) for p in edits):
            return None
        # ls-tree 取得提交中的内容和权限。--with-tree 补回已暂存删除的文件，
        # 让 Git 按工作区指纹相同的路径规则过滤（包括排除项）。
        tree = {}
        for record in _vcs(ROOT, "ls-tree", "-rz", head).rstrip("\0").split("\0"):
            metadata, path = record.split("\t", 1)
            mode, _, blob = metadata.split()
            tree[path] = f"H {mode} {blob} 0"
        for domain in select_domains(paths):
            listing = _vcs(
                ROOT, "ls-files", "-vz", f"--with-tree={head}", "--", *_CACHE_INPUTS[domain], "scripts/gate.py"
            )
            names = listing.rstrip("\0").split("\0")
            if any(not row.startswith("H ") for row in names):
                return None
            entries = {row[2:]: tree[row[2:]] for row in names if row[2:] in tree}
            key = _input_digest(domain, entries).hexdigest()
            if not _cached_pass(cache_dir, (key,)):
                return None
    except subprocess.CalledProcessError, OSError, ValueError:
        return None
    return head, edits


def _record_pass(directory: Path, key: str) -> None:
    # 缓存不可写或被另一个 worktree 清理时，保留本次门禁的真实退出码。
    with contextlib.suppress(OSError):
        with _atomic_destination(directory / f"{key}.pass") as tmp:
            tmp.write_bytes(key.encode())
        files = (p for p in directory.glob("*.pass") if _is_hex_sha(p.stem))
        for stale in sorted(files, key=lambda p: p.stat().st_mtime_ns, reverse=True)[128:]:
            stale.unlink(missing_ok=True)


def _run_static(checks: dict[str, list[Step]], complete: set[str], root: Path) -> int:
    def run_steps(steps: list[Step]) -> int:
        for step in steps:
            if code := _run(step, root):
                return code
        return 0

    # 两个全仓扫描互不依赖。只重叠这两组，其他域和需要机器锁的测试仍串行。
    if {"frontend", "backend"} <= complete and checks.get("frontend") and checks.get("backend"):
        with ThreadPoolExecutor(max_workers=1) as pool:
            frontend = pool.submit(run_steps, checks.pop("frontend"))
            backend = run_steps(checks.pop("backend"))
            frontend_code = frontend.result()
        if backend or frontend_code:
            return backend or frontend_code
    for steps in checks.values():
        if code := run_steps(steps):
            return code
    return 0


def run_domains(
    domains: list[str],
    paths: list[str],
    complete: set[str],
    root: Path = ROOT,
    *,
    merge_base: str | None = None,
    seed_dir: Path | None = None,
    lock_path: Path | None = None,
    lock_timeout: float | None = None,
    cache: bool = True,
) -> int:
    started = time.monotonic()
    ran = []
    complete = complete.copy()
    cache_dir = _cache_dir()
    cache = cache and not os.environ.get("CI")
    # 定向测试也可能因零命中升级为全量，等所有域的静态检查通过后再选测。
    checks: dict[str, list[Step]] = {}
    pending: list[tuple[str, list[Step], tuple[str, ...] | None]] = []
    for name in domains:
        steps = DOMAINS[name]
        if name == "website" and name not in complete:
            steps = _quick_website_steps(paths, root, merge_base=merge_base)
        elif name == "e2e-live" and name not in complete:
            steps = _quick_live_steps(paths, root)
            if not steps:
                print("[gate] 快检跳过 e2e-live", flush=True)
                continue
        elif name in FULL_SUITES and name not in complete:
            steps = _quick_static_steps(name, paths, root)
            suite = FULL_SUITES[name]
            if (*steps, suite) == DOMAINS[name] and select_tests(name, paths, root) == [suite]:
                steps = DOMAINS[name]
        # 快检可能实际执行完整域。按执行步骤复用，定向选测和部分静态检查仍只记快检。
        if steps == DOMAINS[name]:
            complete.add(name)
        ran.append(name)
        keys = _domain_fingerprint(name, root, full=name in complete, paths=paths) if cache else None
        if keys and (key := _cached_pass(cache_dir, keys)):
            print(f"[gate] {name} 输入未变，复用已通过结果（{key[:12]}）", flush=True)
            continue
        checks[name] = []
        deferred = []
        for step in steps:
            if step.heavy or name == "e2e-live":
                deferred.append(step)
            else:
                checks[name].append(step)
        pending.append((name, deferred, keys))
    if code := _run_static(checks, complete, root):
        return code
    for name, deferred, keys in pending:
        for step in deferred:
            if code := _execute(step, root, lock_path=lock_path, lock_timeout=lock_timeout):
                return code
        if name in FULL_SUITES and name not in complete:
            code = _run_quick_tests(
                name,
                paths,
                root,
                merge_base=merge_base,
                seed_dir=seed_dir,
                lock_path=lock_path,
                lock_timeout=lock_timeout,
            )
            if code:
                return code
        # 等锁或执行期间输入可能已变，不能给未经验证的版本签发通过结果。
        if keys and keys == _domain_fingerprint(name, root, full=name in complete, paths=paths):
            _record_pass(cache_dir, keys[-1])
    print(f"[gate] {' '.join(ran)} 全部通过，用时 {time.monotonic() - started:.0f}s", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("domains", nargs="*", metavar="DOMAIN", help="|".join(DOMAINS))
    parser.add_argument(
        "--changed",
        nargs="?",
        const="",
        metavar="BASE",
        help="按相对 BASE（默认 origin/main）的改动选域，可与点名的域合并",
    )
    parser.add_argument("--base", metavar="REF", help="指定 --changed 的比较基准，单独使用时也按改动选域")
    wait = parser.add_mutually_exclusive_group()
    wait.add_argument("--lock-timeout", type=float, metavar="SECONDS", help="等待机器锁的秒数（默认一直等待）")
    wait.add_argument("--no-wait", action="store_true", help="锁被占用时立即退出，等同于 --lock-timeout 0")
    parser.add_argument("--list", action="store_true", help="列出各域的触发路径与步骤后退出")
    parser.add_argument("--full", action="store_true", help="完整运行所有命中域")
    parser.add_argument("--no-cache", action="store_true", help="不读取或写入域检查通过结果")
    args = parser.parse_args(argv)
    if args.lock_timeout is not None and (not math.isfinite(args.lock_timeout) or args.lock_timeout < 0):
        parser.error("--lock-timeout 必须是非负有限秒数")
    default_quick = not (
        args.full or args.domains or args.no_cache or args.base or args.changed or os.environ.get("CI")
    )
    if args.base is not None:
        args.changed = args.base
    if args.list:
        for name, steps in DOMAINS.items():
            triggers = TRIGGERS.get(name)
            print(f"{name}    # {' '.join(triggers) if triggers else '随 backend / frontend 触发'}")
            for step in steps:
                print(f"  {step.describe()}")
        return 0
    unknown = [name for name in args.domains if name not in DOMAINS]
    if unknown:
        parser.error(f"未知的域：{', '.join(unknown)}；可选 {', '.join(DOMAINS)}")
    selected: set[str] = set(args.domains)
    paths: list[str] = []
    merge_base: str | None = None
    if args.changed == "" or (args.changed is None and not args.domains):
        args.changed = "origin/main"
    if args.changed is not None:
        try:
            merge_base, paths = changes(args.changed)
        except subprocess.CalledProcessError as error:
            parser.error(f"读取相对 {args.changed} 的改动失败：{os.fsdecode(error.stderr).strip()}")
        if default_quick and (prior := _checked_head(merge_base, paths)):
            merge_base, paths = prior
            args.changed = f"已完整检查的 HEAD {merge_base[:9]}"
        picked = select_domains(paths)
        print(f"[gate] 相对 {args.changed} 改动 {len(paths)} 个文件，命中域：{' '.join(picked) or '无'}", flush=True)
        selected.update(picked)
    domains = [name for name in DOMAINS if name in selected]
    try:
        return run_domains(
            domains,
            paths,
            selected if args.full else set(args.domains),
            merge_base=merge_base,
            lock_timeout=0.0 if args.no_wait else args.lock_timeout,
            cache=not args.no_cache,
        )
    except GateLockTimeoutError as error:
        print(error, file=sys.stderr)
        return 75


if __name__ == "__main__":
    sys.exit(main())
