"""
API Key 认证分流单元测试

测试 auth 模块中的 API Key 路径：哈希计算、缓存逻辑、认证分流。
"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException

import server.http.auth as auth_module
from tests.fakes import bind_session_factory


@pytest.fixture(autouse=True)
def clear_cache():
    """每次测试绑定全新的认证运行时容器。"""
    with auth_module.bind_auth_runtime():
        yield


@pytest.fixture
def api_key_db(db_factory, monkeypatch):
    """把 API Key 查库路径绑到内存库。

    ``verify_api_key`` 在函数内 import ``lib.db.async_session_factory``，缓存未命中时
    真的落库查询；绑内存库后过期判定与缓存写入这两步都按真实数据跑。
    """
    bind_session_factory(monkeypatch, db_factory)
    return db_factory


async def _seed_api_key(factory, name: str, key: str, *, expires_at: datetime | None = None) -> None:
    from lib.db.models.api_key import ApiKey

    async with factory() as session:
        session.add(
            ApiKey(
                name=name,
                key_hash=auth_module.hash_api_key(key),
                key_prefix=key[:8],
                expires_at=expires_at,
            )
        )
        await session.commit()


class TestVerifyAndGetPayloadAsync:
    async def test_api_key_path_success(self, api_key_db):
        """arc- 前缀走 API Key 路径：查库命中后返回 payload 并写入缓存。"""
        await _seed_api_key(api_key_db, "mykey", "arc-validkey")

        result = await auth_module._verify_and_get_payload_async("arc-validkey")

        assert result["via"] == "apikey"
        assert result["sub"] == "apikey:mykey"
        hit, cached = auth_module._get_cached_api_key_payload(auth_module.hash_api_key("arc-validkey"))
        assert hit
        assert cached == result

    async def test_api_key_not_found_raises_401(self, api_key_db):
        """arc- 前缀但库里没有该 key，抛出 401。"""
        with pytest.raises(HTTPException) as exc_info:
            await auth_module._verify_and_get_payload_async("arc-badkey")
        assert exc_info.value.status_code == 401

    async def test_api_key_expired_raises_401(self, api_key_db):
        """库里有该 key 但 expires_at 已过，抛出 401 并落负缓存。"""
        await _seed_api_key(
            api_key_db,
            "expiredkey",
            "arc-expiredkey",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        )

        with pytest.raises(HTTPException) as exc_info:
            await auth_module._verify_and_get_payload_async("arc-expiredkey")

        assert exc_info.value.status_code == 401
        hit, cached = auth_module._get_cached_api_key_payload(auth_module.hash_api_key("arc-expiredkey"))
        assert hit
        assert cached is None


async def test_last_used_write_survives_collection_until_finished(api_key_db, monkeypatch):
    import asyncio
    import gc
    import weakref

    from lib.db.repositories.api_key_repository import ApiKeyRepository

    await _seed_api_key(api_key_db, "test", "arc-touch")
    waiting = asyncio.Event()
    finished = asyncio.Event()
    pending = []

    async def touch(self, key_hash):
        resume = asyncio.get_running_loop().create_future()
        pending.append(weakref.ref(resume))
        waiting.set()
        await resume
        finished.set()

    monkeypatch.setattr(ApiKeyRepository, "touch_last_used", touch)
    assert await auth_module.verify_api_key("arc-touch")
    await waiting.wait()
    gc.collect()
    resume = pending[0]()
    assert resume is not None
    resume.set_result(None)
    await asyncio.wait_for(finished.wait(), timeout=2)


@pytest.mark.parametrize("race", ["during_delete", "late_read"])
async def test_revoked_key_cannot_repopulate_cache(api_key_db, monkeypatch, race):
    from lib.db.repositories.api_key_repository import ApiKeyRepository
    from server.routers.system.api_keys import delete_api_key

    key = "arc-revoked"
    await _seed_api_key(api_key_db, "revoked", key)
    user = auth_module.CurrentUserInfo(id="default", sub="admin")
    async with api_key_db() as session:
        row = await ApiKeyRepository(session).get_by_hash(auth_module.hash_api_key(key))
        assert row

    async def revoke():
        await delete_api_key(row["id"], user, str)

    if race == "during_delete":
        delete = ApiKeyRepository.delete

        async def concurrent_fill(self, key_id):
            auth_module.get_auth_runtime().set_api_key_payload(auth_module.hash_api_key(key), {"via": "apikey"})
            return await delete(self, key_id)

        monkeypatch.setattr(ApiKeyRepository, "delete", concurrent_fill)
        await revoke()
    else:
        get_by_hash = ApiKeyRepository.get_by_hash

        async def delayed_read(self, key_hash):
            result = await get_by_hash(self, key_hash)
            await revoke()
            return result

        with monkeypatch.context() as patch:
            patch.setattr(ApiKeyRepository, "get_by_hash", delayed_read)
            await auth_module.verify_api_key(key)
    assert await auth_module.verify_api_key(key) is None
