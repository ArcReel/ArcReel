"""Alembic 迁移：custom_provider_model.capability_overrides 的 upgrade / downgrade。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config

from alembic import command


@pytest.fixture
def revisions() -> tuple[str, str]:
    """读出加列迁移的 (revision, down_revision)。"""
    repo_root = Path(__file__).resolve().parents[5]
    versions_dir = repo_root / "alembic" / "versions"
    matches = list(versions_dir.glob("*_add_capability_overrides_to_custom_.py"))
    assert len(matches) == 1, f"找到 {len(matches)} 个加列迁移文件，期望 1"
    text = matches[0].read_text(encoding="utf-8")
    revision: str | None = None
    down_revision: str | None = None
    for line in text.splitlines():
        if line.startswith("revision: str ="):
            revision = line.split("=")[1].strip().strip('"').strip("'")
        elif line.startswith("down_revision:"):
            down_revision = line.split("=")[1].strip().strip('"').strip("'")
    if not revision or not down_revision:
        raise RuntimeError("未在迁移文件中找到 revision / down_revision")
    return revision, down_revision


_COL = "capability_overrides"

_INSERT_MODEL = (
    "INSERT INTO custom_provider_model "
    "(id, provider_id, model_id, display_name, endpoint, is_default, is_enabled, created_at, updated_at) "
    "VALUES (1, 1, 'sora-2', 'Sora', 'openai-video', 0, 1, "
    "'2026-07-25 00:00:00', '2026-07-25 00:00:00')"
)

_INSERT_PROVIDER = (
    "INSERT INTO custom_provider "
    "(id, display_name, discovery_format, base_url, api_key, created_at, updated_at) "
    "VALUES (1, 'P', 'openai', 'https://x', 'k', '2026-07-25 00:00:00', '2026-07-25 00:00:00')"
)


def _columns(engine: sa.Engine) -> set[str]:
    with engine.begin() as conn:
        rows = conn.execute(sa.text("PRAGMA table_info(custom_provider_model)")).fetchall()
    return {r[1] for r in rows}


def test_upgrade_adds_column_existing_row_null(
    alembic_at: Callable[[str], tuple[Config, Path]], revisions: tuple[str, str]
):
    """升到加列前插一行，升级后该列存在且存量行为 NULL —— 即全部跟随系统判定。"""
    revision_id, parent_id = revisions
    cfg, db_path = alembic_at(parent_id)

    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        assert _COL not in _columns(engine), "加列前不应存在覆盖列"
        with engine.begin() as conn:
            conn.execute(sa.text(_INSERT_PROVIDER))
            conn.execute(sa.text(_INSERT_MODEL))

        command.upgrade(cfg, revision_id)

        assert _COL in _columns(engine)
        with engine.begin() as conn:
            value = conn.execute(sa.text(f"SELECT {_COL} FROM custom_provider_model WHERE id = 1")).scalar_one()
        assert value is None
    finally:
        engine.dispose()


def test_upgraded_column_round_trips_sparse_dict(
    alembic_at: Callable[[str], tuple[Config, Path]], revisions: tuple[str, str]
):
    """稀疏覆盖字典可写入并原样读回（JSON 列，键集不受 schema 约束）。"""
    revision_id, parent_id = revisions
    cfg, db_path = alembic_at(parent_id)
    command.upgrade(cfg, revision_id)

    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(_INSERT_PROVIDER))
            conn.execute(sa.text(_INSERT_MODEL))
            conn.execute(
                sa.text(f"UPDATE custom_provider_model SET {_COL} = :v WHERE id = 1"),
                {"v": json.dumps({"last_frame": True})},
            )
            raw = conn.execute(sa.text(f"SELECT {_COL} FROM custom_provider_model WHERE id = 1")).scalar_one()
        assert json.loads(raw) == {"last_frame": True}
    finally:
        engine.dispose()


def test_downgrade_drops_column(alembic_at: Callable[[str], tuple[Config, Path]], revisions: tuple[str, str]):
    """downgrade 回退后该列消失，同行其余数据保留。"""
    revision_id, parent_id = revisions
    cfg, db_path = alembic_at(revision_id)

    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(sa.text(_INSERT_PROVIDER))
            conn.execute(sa.text(_INSERT_MODEL))

        command.downgrade(cfg, parent_id)

        assert _COL not in _columns(engine)
        with engine.begin() as conn:
            model_id = conn.execute(sa.text("SELECT model_id FROM custom_provider_model WHERE id = 1")).scalar_one()
        assert model_id == "sora-2"
    finally:
        engine.dispose()
