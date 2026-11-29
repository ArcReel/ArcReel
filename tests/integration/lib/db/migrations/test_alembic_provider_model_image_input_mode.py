"""Alembic 迁移测试：provider_model_image_input_mode（升级新增可空列、降级回退）。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config

from alembic import command


def _column_map(db_path: Path, table: str) -> dict[str, dict[str, object]]:
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        insp = sa.inspect(engine)
        return {str(col["name"]): dict(col) for col in insp.get_columns(table)}
    finally:
        engine.dispose()


def test_provider_model_image_input_mode_migration_upgrade_and_downgrade(
    alembic_cfg: tuple[Config, Path],
    migration_revisions: Callable[[str], tuple[str, str]],
):
    cfg, db_path = alembic_cfg
    revision, parent = migration_revisions("*_provider_model_image_input_mode.py")

    command.upgrade(cfg, parent)
    assert "image_input_mode" not in _column_map(db_path, "custom_provider_model")
    assert "image_input_mode" not in _column_map(db_path, "builtin_provider_model")

    command.upgrade(cfg, revision)
    custom_cols = _column_map(db_path, "custom_provider_model")
    builtin_cols = _column_map(db_path, "builtin_provider_model")
    assert "image_input_mode" in custom_cols
    assert custom_cols["image_input_mode"]["nullable"] is True
    assert "image_input_mode" in builtin_cols
    assert builtin_cols["image_input_mode"]["nullable"] is True

    command.downgrade(cfg, parent)
    assert "image_input_mode" not in _column_map(db_path, "custom_provider_model")
    assert "image_input_mode" not in _column_map(db_path, "builtin_provider_model")

    command.upgrade(cfg, revision)
    assert "image_input_mode" in _column_map(db_path, "custom_provider_model")
    assert "image_input_mode" in _column_map(db_path, "builtin_provider_model")
