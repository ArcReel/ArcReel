"""Unify direct and provider Agents without rewriting session bindings."""

import json
import re
from contextlib import suppress
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.orm import Session

from alembic import op

revision: str = "ae6a193f0842"
down_revision: str = "c5d8f013a7b2"
branch_labels = None
depends_on = None

_DEFAULTS = ("source_kind", "connection_id", "provider_id", "model", "wire_protocol", "engine_kind", "reasoning_effort")
_COMMON = "id,user_id,display_name,engine_kind,billing_mode,preset_id,model,models,cli_path,cli_args,state_dir,account_ref,account_label,plan_tier,created_at,updated_at"


def _ensure_sqlite_ddl_transaction(bind: sa.Connection) -> None:
    if bind.dialect.name != "sqlite":
        return
    raw = getattr(bind.connection, "dbapi_connection", None)
    inner = getattr(raw, "_connection", None)
    if raw is not None and not getattr(raw, "in_transaction", False) and not getattr(inner, "in_transaction", False):
        bind.exec_driver_sql("BEGIN")


def _create_table(*, unified: bool):
    name = "agents" if unified else "agent_connections"
    flag = "is_default" if unified else "is_active"
    extra = (
        [
            sa.Column("provider_id", sa.String),
            sa.Column("wire_protocol", sa.String),
            sa.Column("reasoning_effort", sa.String),
            sa.CheckConstraint(
                "(source_kind = 'provider' AND provider_id IS NOT NULL) OR (source_kind != 'provider' AND provider_id IS NULL)",
                name="ck_agents_provider_source_invariant",
            ),
            sa.CheckConstraint("source_kind IN ('provider', 'oauth', 'local_acp')", name="ck_agents_source_kind"),
        ]
        if unified
        else []
    )
    table = op.create_table(
        name,
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.String, nullable=False, server_default="default"),
        sa.Column("display_name", sa.String, nullable=False),
        sa.Column("source_kind" if unified else "auth_mode", sa.String, nullable=False, server_default="oauth"),
        sa.Column("engine_kind", sa.String, nullable=False, server_default="claude_code"),
        sa.Column("billing_mode", sa.String, nullable=False, server_default="subscription"),
        *(sa.Column(key, sa.String) for key in ("preset_id", "model", "account_ref", "account_label", "plan_tier")),
        sa.Column("models", sa.JSON(none_as_null=True)),
        sa.Column("cli_args", sa.JSON(none_as_null=True)),
        sa.Column("cli_path", sa.Text),
        sa.Column("state_dir", sa.Text),
        sa.Column(flag, sa.Boolean, nullable=False, server_default=sa.false()),
        *(sa.Column(key, sa.DateTime(timezone=True), nullable=False) for key in ("created_at", "updated_at")),
        *extra,
        sqlite_autoincrement=True,
    )
    op.create_index("ix_agents_user_id" if unified else "ix_agent_connection_user", name, ["user_id"])
    op.create_index(
        "uq_agents_one_default_per_user" if unified else "uq_agent_connection_one_active_per_user",
        name,
        ["user_id"],
        unique=True,
        sqlite_where=sa.text(f"{flag} = 1"),
        postgresql_where=sa.text(flag),
    )
    return table


def _reserve_ids(bind, old, new):
    sqlite = bind.dialect.name == "sqlite"
    sequence = (
        bind.scalar(
            sa.text(
                "SELECT seq FROM sqlite_sequence WHERE name=:name"
                if sqlite
                else "SELECT pg_sequence_last_value(pg_get_serial_sequence(:name, 'id')::regclass)"
            ),
            {"name": old},
        )
        or 0
    )
    highest = bind.scalar(sa.text(f"SELECT MAX(id) FROM {old}")) or 0
    for tag in bind.scalars(sa.text("SELECT DISTINCT provider FROM api_calls WHERE provider LIKE 'agent-%'")):
        if re.fullmatch(r"agent-[0-9]+", tag):
            highest = max(highest, int(tag[6:]))
    floor = max(sequence, highest)
    if sqlite:
        bind.execute(sa.text("DELETE FROM sqlite_sequence WHERE name=:name"), {"name": new})
        bind.execute(
            sa.text("INSERT INTO sqlite_sequence(name,seq) VALUES (:name,:floor)"), {"name": new, "floor": floor}
        )
    elif floor:
        bind.execute(sa.text("SELECT setval(pg_get_serial_sequence(:name,'id'),:floor)"), {"name": new, "floor": floor})


def _groups(bind):
    from arcreel_catalog_core import parse_catalog
    from lib.agent.session_config import builtin_model_options_for_channel, custom_model_options_for_provider
    from lib.catalog import query as catalog
    from lib.config.registry import PROVIDER_REGISTRY
    from lib.db.models.builtin_provider_model import BuiltinProviderModelState
    from lib.db.models.credential import ProviderCredential
    from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
    from lib.i18n import DEFAULT_LOCALE

    # Alembic runs before startup loads the persisted catalog and user-added models.
    with Session(bind) as session, catalog.bind_catalog_runtime() as runtime:
        stored = bind.scalar(sa.text("SELECT catalog FROM catalog_official_sync WHERE id=1"))
        if stored is not None:
            # Match startup's factory snapshot fallback for unreadable data.
            with suppress(ValueError):
                runtime.install_synced_data(parse_catalog(json.loads(stored)))
        states = list(session.scalars(sa.select(BuiltinProviderModelState).order_by(BuiltinProviderModelState.id)))
        runtime.install_user_added_models(
            catalog.UserAddedModel(
                provider_id=r.provider_id,
                model_id=r.model_id,
                media_type="text",
                endpoint=r.endpoint,
                entry_binding=r.entry_binding,
            )
            for r in states
            if r.user_added and r.media_type == "text"
        )
        creds = {
            c.provider: c for c in session.scalars(sa.select(ProviderCredential).where(ProviderCredential.is_active))
        }
        disabled = [r for r in states if not r.enabled]
        for pid in PROVIDER_REGISTRY:
            if pid in creds:
                group = builtin_model_options_for_channel(
                    pid,
                    creds[pid],
                    frozenset(r.model_id for r in disabled if r.provider_id == pid),
                    enabled_drivers=None,
                    locale=DEFAULT_LOCALE,
                )
                if group:
                    yield group
        for provider in session.scalars(sa.select(CustomProvider).order_by(CustomProvider.id)):
            rows = list(
                session.scalars(
                    sa.select(CustomProviderModel)
                    .where(CustomProviderModel.provider_id == provider.id)
                    .order_by(CustomProviderModel.id)
                )
            )
            group = custom_model_options_for_provider(provider, rows, enabled_drivers=None)
            if group:
                yield group


def _favorite_provider_agent(bind, agents, pid):
    """Keep disabled favorites addressable without promoting an unavailable Agent."""
    from lib.config.registry import PROVIDER_REGISTRY
    from lib.db.models.credential import ProviderCredential
    from lib.db.models.custom_provider import CustomProvider

    if pid in PROVIDER_REGISTRY:
        meta = PROVIDER_REGISTRY[pid]
        name = meta.display_name
        billing = (
            bind.scalar(
                sa.select(ProviderCredential.billing_mode).where(
                    ProviderCredential.provider == pid, ProviderCredential.is_active
                )
            )
            or meta.default_billing_mode
        )
    elif re.fullmatch(r"custom-[0-9]+", pid):
        row = bind.execute(
            sa.select(CustomProvider.display_name, CustomProvider.billing_mode).where(
                sa.cast(CustomProvider.id, sa.String) == pid[7:]
            )
        ).first()
        if row is None:
            return None
        name, billing = row
    else:
        return None

    # Pi supports all provider protocols, including mixed custom endpoints.
    now = datetime.now(UTC)
    return bind.scalar(
        agents.insert()
        .values(
            display_name=name,
            provider_id=pid,
            source_kind="provider",
            engine_kind="pi",
            billing_mode=billing,
            created_at=now,
            updated_at=now,
        )
        .returning(agents.c.id)
    )


def _favorites(bind, providers, *, agents=None):
    raw = bind.scalar(sa.text("SELECT value FROM system_setting WHERE key='agent_model_favorites'"))
    if not raw:
        return
    try:
        data = json.loads(raw)
    except ValueError:
        return
    if not isinstance(data, dict) or not isinstance(data.get("favorites"), list):
        return
    reverse = agents is None
    keys = []
    for key in data["favorites"]:
        if not isinstance(key, str):
            continue
        kind, _, rest = key.partition(":")
        source, sep, model = rest.partition(":")
        if reverse and kind == "agent":
            key = (f"provider:{providers[source]}" if source in providers else f"direct:{source}") + sep + model
        elif not reverse and kind == "direct":
            key = f"agent:{rest}"
        elif not reverse and kind == "provider":
            if source not in providers:
                aid = _favorite_provider_agent(bind, agents, source)
                if aid is None:
                    continue
                providers[source] = aid
            key = f"agent:{providers[source]}" + sep + model
        else:
            continue
        keys.append(key)
    data["favorites"] = list(dict.fromkeys(keys))
    bind.execute(
        sa.text("UPDATE system_setting SET value=:value WHERE key='agent_model_favorites'"), {"value": json.dumps(data)}
    )


def upgrade():
    from arcreel_catalog_core import REASONING_EFFORTS
    from lib.agent.session_config import evaluate_agent_model_capability

    bind = op.get_bind()
    _ensure_sqlite_ddl_transaction(bind)
    agents = _create_table(unified=True)
    bind.execute(
        sa.text(
            f"INSERT INTO agents ({_COMMON},source_kind,is_default) SELECT {_COMMON},auth_mode,is_active FROM agent_connections"
        )
    )
    _reserve_ids(bind, "agent_connections", "agents")
    op.add_column("agent_sessions", sa.Column("agent_id", sa.Integer))
    bind.execute(sa.text("UPDATE agent_sessions SET agent_id=connection_id WHERE source_kind='direct'"))
    settings = {
        key.removeprefix("agent_default_"): (val or "").strip() or None
        for key, val in bind.execute(sa.text("SELECT key,value FROM system_setting WHERE key LIKE 'agent_default_%'"))
    }
    try:
        saved_id = int(settings.get("connection_id") or "")
    except ValueError:
        saved_id = None
    direct = list(
        bind.execute(
            sa.select(agents).where(agents.c.user_id == "default").order_by(agents.c.is_default.desc(), agents.c.id)
        ).mappings()
    )
    chosen = next((a for a in direct if a["id"] == saved_id), None)
    default_id = chosen["id"] if chosen else direct[0]["id"] if direct else None
    model = settings.get("model") if chosen else None
    if not model and direct:
        model = (chosen or direct[0])["model"]
    cap = evaluate_agent_model_capability(model=model)
    providers = {}
    now = datetime.now(UTC)
    for group in _groups(bind):
        pid = group.provider_id
        route = group.models[0].engine_options[0]
        selected = None
        if pid == settings.get("provider_id") and (settings.get("source_kind") == "provider" or saved_id is None):
            item = (
                next((m for m in group.models if m.model_id == settings.get("model")), None)
                if settings.get("model")
                else group.models[0]
            )
            if item:
                selected = next(
                    (
                        r
                        for r in item.all_routes
                        if (not settings.get("engine_kind") or r.engine_kind == settings["engine_kind"])
                        and (not settings.get("wire_protocol") or r.wire_protocol == settings["wire_protocol"])
                    ),
                    None,
                )
                if selected:
                    route = selected
        aid = bind.scalar(
            agents.insert()
            .values(
                user_id="default",
                display_name=group.provider_name,
                source_kind="provider",
                provider_id=pid,
                billing_mode=group.billing_mode,
                engine_kind=route.engine_kind,
                wire_protocol=route.wire_protocol if selected else None,
                created_at=now,
                updated_at=now,
            )
            .returning(agents.c.id)
        )
        providers[pid] = aid
        bind.execute(
            sa.text("UPDATE agent_sessions SET agent_id=:aid WHERE source_kind='provider' AND provider_id=:pid"),
            {"aid": aid, "pid": pid},
        )
        if selected or default_id is None:
            default_id = aid
            default_model = item if selected else group.models[0]
            model = default_model.model_id
            cap = evaluate_agent_model_capability(
                provider_id=pid, model=model, entry_binding=default_model.entry_binding
            )
    if default_id is not None:
        effort = settings.get("reasoning_effort")
        if effort not in REASONING_EFFORTS or (
            cap.reasoning_efforts_known and effort not in cap.allowed_reasoning_efforts
        ):
            effort = None
        bind.execute(agents.update().where(agents.c.user_id == "default").values(is_default=False))
        bind.execute(
            agents.update()
            .where(agents.c.id == default_id)
            .values(is_default=True, model=model, reasoning_effort=effort)
        )
    _favorites(bind, providers, agents=agents)
    bind.execute(
        sa.text("DELETE FROM system_setting WHERE key=:key"), [{"key": "agent_default_" + k} for k in _DEFAULTS]
    )
    op.create_index("ix_agent_sessions_agent_id", "agent_sessions", ["agent_id"])
    op.drop_column("agent_sessions", "connection_id")
    op.drop_table("agent_connections")


def downgrade():
    bind = op.get_bind()
    _ensure_sqlite_ddl_transaction(bind)
    _create_table(unified=False)
    bind.execute(
        sa.text(
            f"INSERT INTO agent_connections ({_COMMON},auth_mode,is_active) SELECT {_COMMON},source_kind,is_default FROM agents WHERE source_kind!='provider'"
        )
    )
    _reserve_ids(bind, "agents", "agent_connections")
    op.add_column("agent_sessions", sa.Column("connection_id", sa.Integer))
    bind.execute(sa.text("UPDATE agent_sessions SET connection_id=agent_id WHERE source_kind='direct'"))
    op.drop_index("ix_agent_sessions_agent_id", table_name="agent_sessions")
    op.drop_column("agent_sessions", "agent_id")
    _favorites(
        bind,
        {
            str(aid): pid
            for aid, pid in bind.execute(sa.text("SELECT id,provider_id FROM agents WHERE source_kind='provider'"))
        },
    )
    row = bind.execute(sa.text("SELECT * FROM agents WHERE user_id='default' AND is_default")).mappings().first()
    if row:
        provider = row["source_kind"] == "provider"
        values = dict(
            row, source_kind="provider" if provider else "direct", connection_id="" if provider else str(row["id"])
        )
        bind.execute(
            sa.text("INSERT INTO system_setting(key,value,updated_at) VALUES (:key,:value,CURRENT_TIMESTAMP)"),
            [{"key": "agent_default_" + k, "value": values[k] or ""} for k in _DEFAULTS],
        )
    op.drop_table("agents")
