import sqlalchemy as sa

from alembic import command
from tests.integration.lib.db.migrations.schema_parity import assert_strict_orm_parity


def test_market_submission_round_trip(alembic_at, migration_revisions):
    revision, parent = migration_revisions("*_market_submission_kinds.py")
    cfg, path = alembic_at(parent)
    engine = sa.create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.exec_driver_sql("""INSERT INTO custom_endpoint
            (id, definition, kind, schema_version, media_type, display_name, created_at, updated_at)
            VALUES (42, '{}', 'http', '1', 'image', 'Example', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP),
                   (43, '{}', 'http', '1', 'image', 'Older', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""")
        conn.exec_driver_sql("""INSERT INTO market_submission
            (custom_endpoint_id, slug, type, token, status, pr_url, submitted_at)
            VALUES (42, 'demo', 'endpoint', 'abc', 'open', 'url', CURRENT_TIMESTAMP),
                   (43, 'demo', 'endpoint', 'abc', 'open', 'url', '2020-01-01')""")
    command.upgrade(cfg, revision)
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT entry_type, title, token FROM market_submission").one() == (
            "endpoint",
            "Example",
            "abc",
        )
        conn.exec_driver_sql("""INSERT INTO market_submission
            (entry_type, slug, type, token, status, pr_url, submitted_at)
            VALUES ('skill', 'demo', 'skill', 'abc', 'open', 'url', CURRENT_TIMESTAMP)""")
    command.downgrade(cfg, parent)
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT custom_endpoint_id, token FROM market_submission").all() == [(42, "abc")]
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        assert_strict_orm_parity(conn)
    engine.dispose()
