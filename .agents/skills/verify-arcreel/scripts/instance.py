#!/usr/bin/env python3
"""verify-arcreel 的 Launch / Doctor / Stop：在隔离数据根上拉起、体检与回收本地 ArcReel 实例。

    uv run python .agents/skills/verify-arcreel/scripts/instance.py launch [--auth] [--skip-build]
    uv run python .agents/skills/verify-arcreel/scripts/instance.py doctor --data-dir <DATA_DIR>
    uv run python .agents/skills/verify-arcreel/scripts/instance.py stop --data-dir <DATA_DIR>

launch 复用 scripts/local_instance.py，并把当前 HEAD 注入 ARCREEL_BUILD_COMMIT，使 /health 报告实例的构建 commit。
构建 frontend/dist 后写入构建戳；--skip-build 只接受构建戳与当前仓库、前端输入一致的 dist。
doctor 先做本地身份与隔离检查，任一失败即中止，不发任何 HTTP 请求；全部通过后才访问 /health 与认证接口。
任一检查失败时退出码为 1。
"""

import argparse
import contextlib
import hashlib
import ipaddress
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import psutil

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from scripts import local_instance

SIDECAR = "verify-arcreel.json"
BUILD_STAMP = Path("frontend/dist/.verify-arcreel-build.json")
SOURCE_PATHS = ("frontend/src", "frontend/index.html", "server", "lib", "alembic")
FRONTEND_INPUTS = (
    "frontend/src",
    "frontend/public",
    "frontend/index.html",
    "frontend/package.json",
    "frontend/pnpm-lock.yaml",
    "frontend/vite.config.*",
    "frontend/tsconfig*.json",
)
DEFAULT_PASSWORD = "arcreel-local-verify"
STOP_TIMEOUT = 10.0


def git_bytes(*args: str) -> bytes:
    executable = shutil.which("git")
    if executable is None:
        raise RuntimeError("PATH 中找不到 git")
    return subprocess.run(
        (executable, "-c", "core.quotepath=false", *args), cwd=ROOT, capture_output=True, check=True
    ).stdout


def git(*args: str) -> str:
    return git_bytes(*args).decode("utf-8").strip()


def changed_paths(status: bytes) -> list[str]:
    """解析 `git status --porcelain=v1 -z`：NUL 分隔、路径不转义，重命名与复制项后跟原路径。"""
    fields = status.split(b"\0")
    paths: list[str] = []
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if len(entry) < 4:
            continue
        paths.append(os.fsdecode(entry[3:]))
        if entry[:1] in (b"R", b"C"):
            paths.append(os.fsdecode(fields[index]))
            index += 1
    return sorted(set(paths))


def fingerprint(pathspecs: Sequence[str]) -> str:
    """按内容给一组路径取指纹：索引中的 blob 哈希，加上所有已改动或未跟踪文件的当前字节。"""
    digest = hashlib.sha256(git_bytes("ls-files", "-s", "-z", "--", *pathspecs))
    status = git_bytes("status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *pathspecs)
    for name in changed_paths(status):
        file = ROOT / name
        digest.update(os.fsencode(name) + b"\0")
        digest.update(file.read_bytes() if file.is_file() else b"<missing>")
    return digest.hexdigest()


def source_fingerprint() -> str:
    return fingerprint(SOURCE_PATHS)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_stamp() -> dict[str, Any] | None:
    try:
        stamp = json.loads((ROOT / BUILD_STAMP).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return stamp if isinstance(stamp, dict) else None


def stamp_problems(stamp: dict[str, Any] | None) -> list[str]:
    """构建戳与当前仓库、前端输入、dist 入口是否一致；返回不一致项。"""
    if stamp is None:
        return [f"缺少构建戳 {BUILD_STAMP}"]
    problems: list[str] = []
    if stamp.get("repo_root") != str(ROOT):
        problems.append(f"dist 由其他仓库构建：{stamp.get('repo_root')}")
    if stamp.get("frontend_inputs") != fingerprint(FRONTEND_INPUTS):
        problems.append("构建后前端输入有改动")
    index = ROOT / local_instance.FRONTEND_DIST_INDEX
    if not index.is_file() or stamp.get("index_sha256") != sha256_file(index):
        problems.append("dist/index.html 与构建戳不符（构建后被替换）")
    return problems


def prepare_frontend(skip_build: bool, commit: str) -> dict[str, Any]:
    if skip_build:
        stamp = read_stamp()
        problems = stamp_problems(stamp)
        if problems:
            raise RuntimeError("拒绝复用过期的 frontend/dist：" + "；".join(problems) + "。去掉 --skip-build 重新构建")
        assert stamp is not None
        return stamp
    before = fingerprint(FRONTEND_INPUTS)
    local_instance.ensure_frontend_dist(ROOT)
    if fingerprint(FRONTEND_INPUTS) != before:
        raise RuntimeError("构建期间前端输入有改动，重新 launch")
    stamp = {
        "repo_root": str(ROOT),
        "commit": commit,
        "frontend_inputs": before,
        "index_sha256": sha256_file(ROOT / local_instance.FRONTEND_DIST_INDEX),
    }
    (ROOT / BUILD_STAMP).write_text(json.dumps(stamp, indent=2) + "\n", encoding="utf-8")
    return stamp


def alembic_head() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(ROOT / "alembic"))
    heads = ScriptDirectory.from_config(config).get_heads()
    return ",".join(sorted(heads))


def db_revision(db_file: Path) -> str | None:
    if not db_file.is_file():
        return None
    with sqlite3.connect(f"{db_file.as_uri()}?mode=ro", uri=True) as conn:
        rows = conn.execute("SELECT version_num FROM alembic_version").fetchall()
    return ",".join(sorted(row[0] for row in rows))


def terminate_tree(state: dict[str, Any]) -> list[int]:
    """先快照进程树，再终止全部后代与主进程；返回强杀后仍存活的 pid。"""
    process = local_instance.owned_process(state)
    if process is None:
        return []
    tree = [process]
    with contextlib.suppress(psutil.NoSuchProcess):
        tree += process.children(recursive=True)
    for proc in reversed(tree):
        with contextlib.suppress(psutil.NoSuchProcess):
            proc.terminate()
    _, alive = psutil.wait_procs(tree, timeout=STOP_TIMEOUT)
    for proc in alive:
        with contextlib.suppress(psutil.NoSuchProcess):
            proc.kill()
    _, alive = psutil.wait_procs(alive, timeout=3)
    return [proc.pid for proc in alive]


def launch(args: argparse.Namespace) -> dict[str, Any]:
    commit = git("rev-parse", "HEAD")
    build = prepare_frontend(args.skip_build, commit)
    source = source_fingerprint()

    def popen(command: Sequence[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            list(command),
            cwd=kwargs["cwd"],
            env={**kwargs["env"], "ARCREEL_BUILD_COMMIT": commit},
            stdout=kwargs["stdout"],
            stderr=kwargs["stderr"],
            start_new_session=kwargs["start_new_session"],
        )

    state = local_instance.start_instance(
        port=args.port,
        auth_enabled=args.auth,
        password=args.password,
        skip_build=True,
        wait_timeout=args.wait_timeout,
        popen=popen,
    )
    data_dir = Path(state["data_dir"]).resolve()
    try:
        sidecar = {
            "build_commit": commit,
            "source_fingerprint": source,
            "frontend_build": build,
            "repo_root": str(ROOT),
            "data_dir": str(data_dir),
            "pid": state["pid"],
            "created_at": state["created_at"],
        }
        (data_dir / SIDECAR).write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")
        revision = db_revision(data_dir / "data" / "arcreel.db")
        head = alembic_head()
        if revision != head:
            raise RuntimeError(f"数据库迁移未就绪：alembic_version={revision}，head={head}")
    except BaseException:
        survivors = terminate_tree(state)
        with contextlib.suppress(Exception):
            local_instance.stop_instance(data_dir=data_dir)
        if data_dir.exists() and not survivors:
            with contextlib.suppress(Exception):
                local_instance.cleanup_data_dir(data_dir)
        raise
    return {**state, **sidecar, "db_revision": revision}


def http(url: str, *, data: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, Any]:
    request = urllib.request.Request(url, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            status, body = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, body = exc.code, exc.read()
    except OSError as exc:
        return 0, str(exc)
    try:
        return status, json.loads(body.decode("utf-8"))
    except ValueError:
        return status, body.decode("utf-8", errors="replace")


def listening_pids(port: int) -> set[int]:
    pids: set[int] = set()
    for proc in psutil.process_iter():
        try:
            connections = proc.net_connections(kind="inet")
        except psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess:
            continue
        if any(c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port for c in connections):
            pids.add(proc.pid)
    return pids


def real_data_roots() -> set[Path]:
    roots = {ROOT / "projects", Path.home() / "projects"}
    for line in git("worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            roots.add(Path(line.removeprefix("worktree ")) / "projects")
    configured = os.environ.get("ARCREEL_DATA_DIR") or os.environ.get("AI_ANIME_PROJECTS")
    if configured:
        roots.add(Path(configured))
    return {root.expanduser().resolve() for root in roots}


def load_owned(data_dir: Path) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """读取状态与 sidecar，并核对三者绑定：请求的目录即状态记录的规范 data_dir，哨兵与 sidecar 在该目录且指向同一进程。"""
    _, state = local_instance.load_instance_state(data_dir)
    sidecar = json.loads((data_dir / SIDECAR).read_text(encoding="utf-8"))
    problems: list[str] = []
    recorded = Path(str(state.get("data_dir", ""))).expanduser().resolve()
    if recorded != data_dir:
        problems.append(f"instance.json 记录的数据根是 {recorded}，不是 {data_dir}（状态文件被拷贝？）")
    if not (data_dir / local_instance.SENTINEL_NAME).is_file():
        problems.append(f"缺少哨兵 {local_instance.SENTINEL_NAME}")
    if not isinstance(sidecar, dict) or (
        sidecar.get("data_dir"),
        sidecar.get("pid"),
        sidecar.get("created_at"),
    ) != (str(data_dir), state.get("pid"), state.get("created_at")):
        problems.append(f"{SIDECAR} 与 instance.json 不是同一实例")
    return state, sidecar, problems


def doctor(args: argparse.Namespace) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any) -> bool:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return bool(ok)

    def report(aborted: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {"ok": not aborted and all(c["ok"] for c in checks), "checks": checks}
        if aborted:
            result["aborted_before_http"] = True
        return result

    data_dir = args.data_dir.expanduser().resolve()
    try:
        state, sidecar, problems = load_owned(data_dir)
    except (OSError, ValueError) as exc:
        check("state", False, f"缺少实例状态或 {SIDECAR}（不是 verify-arcreel launch 启动的实例？）：{exc}")
        return report(aborted=True)

    guards = [
        check("state", not problems, problems or str(data_dir)),
        check(
            "repo_root",
            sidecar.get("repo_root") == str(ROOT),
            {"launched_from": sidecar.get("repo_root"), "current": str(ROOT)},
        ),
    ]
    host = str(state.get("host") or "")
    port = int(state.get("port") or 0)
    base_url = str(state.get("base_url") or "")
    try:
        loopback = ipaddress.IPv4Address(host).is_loopback
    except ValueError:
        loopback = False
    guards.append(
        check(
            "endpoint_local",
            loopback and base_url == f"http://{host}:{port}",
            {"base_url": base_url, "host": host, "port": port},
        )
    )
    process = local_instance.owned_process(state) if all(guards) else None
    guards.append(
        check("process_alive", process is not None, {"pid": state.get("pid"), "created_at": state.get("created_at")})
    )
    if not all(guards) or process is None:
        return report(aborted=True)

    owner_tree = {process.pid, *(child.pid for child in process.children(recursive=True))}
    listeners = listening_pids(port)
    guards.append(
        check("port_owner", bool(listeners) and listeners <= owner_tree, {"port": port, "listeners": sorted(listeners)})
    )

    env = process.environ()
    instance_data = Path(env.get("ARCREEL_DATA_DIR", "")).resolve()
    real_roots = real_data_roots()
    isolated = (
        instance_data == data_dir / "data"
        and (data_dir / local_instance.SENTINEL_NAME).is_file()
        and "DATABASE_URL" not in env
        and not any(instance_data == r or instance_data.is_relative_to(r) for r in real_roots)
    )
    guards.append(
        check(
            "data_isolation",
            isolated,
            {
                "ARCREEL_DATA_DIR": str(instance_data),
                "sentinel": local_instance.SENTINEL_NAME,
                "DATABASE_URL": "DATABASE_URL" in env,
            },
        )
    )
    if not all(guards):
        return report(aborted=True)

    status, health = http(f"{base_url}/health")
    head = git("rev-parse", "HEAD")
    commit = health.get("commit") if isinstance(health, dict) else None
    check(
        "health_commit",
        status == 200 and commit == sidecar["build_commit"] == head,
        {"status": status, "health_commit": commit, "launched_from": sidecar["build_commit"], "repo_head": head},
    )
    unchanged = source_fingerprint() == sidecar["source_fingerprint"]
    check("source_unchanged", unchanged, "源码自启动后未变" if unchanged else "启动后源码有改动，重新 launch")

    revision = db_revision(instance_data / "arcreel.db")
    expected_head = alembic_head()
    check("db_migrations", revision == expected_head, {"db": revision, "head": expected_head})

    status, auth = http(f"{base_url}/api/v1/auth/status")
    enabled = auth.get("enabled") if isinstance(auth, dict) else None
    auth_ok = status == 200 and enabled == bool(state["auth_enabled"])
    verify_status, _ = http(f"{base_url}/api/v1/auth/verify")
    detail: dict[str, Any] = {"enabled": enabled, "expected": state["auth_enabled"], "anonymous_verify": verify_status}
    if enabled:
        auth_ok = auth_ok and verify_status == 401
        form = urllib.parse.urlencode({"username": state["username"], "password": args.password}).encode("utf-8")
        token_status, token = http(f"{base_url}/api/v1/auth/token", data=form)
        access = token.get("access_token") if isinstance(token, dict) else None
        login_status, _ = http(f"{base_url}/api/v1/auth/verify", headers={"Authorization": f"Bearer {access}"})
        auth_ok = auth_ok and token_status == 200 and login_status == 200
        detail |= {"login": token_status, "token_verify": login_status}
    else:
        auth_ok = auth_ok and verify_status == 200
    check("auth_state", auth_ok, detail)

    status, page = http(f"{base_url}/app/projects")
    dist = ROOT / local_instance.FRONTEND_DIST_INDEX
    entry = re.search(r'src="(/assets/index-[^"]+\.js)"', dist.read_text(encoding="utf-8")) if dist.is_file() else None
    served = isinstance(page, str) and entry is not None and entry.group(1) in page
    launched_build = sidecar.get("frontend_build")
    stamp = read_stamp()
    provenance = stamp_problems(stamp)
    if stamp != launched_build:
        provenance.append("构建戳在 launch 后被替换（dist 被重建）")
    check(
        "frontend_served",
        status == 200 and served and not provenance,
        {
            "status": status,
            "entry": entry and entry.group(1),
            "provenance": provenance or "dist 与 launch 时的构建戳一致",
        },
    )
    return report()


def stop(args: argparse.Namespace) -> dict[str, Any]:
    data_dir = args.data_dir.expanduser().resolve()
    state, _, problems = load_owned(data_dir)
    if problems:
        raise RuntimeError("拒绝停止：" + "；".join(problems))
    survivors = terminate_tree(state)
    if survivors:
        raise RuntimeError(f"实例进程树未退出：{survivors}")
    result = local_instance.stop_instance(data_dir=data_dir, keep_data_dir=True)
    if not args.keep_data_dir:
        local_instance.cleanup_data_dir(data_dir)
    result["orphans"] = survivors
    result["data_dir_removed"] = not data_dir.exists()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("launch", help="构建前端并写构建戳、在新的临时数据根上启动实例，确认 /health 与迁移就绪")
    start.add_argument("--port", type=int, help="监听端口；省略时自动分配")
    start.add_argument("--auth", action="store_true", help="开启登录认证（用户名 admin）")
    start.add_argument("--password", default=DEFAULT_PASSWORD, help=f"认证密码（默认 {DEFAULT_PASSWORD}）")
    start.add_argument("--skip-build", action="store_true", help="复用构建戳与当前前端输入一致的 frontend/dist")
    start.add_argument("--wait-timeout", type=float, default=local_instance.DEFAULT_WAIT_TIMEOUT)
    check = sub.add_parser(
        "doctor", help="体检：先本地核对身份、端口归属与隔离，通过后才检查 /health、迁移、认证态与前端"
    )
    check.add_argument("--data-dir", type=Path, required=True)
    check.add_argument("--password", default=DEFAULT_PASSWORD, help="认证实例的登录密码")
    halt = sub.add_parser("stop", help="核对实例身份后终止进程树、确认端口释放，并回收数据根")
    halt.add_argument("--data-dir", type=Path, required=True)
    halt.add_argument("--keep-data-dir", action="store_true", help="保留数据根与后端日志供排障")
    args = parser.parse_args(argv)
    try:
        result = {"launch": launch, "doctor": doctor, "stop": stop}[args.command](args)
    except (FileNotFoundError, RuntimeError, TimeoutError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"[verify-arcreel] {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
