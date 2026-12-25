import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import local_instance


def _seed_frontend_tree(root: Path, *, input_mtime: float, dist_mtime: float | None) -> Path:
    inputs = [
        "frontend/src/pages/Home.tsx",
        "frontend/public/favicon.ico",
        "frontend/index.html",
        "frontend/package.json",
        "frontend/pnpm-lock.yaml",
        "frontend/vite.config.ts",
        "frontend/tsconfig.json",
        "desktop/src/shared/desktop-bridge.ts",
    ]
    for rel in inputs:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
        os.utime(path, (input_mtime, input_mtime))
    index_file = root / local_instance.FRONTEND_DIST_INDEX
    if dist_mtime is not None:
        index_file.parent.mkdir(parents=True, exist_ok=True)
        index_file.write_text("<html></html>\n", encoding="utf-8")
        os.utime(index_file, (dist_mtime, dist_mtime))
    return index_file


def test_isolated_processes_use_utf8_even_with_legacy_parent_encoding() -> None:
    parent = {"PYTHONUTF8": "0", "PYTHONIOENCODING": "gbk", "DATABASE_URL": "private"}
    for env in (local_instance.tool_env(parent), local_instance.build_backend_env(Path("项目"), base_env=parent)):
        assert env["PYTHONUTF8"] == "1"
        assert env["PYTHONIOENCODING"] == "utf-8"
        assert "DATABASE_URL" not in env
    assert local_instance.build_backend_env(Path("项目"), base_env=parent)["ARCREEL_OFFICIAL_SERVICE_URL"] == ""
    mock_env = {**parent, "ARCREEL_OFFICIAL_SERVICE_URL": "http://127.0.0.1:18999"}
    assert (
        local_instance.build_backend_env(Path("项目"), base_env=mock_env)["ARCREEL_OFFICIAL_SERVICE_URL"]
        == "http://127.0.0.1:18999"
    )


def test_status_writes_utf8_to_legacy_pipes(monkeypatch: pytest.MonkeyPatch) -> None:
    output = io.BytesIO()
    out = io.TextIOWrapper(output, encoding="gbk", write_through=True)
    err = io.TextIOWrapper(io.BytesIO(), encoding="gbk", write_through=True)
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    monkeypatch.setattr(local_instance, "instance_status", lambda **kwargs: {"healthy": True, "path": "项目"})
    assert local_instance.main(["status", "--data-dir", "项目"]) == 0
    assert "项目" in output.getvalue().decode("utf-8")
    assert err.encoding == "utf-8"


def test_ensure_frontend_dist_skips_build_when_dist_is_fresh(tmp_path: Path) -> None:
    index_file = _seed_frontend_tree(tmp_path, input_mtime=1_700_000_000, dist_mtime=1_700_000_010)
    calls: list[tuple[str, ...]] = []

    def runner(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    assert local_instance.ensure_frontend_dist(tmp_path, runner=runner) == index_file
    assert calls == []


@pytest.mark.parametrize(
    "stale_rel",
    [
        "frontend/src/pages/Home.tsx",
        "frontend/public/favicon.ico",
        "frontend/vite.config.ts",
        "desktop/src/shared/desktop-bridge.ts",
    ],
)
def test_ensure_frontend_dist_rebuilds_when_input_is_newer_or_equal(tmp_path: Path, stale_rel: str) -> None:
    index_file = _seed_frontend_tree(tmp_path, input_mtime=1_700_000_000, dist_mtime=1_700_000_010)
    stale_path = tmp_path / stale_rel
    os.utime(stale_path, (1_700_000_010, 1_700_000_010))
    calls: list[tuple[str, ...]] = []

    def runner(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    assert local_instance.ensure_frontend_dist(tmp_path, runner=runner) == index_file
    assert len(calls) == 1
    assert calls[0][-2:] == ("vite", "build")


def test_ensure_frontend_dist_builds_when_dist_is_missing(tmp_path: Path) -> None:
    index_file = _seed_frontend_tree(tmp_path, input_mtime=1_700_000_000, dist_mtime=None)
    calls: list[tuple[str, ...]] = []

    def runner(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        index_file.parent.mkdir(parents=True, exist_ok=True)
        index_file.write_text("<html>built</html>\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    assert local_instance.ensure_frontend_dist(tmp_path, runner=runner) == index_file
    assert len(calls) == 1


def test_ensure_frontend_dist_rebuilds_when_force_build_is_true(tmp_path: Path) -> None:
    index_file = _seed_frontend_tree(tmp_path, input_mtime=1_700_000_000, dist_mtime=1_700_000_010)
    calls: list[tuple[str, ...]] = []

    def runner(argv: tuple[str, ...], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    assert local_instance.ensure_frontend_dist(tmp_path, force_build=True, runner=runner) == index_file
    assert len(calls) == 1


def test_start_cli_forwards_force_build_and_rejects_conflicting_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_start(**kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        return {"pid": 1, "healthy": True}

    monkeypatch.setattr(local_instance, "start_instance", fake_start)
    assert local_instance.main(["start", "--force-build"]) == 0
    assert captured["force_build"] is True
    assert captured["skip_build"] is False

    with pytest.raises(SystemExit):
        local_instance.build_parser().parse_args(["start", "--skip-build", "--force-build"])
