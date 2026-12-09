"""GET /api/v1/system/logs/download 行为测试。"""

import io
import zipfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient

from lib.infra.app_data_dir import bind_app_data_dir
from server.routers.system import system as system_router
from tests.auth_deps import AUTH_DEPENDENCIES


def _make_logs_app() -> FastAPI:
    app = FastAPI()
    app.include_router(system_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app


@pytest.fixture
def auth_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_ENABLED", "false")


@pytest.fixture
async def logs_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, auth_disabled: None):
    data_dir = tmp_path / "data"
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True)
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_dir))
    with bind_app_data_dir(data_dir):
        transport = ASGITransport(app=_make_logs_app())
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, log_dir


async def test_download_zip_includes_diagnostics_and_log_files(logs_client) -> None:
    client, log_dir = logs_client
    (log_dir / "arcreel.log").write_text("active log\n", encoding="utf-8")
    (log_dir / "arcreel.log.2026-05-15").write_text("archived log\n", encoding="utf-8")

    res = await client.get("/api/v1/system/logs/download")

    assert res.status_code == 200
    assert res.headers["content-type"] == "application/zip"
    assert "attachment" in res.headers.get("content-disposition", "")
    with zipfile.ZipFile(io.BytesIO(res.content)) as z:
        names = z.namelist()
        assert "diagnostics.txt" in names
        assert "App version" in z.read("diagnostics.txt").decode("utf-8")
        assert any(n.endswith("arcreel.log") for n in names)
        assert any(n.endswith("arcreel.log.2026-05-15") for n in names)


async def test_empty_and_missing_logs_dir_still_return_diagnostics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, auth_disabled: None
) -> None:
    data_dir = tmp_path / "data"
    assert not (data_dir / "logs").exists()
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_dir))
    with bind_app_data_dir(data_dir):
        transport = ASGITransport(app=_make_logs_app())
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            missing_res = await client.get("/api/v1/system/logs/download")
            (data_dir / "logs").mkdir(parents=True)
            empty_res = await client.get("/api/v1/system/logs/download")

    for res in (missing_res, empty_res):
        assert res.status_code == 200
        with zipfile.ZipFile(io.BytesIO(res.content)) as z:
            assert z.namelist() == ["diagnostics.txt"]


async def test_oversized_file_skipped(logs_client) -> None:
    client, log_dir = logs_client
    big = log_dir / "arcreel.log.2026-05-10"
    with big.open("wb") as f:
        f.seek(101 * 1024 * 1024 - 1)
        f.write(b"\0")

    res = await client.get("/api/v1/system/logs/download")
    with zipfile.ZipFile(io.BytesIO(res.content)) as z:
        diag = z.read("diagnostics.txt").decode("utf-8")
        assert "skipped: too large" in diag
        assert big.name in diag
        assert big.name not in z.namelist()


async def test_download_requires_auth(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_USERNAME", "admin")
    monkeypatch.setenv("AUTH_PASSWORD", "hunter2")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "test-secret-32-chars-long-xxxxx")
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(data_dir))
    with bind_app_data_dir(data_dir):
        transport = ASGITransport(app=_make_logs_app())
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/v1/system/logs/download")
            assert res.status_code == 401
