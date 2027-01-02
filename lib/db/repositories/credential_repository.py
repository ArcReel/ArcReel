"""Provider credential repository."""

from collections.abc import Collection

from sqlalchemy import func, select, update

from lib.config.registry import PROVIDER_REGISTRY, VALID_BILLING_MODES
from lib.config.url_utils import normalize_base_url
from lib.db.models.credential import ProviderCredential
from lib.db.repositories.base import BaseRepository

_SQL_IN_CHUNK = 500


class _Unset:
    """哨兵：区分「未传」（不修改该字段）与「显式传 None」（清空该字段）。"""


_UNSET = _Unset()


class CredentialRepository(BaseRepository):
    async def create(
        self,
        provider: str,
        name: str,
        api_key: str | None = None,
        credentials_path: str | None = None,
        base_url: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        billing_mode: str | None = None,
    ) -> ProviderCredential:
        """创建凭证。若为该供应商的第一条，自动设为生效。"""
        is_first = not await self.has_active_credential(provider)
        resolved_billing = billing_mode
        if resolved_billing is None:
            meta = PROVIDER_REGISTRY.get(provider)
            resolved_billing = meta.default_billing_mode if meta is not None else "metered"
        if resolved_billing not in VALID_BILLING_MODES:
            raise ValueError(f"invalid billing_mode: {resolved_billing!r}")
        cred = ProviderCredential(
            provider=provider,
            name=name,
            api_key=api_key,
            credentials_path=credentials_path,
            base_url=normalize_base_url(base_url),
            access_key=access_key,
            secret_key=secret_key,
            billing_mode=resolved_billing,
            is_active=is_first,
        )
        self.session.add(cred)
        await self.session.flush()
        return cred

    async def get_by_id(self, cred_id: int) -> ProviderCredential | None:
        stmt = select(ProviderCredential).where(ProviderCredential.id == cred_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_provider_map_by_ids(self, cred_ids: Collection[int]) -> dict[int, str]:
        """批量按主键返回 ``{credential_id: provider}``（分片 IN，兼容 SQLite 与 PostgreSQL）。"""
        unique_ids = sorted(set(cred_ids))
        if not unique_ids:
            return {}
        providers: dict[int, str] = {}
        for start in range(0, len(unique_ids), _SQL_IN_CHUNK):
            chunk = unique_ids[start : start + _SQL_IN_CHUNK]
            stmt = select(ProviderCredential.id, ProviderCredential.provider).where(ProviderCredential.id.in_(chunk))
            result = await self.session.execute(stmt)
            providers.update((cred_id, provider) for cred_id, provider in result.all())
        return providers

    async def list_by_provider(self, provider: str) -> list[ProviderCredential]:
        stmt = (
            select(ProviderCredential)
            .where(ProviderCredential.provider == provider)
            .order_by(ProviderCredential.created_at)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars())

    async def get_active(self, provider: str) -> ProviderCredential | None:
        stmt = select(ProviderCredential).where(
            ProviderCredential.provider == provider,
            ProviderCredential.is_active,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def has_active_credential(self, provider: str) -> bool:
        return await self.get_active(provider) is not None

    async def get_active_credentials_bulk(self) -> dict[str, ProviderCredential]:
        """批量获取所有供应商的生效凭证。"""
        stmt = select(ProviderCredential).where(
            ProviderCredential.is_active,
        )
        result = await self.session.execute(stmt)
        return {c.provider: c for c in result.scalars()}

    async def count_by_provider_bulk(self) -> dict[str, int]:
        """批量统计每个供应商的凭证数量；没有凭证的供应商不出现在结果里。"""
        stmt = select(ProviderCredential.provider, func.count()).group_by(ProviderCredential.provider)
        result = await self.session.execute(stmt)
        return dict(result.all())

    async def activate(self, cred_id: int, provider: str) -> None:
        """激活指定凭证，同时取消同供应商的其他生效标记。"""
        await self.session.execute(
            update(ProviderCredential).where(ProviderCredential.provider == provider).values(is_active=False)
        )
        await self.session.execute(
            update(ProviderCredential).where(ProviderCredential.id == cred_id).values(is_active=True)
        )

    async def update(
        self,
        cred_id: int,
        *,
        name: str | None = None,
        api_key: str | _Unset | None = _UNSET,
        credentials_path: str | None = None,
        base_url: str | _Unset | None = _UNSET,
        access_key: str | _Unset | None = _UNSET,
        secret_key: str | _Unset | None = _UNSET,
        billing_mode: str | None = None,
    ) -> None:
        """更新凭证字段。省略参数（保持 _UNSET）表示不修改；api_key/base_url/access_key/
        secret_key 显式传 None 会清空该字段——凭证切组时用于清空另一组的旧值（见
        ``ProviderMeta.credential_groups``）。name/credentials_path/billing_mode 无清空语义，
        传 None 等同不修改。
        """
        cred = await self.get_by_id(cred_id)
        if cred is None:
            return
        if name is not None:
            cred.name = name
        if not isinstance(api_key, _Unset):
            cred.api_key = api_key
        if credentials_path is not None:
            cred.credentials_path = credentials_path
        if not isinstance(base_url, _Unset):
            cred.base_url = normalize_base_url(base_url)
        if not isinstance(access_key, _Unset):
            cred.access_key = access_key
        if not isinstance(secret_key, _Unset):
            cred.secret_key = secret_key
        if billing_mode is not None:
            if billing_mode not in VALID_BILLING_MODES:
                raise ValueError(f"invalid billing_mode: {billing_mode!r}")
            cred.billing_mode = billing_mode

    async def delete(self, cred_id: int) -> None:
        """删除凭证。若删除的是生效凭证，自动将最早的另一条设为生效。"""
        cred = await self.get_by_id(cred_id)
        if cred is None:
            return
        provider = cred.provider
        was_active = cred.is_active
        await self.session.delete(cred)
        await self.session.flush()

        if was_active:
            stmt = (
                select(ProviderCredential)
                .where(ProviderCredential.provider == provider)
                .order_by(ProviderCredential.created_at)
                .limit(1)
            )
            result = await self.session.execute(stmt)
            next_cred = result.scalar_one_or_none()
            if next_cred:
                next_cred.is_active = True
