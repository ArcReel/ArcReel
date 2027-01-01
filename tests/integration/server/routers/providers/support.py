"""供应商路由集成测试用的端点和原始模型入库操作。"""

from typing import Any

from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository


async def store_endpoint(session_factory, definition: dict[str, Any]) -> str:
    """把一份定义落库并返回它的端点键。镜像列取自定义本身，与保存路由同源。"""
    async with session_factory() as session:
        row = await CustomEndpointRepository(session).create(
            definition=definition,
            kind=str(definition["kind"]),
            schema_version=str(definition["schema_version"]),
            media_type=str(definition.get("media_type", "video")),
            display_name=str(definition["meta"]["name"]),
        )
        await session.commit()
        return f"ce-{row.id}"


async def seed_provider_with_raw_models(session_factory, models: list[dict]) -> int:
    """绕过 API 直接落库：保留原始模型数据，支持构造界面无法写入的存量值。"""
    async with session_factory() as db_session:
        repo = CustomProviderRepository(db_session)
        provider = await repo.create_provider(
            display_name="Relay",
            discovery_format="openai",
            base_url="https://relay.test/v1",
            api_key="sk-relay",
            models=models,
        )
        await db_session.commit()
        return provider.id
