from sqlalchemy import JSON, Boolean, CheckConstraint, Index, String, Text, false, text
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import DEFAULT_USER_ID, Base, TimestampMixin


class Agent(TimestampMixin, Base):
    __tablename__ = "agents"
    __table_args__ = (
        CheckConstraint(
            "(source_kind = 'provider' AND provider_id IS NOT NULL) OR "
            "(source_kind != 'provider' AND provider_id IS NULL)",
            name="ck_agents_provider_source_invariant",
        ),
        CheckConstraint("source_kind IN ('provider', 'oauth', 'local_acp')", name="ck_agents_source_kind"),
        Index(
            "uq_agents_one_default_per_user",
            "user_id",
            unique=True,
            sqlite_where=text("is_default = 1"),
            postgresql_where=text("is_default"),
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String, nullable=False, default=DEFAULT_USER_ID, index=True)
    engine_kind: Mapped[str] = mapped_column(
        String, nullable=False, default="claude_code", server_default="claude_code"
    )
    source_kind: Mapped[str] = mapped_column(String, nullable=False, default="oauth", server_default="oauth")
    billing_mode: Mapped[str] = mapped_column(
        String, nullable=False, default="subscription", server_default="subscription"
    )
    preset_id: Mapped[str | None] = mapped_column(String, nullable=True)
    display_name: Mapped[str] = mapped_column(String, nullable=False)
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    models: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    cli_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    cli_args: Mapped[list[str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    state_dir: Mapped[str | None] = mapped_column(Text, nullable=True)
    account_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    account_label: Mapped[str | None] = mapped_column(String, nullable=True)
    plan_tier: Mapped[str | None] = mapped_column(String, nullable=True)
    provider_id: Mapped[str | None] = mapped_column(String)
    wire_protocol: Mapped[str | None] = mapped_column(String)
    reasoning_effort: Mapped[str | None] = mapped_column(String)
