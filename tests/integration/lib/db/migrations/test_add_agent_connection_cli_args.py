"""Migration round-trip test for adding ``agent_connections.cli_args``."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from alembic import command

pytestmark = pytest.mark.uses_db

_ROOT = Path(__file__).resolve().parents[5]
_PREV_REV = "c3e8f1a4b902"
_THIS_REV = "d4f2a8c7e301"


async def test_add_agent_connection_cli_args_upgrade_and_downgrade(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "mig_cli_args.db"
    url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("DATABASE_URL", url)

    cfg = Config()
    cfg.set_main_option("script_location", str(_ROOT / "alembic"))

    await asyncio.to_thread(command.upgrade, cfg, _PREV_REV)
    await asyncio.to_thread(command.upgrade, cfg, _THIS_REV)

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO agent_connections "
                    "(user_id, engine_kind, auth_mode, billing_mode, engine_override, preset_id, "
                    " display_name, is_active, multiplier, cli_path, cli_args, created_at, updated_at) "
                    "VALUES ('default', 'acp', 'subscription', 'subscription', 0, 'acp-custom', "
                    " 'Local ACP', 0, 1.0, '/usr/local/bin/my-acp', :cli_args, "
                    " '2026-12-07 00:00:00', '2026-12-07 00:00:00')"
                ),
                {"cli_args": json.dumps(["--stdio", "--literal=$HOME"])},
            )
            row = (
                await conn.execute(text("SELECT cli_args FROM agent_connections WHERE display_name = 'Local ACP'"))
            ).one()
            assert json.loads(row[0]) == ["--stdio", "--literal=$HOME"]
    finally:
        await engine.dispose()

    await asyncio.to_thread(command.downgrade, cfg, _PREV_REV)
    await asyncio.to_thread(command.upgrade, cfg, _THIS_REV)

    engine2 = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine2.connect() as conn:
            cols = [row[1] for row in (await conn.execute(text("PRAGMA table_info(agent_connections)"))).all()]
            assert "cli_args" in cols
    finally:
        await engine2.dispose()
