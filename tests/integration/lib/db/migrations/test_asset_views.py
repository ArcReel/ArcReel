import sqlite3
from contextlib import closing

import pytest

from alembic import command


@pytest.mark.uses_db
def test_library_views_upgrade_downgrade_and_reupgrade(alembic_at, migration_revisions):
    revision, parent = migration_revisions("*_asset_views.py")
    cfg, path = alembic_at(parent)
    for index in range(2):
        command.upgrade(cfg, revision)
        with closing(sqlite3.connect(path)) as db:
            insert = (
                "INSERT INTO asset_views(id,asset_id,derivative_name,slot,image_path) VALUES(?, 'a', ?, 'side','a.png')"
            )
            db.execute(
                "INSERT INTO assets(id,type,name,description,voice_style,created_at,updated_at) VALUES('a','character','A','','',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
            )
            db.execute(insert, ("one", ""))
            db.execute(insert, ("two", "closeup"))
            with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
                db.execute(insert, ("three", ""))
            db.rollback()
        if index == 0:
            command.downgrade(cfg, parent)
            with closing(sqlite3.connect(path)) as db:
                assert not db.execute("PRAGMA table_info(asset_views)").fetchall()
