"""Alembic 迁移测试：external_image_leases（升级建表建索引、降级删除）。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config

from alembic import command


def _inspect_schema(db_path: Path) -> tuple[set[str], set[str]]:
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        insp = sa.inspect(engine)
        tables = set(insp.get_table_names())
        indexes = (
            {str(idx["name"]) for idx in insp.get_indexes("external_image_lease") if idx.get("name")}
            if "external_image_lease" in tables
            else set()
        )
        return tables, indexes
    finally:
        engine.dispose()


def test_external_image_lease_migration_upgrade_and_downgrade(
    alembic_cfg: tuple[Config, Path],
    migration_revisions: Callable[[str], tuple[str, str]],
):
    cfg, db_path = alembic_cfg
    revision, parent = migration_revisions("*_external_image_leases.py")

    command.upgrade(cfg, parent)
    tables, _ = _inspect_schema(db_path)
    assert "external_image_lease" not in tables

    command.upgrade(cfg, revision)
    tables, indexes = _inspect_schema(db_path)
    assert "external_image_lease" in tables
    assert {
        "uq_external_image_lease_lease_id",
        "ix_external_image_lease_holder_key",
        "ix_external_image_lease_state_next",
        "ix_external_image_lease_connection",
        "ix_external_image_lease_relay_object",
    }.issubset(indexes)

    command.downgrade(cfg, parent)
    tables, _ = _inspect_schema(db_path)
    assert "external_image_lease" not in tables

    command.upgrade(cfg, revision)
    tables, _ = _inspect_schema(db_path)
    assert "external_image_lease" in tables
