#!/usr/bin/env python3
"""verify-arcreel 的 Launch / Doctor / Stop：在隔离数据根上拉起、体检与回收本地 ArcReel 实例。

    uv run python .agents/skills/verify-arcreel/scripts/instance.py launch [--auth] [--skip-build]
    uv run python .agents/skills/verify-arcreel/scripts/instance.py doctor --data-dir <DATA_DIR>
    uv run python .agents/skills/verify-arcreel/scripts/instance.py stop --data-dir <DATA_DIR>

launch 复用 scripts/local_instance.py，并把当前 HEAD 注入 ARCREEL_BUILD_COMMIT，使 /health 报告实例的构建 commit。
doctor 只读；任一检查失败时退出码为 1。
"""

import argparse
import hashlib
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
from pathlib import Path
from typing import Any

import psutil

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT))

from scripts import local_instance

SIDECAR = "verify-arcreel.json"
SOURCE_PATHS = ("frontend/src", "frontend/index.html", "server", "lib", "alembic")
DEFAULT_PASSWORD = "arcreel-local-verify"


def git(*args: str) -> str:
    executable = shutil.which("git")
    if executable is None:
        raise RuntimeError("PATH 中找不到 git")
    return subprocess.run(
        (executable, *args), cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True
    ).stdout.strip()


def source_fingerprint() -> str:
    tracked = git("diff", "HEAD", "--", *SOURCE_PATHS)
    untracked = git("ls-files", "--others", "--exclude-standard", "--", *SOURCE_PATHS)
    digest = hashlib.sha256(tracked.encode("utf-8"))
    for name in sorted(untracked.splitlines()):
        digest.update(name.encode("utf-8"))
        digest.update((ROOT / name).read_bytes())
    return digest.hexdigest()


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


def launch(args: argparse.Namespace) -> dict[str, Any]:
    commit = git("rev-parse", "HEAD")

    def popen(command: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        kwargs["env"] = {**kwargs["env"], "ARCREEL_BUILD_COMMIT": commit}
        return subprocess.Popen(command, **kwargs)

    state = local_instance.start_instance(
        port=args.port,
        auth_enabled=args.auth,
        password=args.password,
        skip_build=args.skip_build,
        wait_timeout=args.wait_timeout,
        popen=popen,
    )
    data_dir = Path(state["data_dir"])
    sidecar = {
        "build_commit": commit,
        "source_fingerprint": source_fingerprint(),
        "frontend_dist_mtime": (ROOT / local_instance.FRONTEND_DIST_INDEX).stat().st_mtime,
        "repo_root": str(ROOT),
    }
    (data_dir / SIDECAR).write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")
    revision = db_revision(data_dir / "data" / "arcreel.db")
    head = alembic_head()
    if revision != head:
        local_instance.stop_instance(data_dir=data_dir)
        raise RuntimeError(f"数据库迁移未就绪：alembic_version={revision}，head={head}")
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


def doctor(args: argparse.Namespace) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any) -> bool:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        return bool(ok)

    def report() -> dict[str, Any]:
        return {"ok": all(c["ok"] for c in checks), "checks": checks}

    data_dir = args.data_dir.expanduser().resolve()
    try:
        _, state = local_instance.load_instance_state(data_dir)
        sidecar = json.loads((data_dir / SIDECAR).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        check("state", False, f"缺少实例状态或 {SIDECAR}（不是 verify-arcreel launch 启动的实例？）：{exc}")
        return report()
    check("state", True, str(data_dir))
    base_url = state["base_url"]
    port = int(state["port"])
    process = local_instance.owned_process(state)
    if not check("process_alive", process is not None, {"pid": state["pid"], "created_at": state["created_at"]}):
        return report()
    assert process is not None

    owner_tree = {process.pid, *(child.pid for child in process.children(recursive=True))}
    listeners = listening_pids(port)
    check("port_owner", bool(listeners) and listeners <= owner_tree, {"port": port, "listeners": sorted(listeners)})

    status, health = http(f"{base_url}/health")
    head = git("rev-parse", "HEAD")
    commit = health.get("commit") if isinstance(health, dict) else None
    check(
        "health_commit",
        status == 200 and commit == sidecar["build_commit"] == head,
        {"status": status, "health_commit": commit, "launched_from": sidecar["build_commit"], "repo_head": head},
    )
    check(
        "source_unchanged",
        source_fingerprint() == sidecar["source_fingerprint"],
        "源码自启动后未变"
        if source_fingerprint() == sidecar["source_fingerprint"]
        else "启动后源码有改动，重新 launch",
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
    check(
        "data_isolation",
        isolated,
        {
            "ARCREEL_DATA_DIR": str(instance_data),
            "sentinel": local_instance.SENTINEL_NAME,
            "DATABASE_URL": "DATABASE_URL" in env,
        },
    )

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
    entry = re.search(r'src="(/assets/index-[^"]+\.js)"', dist.read_text(encoding="utf-8"))
    rebuilt = dist.stat().st_mtime != sidecar["frontend_dist_mtime"]
    served = isinstance(page, str) and entry is not None and entry.group(1) in page
    check(
        "frontend_served",
        status == 200 and served and not rebuilt,
        {"status": status, "entry": entry and entry.group(1), "dist_rebuilt_since_launch": rebuilt},
    )
    return report()


def stop(args: argparse.Namespace) -> dict[str, Any]:
    data_dir = args.data_dir.expanduser().resolve()
    _, state = local_instance.load_instance_state(data_dir)
    process = local_instance.owned_process(state)
    tree = [process, *process.children(recursive=True)] if process else []
    result = local_instance.stop_instance(data_dir=data_dir, keep_data_dir=args.keep_data_dir)
    _, alive = psutil.wait_procs(tree, timeout=5)
    result["orphans"] = [p.pid for p in alive]
    if alive:
        raise RuntimeError(f"实例子进程未退出：{result['orphans']}")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("launch", help="构建前端、在新的临时数据根上启动实例，确认 /health 与迁移就绪")
    start.add_argument("--port", type=int, help="监听端口；省略时自动分配")
    start.add_argument("--auth", action="store_true", help="开启登录认证（用户名 admin）")
    start.add_argument("--password", default=DEFAULT_PASSWORD, help=f"认证密码（默认 {DEFAULT_PASSWORD}）")
    start.add_argument("--skip-build", action="store_true", help="复用现有 frontend/dist")
    start.add_argument("--wait-timeout", type=float, default=local_instance.DEFAULT_WAIT_TIMEOUT)
    check = sub.add_parser("doctor", help="只读体检：进程、端口归属、/health commit、隔离哨兵、迁移、认证态")
    check.add_argument("--data-dir", type=Path, required=True)
    check.add_argument("--password", default=DEFAULT_PASSWORD, help="认证实例的登录密码")
    halt = sub.add_parser("stop", help="停止实例、确认端口释放与子进程退出，并回收数据根")
    halt.add_argument("--data-dir", type=Path, required=True)
    halt.add_argument("--keep-data-dir", action="store_true", help="保留数据根与后端日志供排障")
    args = parser.parse_args(argv)
    try:
        result = {"launch": launch, "doctor": doctor, "stop": stop}[args.command](args)
    except (FileNotFoundError, RuntimeError, TimeoutError, ValueError) as exc:
        print(f"[verify-arcreel] {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
