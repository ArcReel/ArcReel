"""diagnostics.collect_diagnostics 行为测试。"""

from pathlib import Path
from urllib.parse import ParseResult

import pytest

import server.services.system.diagnostics as diag_mod
from lib.infra.app_data_dir import bind_app_data_dir


@pytest.fixture(autouse=True)
def host_info(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(diag_mod.platform, "platform", lambda: "test-os")


def test_collect_masks_db_password(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://arcuser:supersecretpassword@db.example.com:5432/arcreel",
    )

    with bind_app_data_dir(tmp_path):
        text = diag_mod.collect_diagnostics()
    db_line = next(line for line in text.splitlines() if line.startswith("Database URL:"))
    # 精确匹配脱敏后的 URL：避免 substring 检查导致 CodeQL 误报 URL sanitization 不完整。
    assert db_line == "Database URL: postgresql+asyncpg://••••:••@db.example.com:5432/arcreel"


def test_collect_masks_db_query_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://host.example.com/arcreel?sslmode=require&password=topsecret&token=abc123",
    )

    with bind_app_data_dir(tmp_path):
        text = diag_mod.collect_diagnostics()
    db_line = next(line for line in text.splitlines() if line.startswith("Database URL:"))
    assert (
        db_line
        == "Database URL: postgresql://host.example.com/arcreel?sslmode=require&password=%E2%80%A2%E2%80%A2&token=%E2%80%A2%E2%80%A2"
    )


def test_collect_swallows_field_errors(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path))

    def boom() -> str:
        raise RuntimeError("simulated failure")

    with bind_app_data_dir(tmp_path):
        text = diag_mod.collect_diagnostics(app_version=boom)
    assert "<unavailable" in text
    assert "Python" in text


def test_collect_preserves_four_slash_sqlite_url_when_masking_query(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:////var/lib/arcreel/arcreel.db?mode=ro&token=secret123")

    real_urlunparse = diag_mod.urlunparse

    def collapsing_urlunparse(components: ParseResult) -> str:
        result = real_urlunparse(components)
        return result.replace("sqlite+aiosqlite:////", "sqlite+aiosqlite://", 1)

    monkeypatch.setattr(diag_mod, "urlunparse", collapsing_urlunparse)

    with bind_app_data_dir(tmp_path / "data"):
        text = diag_mod.collect_diagnostics()
    db_line = next(line for line in text.splitlines() if line.startswith("Database URL:"))

    assert db_line == "Database URL: sqlite+aiosqlite:////var/lib/arcreel/arcreel.db?mode=ro&token=%E2%80%A2%E2%80%A2"


def test_collect_omits_malformed_database_credentials(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("DATABASE_URL", "postgresql://arc:supersecret@host:invalidport/database")
    with bind_app_data_dir(tmp_path), caplog.at_level("DEBUG", logger=diag_mod.__name__):
        text = diag_mod.collect_diagnostics()
    assert "Database URL: <unavailable" in text
    assert "supersecret" not in text
    assert "invalidport" not in caplog.text
