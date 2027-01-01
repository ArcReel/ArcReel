#!/usr/bin/env python3
"""ArcReel 隔离验证实例只读健康检查（Doctor）。

用法:
    uv run python .agents/skills/verify-arcreel/scripts/doctor.py --data-dir <DATA_DIR>
    uv run python .agents/skills/verify-arcreel/scripts/doctor.py --state-file <STATE_FILE>

不修改数据库、不写登录日志；全部检查通过返回 0，任一检查失败返回 1。
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import psutil

from scripts.local_instance import instance_status, owned_process

FRONTEND_INPUTS = (
    "frontend/src",
    "frontend/public",
    "frontend/index.html",
    "frontend/package.json",
    "frontend/pnpm-lock.yaml",
    "frontend/vite.config.*",
    "frontend/tsconfig.json",
)
SCRIPT_SRC_RE = re.compile(r'<script[^>]+src="(/assets/[^"]+\.js)"')


def git_head_short(root: Path) -> str | None:
    git = shutil.which("git")
    if not git:
        return None
    completed = subprocess.run(
        (git, "rev-parse", "--short", "HEAD"),
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return completed.stdout.strip() if completed.returncode == 0 else None


def check_dist_fresh(root: Path) -> dict[str, Any]:
    dist_index = root / "frontend/dist/index.html"
    if not dist_index.is_file():
        return {"ok": False, "reason": "missing frontend/dist/index.html"}
    dist_mtime = dist_index.stat().st_mtime
    newest_mtime = 0.0
    newest_path: str | None = None
    for candidate in (path for pattern in FRONTEND_INPUTS for path in root.glob(pattern)):
        paths = [candidate] if candidate.is_file() else [p for p in candidate.rglob("*") if p.is_file()]
        for item in paths:
            mtime = item.stat().st_mtime
            if mtime > newest_mtime:
                newest_mtime = mtime
                newest_path = str(item.relative_to(root))
    if newest_mtime > dist_mtime:
        return {
            "ok": False,
            "reason": "frontend/dist is older than source",
            "newest_source": newest_path,
            "dist_mtime": round(dist_mtime, 3),
            "newest_source_mtime": round(newest_mtime, 3),
        }
    return {"ok": True, "dist_mtime": round(dist_mtime, 3)}


def http_get(url: str, timeout: float = 3.0) -> tuple[int | None, str, str, str | None]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            content_type = str(resp.headers.get("Content-Type", ""))
            body = resp.read().decode("utf-8", errors="replace")
            return status, content_type, body, None
    except urllib.error.HTTPError as exc:
        return int(exc.code), "", "", str(exc)
    except OSError as exc:
        return None, "", "", str(exc)


def check_spa_served(base_url: str) -> dict[str, Any]:
    status, content_type, html, err = http_get(f"{base_url}/")
    if status != 200 or not html:
        return {"ok": False, "status": status, "error": err or "empty root html"}
    if "html" not in content_type.lower():
        return {"ok": False, "status": status, "content_type": content_type, "reason": "root response is not HTML"}
    match = SCRIPT_SRC_RE.search(html)
    if not match:
        return {"ok": False, "reason": "root html missing Vite /assets/*.js entry"}
    asset_path = match.group(1)
    asset_status, asset_type, asset_body, asset_err = http_get(f"{base_url}{asset_path}")
    if asset_status != 200 or not asset_body:
        return {"ok": False, "asset": asset_path, "status": asset_status, "error": asset_err or "empty js bundle"}
    if "javascript" not in asset_type.lower() and "ecmascript" not in asset_type.lower():
        return {"ok": False, "asset": asset_path, "content_type": asset_type, "reason": "bundle is not JavaScript"}
    return {"ok": True, "asset": asset_path}


def check_auth_status(base_url: str, expected_enabled: bool) -> dict[str, Any]:
    status, _, body, err = http_get(f"{base_url}/api/v1/auth/status")
    if status != 200:
        return {"ok": False, "status": status, "error": err}
    try:
        payload = json.loads(body)
    except ValueError as exc:
        return {"ok": False, "error": f"invalid json: {exc}"}
    if not isinstance(payload, dict) or not isinstance(payload.get("enabled"), bool):
        return {"ok": False, "error": "expected an object with a boolean enabled field"}
    actual = payload["enabled"]
    return {
        "ok": actual == expected_enabled,
        "expected_enabled": expected_enabled,
        "actual_enabled": actual,
    }


def check_worktree_matches(status: dict[str, Any], repo_root: Path) -> dict[str, Any]:
    proc = owned_process(status)
    if proc is None:
        return {"ok": False, "reason": "instance process not running"}
    try:
        proc_cwd = Path(proc.cwd()).resolve()
    except (OSError, psutil.Error) as exc:
        return {"ok": False, "error": str(exc)}
    expected = repo_root.resolve()
    return {
        "ok": proc_cwd == expected,
        "expected_root": str(expected),
        "process_cwd": str(proc_cwd),
    }


def run_doctor(
    repo_root: Path,
    *,
    data_dir: Path | None,
    state_file: Path | None,
) -> tuple[bool, dict[str, Any]]:
    status = instance_status(data_dir=data_dir, state_file=state_file)
    base_url = status["base_url"]

    worktree = check_worktree_matches(status, repo_root)
    checks: dict[str, dict[str, Any]] = {
        "process_alive": {"ok": bool(status["process_alive"]), "pid": status["pid"]},
        "worktree_matches": worktree,
        "port_listening": {"ok": not bool(status["port_free"]), "host": status["host"], "port": status["port"]},
        "health_ok": {"ok": bool(status["healthy"])},
        "dist_fresh": (
            check_dist_fresh(repo_root)
            if worktree["ok"]
            else {"ok": False, "reason": "skipped because running instance belongs to a different worktree"}
        ),
    }

    if checks["process_alive"]["ok"] and checks["health_ok"]["ok"]:
        checks["spa_served"] = check_spa_served(base_url)
        checks["auth_status_matches"] = check_auth_status(base_url, status["auth_enabled"])
    else:
        checks["spa_served"] = {"ok": False, "reason": "skipped because instance is not healthy"}
        checks["auth_status_matches"] = {"ok": False, "reason": "skipped because instance is not healthy"}

    all_ok = all(item["ok"] for item in checks.values())
    report = {
        "ok": all_ok,
        "repo_root": str(repo_root),
        "head_commit": git_head_short(repo_root),
        "base_url": base_url,
        "data_dir": status["data_dir"],
        "log_file": status["log_file"],
        "checks": checks,
    }
    return all_ok, report


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="只读检查 ArcReel 本地隔离验证实例是否可驱动")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="待检查的仓库根目录（默认自动定位）")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--data-dir", type=Path, help="local_instance.py start 输出的 data_dir")
    target.add_argument("--state-file", type=Path, help="local_instance.py start 输出的 state_file")
    args = parser.parse_args(argv)
    try:
        ok, report = run_doctor(
            args.repo_root.expanduser().resolve(), data_dir=args.data_dir, state_file=args.state_file
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
