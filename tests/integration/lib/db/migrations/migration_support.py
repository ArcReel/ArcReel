"""迁移集成测试的独立数据库与 Alembic CLI。"""

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

_PROJECT_ROOT = Path(__file__).resolve().parents[5]


@asynccontextmanager
async def isolated_database(
    sqlite_path: Path, *, prefix: str, drop_if_exists: bool = False
) -> AsyncGenerator[tuple[str, AsyncEngine]]:
    configured = os.environ.get("DATABASE_URL", "").strip()
    admin = None
    db_name = f"{prefix}{uuid.uuid4().hex[:12]}"
    if configured.startswith("postgresql+asyncpg://"):
        admin = create_async_engine(configured, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{db_name}"'))
        url = make_url(configured).set(database=db_name).render_as_string(hide_password=False)
    else:
        url = f"sqlite+aiosqlite:///{sqlite_path}"

    try:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            yield url, engine
        finally:
            await engine.dispose()
    finally:
        if admin is not None:
            clause = "IF EXISTS " if drop_if_exists else ""
            try:
                async with admin.connect() as conn:
                    await conn.execute(text(f'DROP DATABASE {clause}"{db_name}" WITH (FORCE)'))
            finally:
                await admin.dispose()


def run_alembic_cli(
    database_url: str | None,
    *args: str,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if database_url is None:
        env.pop("DATABASE_URL", None)
    else:
        env["DATABASE_URL"] = database_url
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "alembic.ini", *args],
        cwd=_PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


def check_alembic_cli(database_url: str, *args: str) -> None:
    result = run_alembic_cli(database_url, *args)
    assert result.returncode == 0, (
        f"alembic {' '.join(args)} failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
