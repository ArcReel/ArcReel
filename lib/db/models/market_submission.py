"""分享提交记录：本地技能或端点与官方服务提交令牌的绑定，以及最近一次取回的状态。"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from lib.db.base import Base, utc_now


class MarketSubmission(Base):
    """每个端点只记最近一次提交；再次提交以官方服务返回的令牌覆盖。"""

    __tablename__ = "market_submission"

    __table_args__ = (UniqueConstraint("entry_type", "token", name="uq_market_submission_entry_type_token"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    entry_type: Mapped[str] = mapped_column(String, server_default="endpoint")
    title: Mapped[str] = mapped_column(String, server_default="")
    scope: Mapped[str | None] = mapped_column(String)
    project_name: Mapped[str | None] = mapped_column(String)
    custom_endpoint_id: Mapped[int | None] = mapped_column(
        ForeignKey("custom_endpoint.id", ondelete="SET NULL"), unique=True
    )
    token: Mapped[str] = mapped_column(String, nullable=False)
    type: Mapped[str] = mapped_column(String, nullable=False)
    slug: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    pr_url: Mapped[str] = mapped_column(Text, nullable=False)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
