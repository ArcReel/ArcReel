"""Global material queries. The caller owns the transaction."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from lib.db.models.material import GlobalMaterial


class MaterialRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def get(self, material_id: str) -> GlobalMaterial:
        row = await self.session.get(GlobalMaterial, material_id)
        if row is None:
            raise FileNotFoundError(material_id)
        return row

    async def page(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        media_type: str | None = None,
        source_kind: str | None = None,
        favorite: bool | None = None,
        q: str | None = None,
        sort: str = "newest",
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> tuple[list[GlobalMaterial], int]:
        stmt = select(GlobalMaterial)
        for col, val in (
            (GlobalMaterial.media_type, media_type),
            (GlobalMaterial.source_kind, source_kind),
            (GlobalMaterial.favorite, favorite),
        ):
            if val is not None:
                stmt = stmt.where(col == val)
        if since is not None:
            stmt = stmt.where(GlobalMaterial.created_at >= since)
        if until is not None:
            stmt = stmt.where(GlobalMaterial.created_at <= until)
        if q:
            stmt = stmt.where(
                GlobalMaterial.name.icontains(q, autoescape=True) | GlobalMaterial.prompt.icontains(q, autoescape=True)
            )
        total = await self.session.scalar(select(func.count()).select_from(stmt.subquery()))
        order = {
            "name": func.lower(GlobalMaterial.name),
            "oldest": GlobalMaterial.created_at,
            "updated": GlobalMaterial.updated_at.desc(),
            "newest": GlobalMaterial.created_at.desc(),
        }[sort]
        return list(
            await self.session.scalars(stmt.order_by(order, GlobalMaterial.id).limit(limit).offset(offset))
        ), total or 0
