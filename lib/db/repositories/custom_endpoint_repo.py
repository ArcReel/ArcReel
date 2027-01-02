"""自定义调用端点仓储：定义本体 CRUD 与模型行引用查询。"""

from collections.abc import Iterable
from datetime import datetime
from typing import Any, NamedTuple

from sqlalchemy import delete, select

from lib.db.models.custom_endpoint import CustomEndpoint
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.models.market_installation import MarketInstallation
from lib.db.read_cache import mark_session_dirty
from lib.db.repositories.base import BaseRepository


class EndpointReference(NamedTuple):
    """一条引用该调用端点的模型行，连同它所属的供应商。"""

    provider_id: int
    provider_display_name: str
    model_id: str
    model_display_name: str


class EndpointAttachment(NamedTuple):
    """一条引用该调用端点的模型行，连同它所属供应商声明的模型发现协议。

    与 :class:`EndpointReference` 分开：那一条是给用户看的引用清单，这一条是判「端点 × 供应商
    协议」配对用的事实，多带一个协议字段就得改动 409 响应的公开形状。
    """

    provider_id: int
    model_id: str
    discovery_format: str


class CustomEndpointRepository(BaseRepository):
    """``custom_endpoint`` 表的读写。

    镜像列（``kind`` / ``schema_version`` / ``media_type`` / ``display_name``）由调用方在写入
    前从 ``definition`` 派生后一并传入，本层不解析定义：派生规则属格式层，落在
    ``lib.custom_provider.endpoint_resolution``，仓储只负责持久化。
    """

    async def create(
        self,
        *,
        definition: dict[str, Any],
        kind: str,
        schema_version: str,
        media_type: str,
        display_name: str,
    ) -> CustomEndpoint:
        endpoint = CustomEndpoint(
            definition=definition,
            kind=kind,
            schema_version=schema_version,
            media_type=media_type,
            display_name=display_name,
        )
        self.session.add(endpoint)
        await self.session.flush()
        mark_session_dirty(self.session, "custom_endpoint", endpoint_id=endpoint.id)
        return endpoint

    async def get(self, endpoint_id: int) -> CustomEndpoint | None:
        stmt = select(CustomEndpoint).where(CustomEndpoint.id == endpoint_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_many(self, endpoint_ids: Iterable[int]) -> dict[int, CustomEndpoint]:
        """批量按 id 取自定义端点行，避免 N+1 查询。"""
        ids = list(dict.fromkeys(endpoint_ids))
        if not ids:
            return {}
        stmt = select(CustomEndpoint).where(CustomEndpoint.id.in_(ids))
        result = await self.session.execute(stmt)
        return {row.id: row for row in result.scalars()}

    async def get_media_types(self, endpoint_ids: Iterable[int]) -> dict[int, str]:
        """批量只取 ``(id, media_type)`` 镜像列，不读取和反序列化 ``definition`` JSON。"""
        ids = list(dict.fromkeys(endpoint_ids))
        if not ids:
            return {}
        stmt = select(CustomEndpoint.id, CustomEndpoint.media_type).where(CustomEndpoint.id.in_(ids))
        result = await self.session.execute(stmt)
        return {row[0]: row[1] for row in result.all()}

    async def get_kind_and_media_types(self, endpoint_ids: Iterable[int]) -> dict[int, tuple[str, str]]:
        """批量只取 ``(id, kind, media_type)`` 镜像列，供需要校验 kind 的轻量路径使用。"""
        ids = list(dict.fromkeys(endpoint_ids))
        if not ids:
            return {}
        stmt = select(CustomEndpoint.id, CustomEndpoint.kind, CustomEndpoint.media_type).where(
            CustomEndpoint.id.in_(ids)
        )
        result = await self.session.execute(stmt)
        return {endpoint_id: (kind, media_type) for endpoint_id, kind, media_type in result.all()}

    async def get_updated_at_map(self, endpoint_ids: Iterable[int]) -> dict[int, datetime]:
        """批量只取 ``(id, updated_at)`` 指纹，用于校验缓存行是否仍存在且未修改。"""
        ids = list(dict.fromkeys(endpoint_ids))
        if not ids:
            return {}
        stmt = select(CustomEndpoint.id, CustomEndpoint.updated_at).where(CustomEndpoint.id.in_(ids))
        result = await self.session.execute(stmt)
        return {row[0]: row[1] for row in result.all()}

    async def list_all(self) -> list[CustomEndpoint]:
        stmt = select(CustomEndpoint).order_by(CustomEndpoint.id)
        result = await self.session.execute(stmt)
        return list(result.scalars())

    async def update(
        self,
        endpoint_id: int,
        *,
        definition: dict[str, Any],
        kind: str,
        schema_version: str,
        media_type: str,
        display_name: str,
    ) -> CustomEndpoint | None:
        """原地整份替换定义与镜像列，保留 id（即端点键）与模型行挂接。不存在时返回 None。"""
        endpoint = await self.get(endpoint_id)
        if endpoint is None:
            return None
        endpoint.definition = definition
        endpoint.kind = kind
        endpoint.schema_version = schema_version
        endpoint.media_type = media_type
        endpoint.display_name = display_name
        await self.session.flush()
        mark_session_dirty(self.session, "custom_endpoint", endpoint_id=endpoint_id)
        return endpoint

    async def delete(self, endpoint_id: int) -> None:
        """连同安装记录一起删除。

        显式删除安装记录而非依赖 FK CASCADE：级联只在开启 foreign_keys pragma 的连接上生效，
        残留记录会让同一市场条目再也装不上。
        """
        await self.session.execute(
            delete(MarketInstallation).where(MarketInstallation.custom_endpoint_id == endpoint_id)
        )
        await self.session.execute(delete(CustomEndpoint).where(CustomEndpoint.id == endpoint_id))
        await self.session.flush()
        mark_session_dirty(self.session, "custom_endpoint", endpoint_id=endpoint_id)

    async def list_attachments(self, endpoint_key: str) -> list[EndpointAttachment]:
        """按 ``endpoint`` 键字面量列出引用它的模型行及其供应商协议。

        整份替换定义时用来判断新的容器类型还挂不挂得住：配对规则本身在
        ``lib.custom_provider.discovery_formats``，本层只取事实。
        """
        stmt = (
            select(
                CustomProvider.id,
                CustomProviderModel.model_id,
                CustomProvider.discovery_format,
            )
            .join(CustomProvider, CustomProvider.id == CustomProviderModel.provider_id)
            .where(CustomProviderModel.endpoint == endpoint_key)
            .order_by(CustomProviderModel.provider_id, CustomProviderModel.id)
        )
        result = await self.session.execute(stmt)
        return [EndpointAttachment(*row) for row in result.all()]

    async def list_references(self, endpoint_key: str) -> list[EndpointReference]:
        """按 ``endpoint`` 键字面量列出引用它的模型行，供 409 响应说明「谁还在用」。

        引用完整性靠本查询而非 FK：409 要回引用清单，FK 约束只能抛一个 IntegrityError，
        而删除路径本就要先查引用（ADR 0014）。
        """
        stmt = (
            select(
                CustomProvider.id,
                CustomProvider.display_name,
                CustomProviderModel.model_id,
                CustomProviderModel.display_name,
            )
            .join(CustomProvider, CustomProvider.id == CustomProviderModel.provider_id)
            .where(CustomProviderModel.endpoint == endpoint_key)
            .order_by(CustomProviderModel.provider_id, CustomProviderModel.id)
        )
        result = await self.session.execute(stmt)
        return [EndpointReference(*row) for row in result.all()]
