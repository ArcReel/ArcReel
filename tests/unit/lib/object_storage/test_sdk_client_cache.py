"""S3 SDK 客户端按 ObjectStorageConfig 缓存的并发、LRU 淘汰与测试边界测试。"""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any

import pytest
from boto3.session import Session
from botocore.awsrequest import AWSResponse
from botocore.httpsession import URLLib3Session

from lib.object_storage.client import (
    ObjectStorageClient,
    ObjectStorageConfig,
    clear_sdk_client_cache,
)
from tests.fakes import use_object_storage_sdk

AK = "TEST-CACHE-AK-0001"
SK = "TEST-CACHE-SK-0001"


def _config(**overrides: Any) -> ObjectStorageConfig:
    base = ObjectStorageConfig(
        kind="s3",
        region="us-east-1",
        endpoint="https://s3.cache-test.example",
        bucket="cache-bucket",
        access_key_id=AK,
        secret_access_key=SK,
        addressing_style="virtual",
    )
    return replace(base, **overrides)


@pytest.fixture(autouse=True)
def _isolated_sdk_cache():
    clear_sdk_client_cache()
    try:
        yield
    finally:
        clear_sdk_client_cache()


@dataclass(eq=False)
class _CacheEntry:
    close_calls: int = 0

    def close(self) -> None:
        self.close_calls += 1


@pytest.fixture
def cached_clients(monkeypatch: pytest.MonkeyPatch) -> list[_CacheEntry]:
    """只替换 SDK 构造。直接替换 create_sdk_client 会绕过待测的缓存。"""
    clients: list[_CacheEntry] = []

    def create(*args: Any, **kwargs: Any) -> _CacheEntry:
        client = _CacheEntry()
        clients.append(client)
        return client

    monkeypatch.setattr(Session, "client", create)
    return clients


def test_distinct_configs_receive_distinct_sdk_clients(cached_clients: list[_CacheEntry]):
    base = _config()
    variants = [
        base,
        _config(bucket="other-bucket"),
        _config(endpoint="https://s3-alt.cache-test.example"),
        _config(access_key_id="OTHER-AK"),
        _config(secret_access_key="OTHER-SK"),
        _config(region="cn-beijing"),
        _config(addressing_style="path"),
    ]

    sdks = [ObjectStorageClient(cfg)._client() for cfg in variants]

    assert len(cached_clients) == len(variants)
    assert len({id(sdk) for sdk in sdks}) == len(variants)


def test_lru_cache_evicts_oldest_and_closes_evicted_client(cached_clients: list[_CacheEntry]):
    configs = [_config(bucket=f"bucket-{i}") for i in range(9)]
    first_pass = [ObjectStorageClient(cfg)._client() for cfg in configs[:8]]
    assert len(cached_clients) == 8

    # Touch configs[0] so configs[1] becomes the least-recently used entry.
    assert ObjectStorageClient(configs[0])._client() is first_pass[0]

    ninth = ObjectStorageClient(configs[8])._client()
    assert len(cached_clients) == 9
    assert [client for client in cached_clients if client.close_calls] == [first_pass[1]]
    assert first_pass[1].close_calls == 1

    # configs[0] is still cached; configs[1] must be re-created.
    assert ObjectStorageClient(configs[0])._client() is first_pass[0]
    recreated = ObjectStorageClient(configs[1])._client()
    assert recreated is not first_pass[1]
    assert ninth is cached_clients[8]
    assert len(cached_clients) == 10


def test_clear_sdk_client_cache_closes_and_resets(cached_clients: list[_CacheEntry]):
    cfg = _config()
    first = ObjectStorageClient(cfg)._client()
    clear_sdk_client_cache()
    assert first.close_calls == 1

    second = ObjectStorageClient(cfg)._client()
    assert second is not first
    assert len(cached_clients) == 2


async def test_concurrent_access_is_thread_safe_and_creates_once(monkeypatch: pytest.MonkeyPatch):
    import io

    # 真实 SDK 同时验证线程竞争、下载、预签名和连接池配置。
    created: list[Any] = []
    real_client = Session.client

    def track_client(self: Session, *args: Any, **kwargs: Any) -> Any:
        sdk = real_client(self, *args, **kwargs)
        created.append(sdk)
        return sdk

    monkeypatch.setattr(Session, "client", track_client)

    class _RawStream(io.BytesIO):
        def stream(self, amt: int | None = None, decode_content: bool | None = None):
            yield self.getvalue()

    monkeypatch.setattr(
        URLLib3Session,
        "send",
        lambda _session, req: AWSResponse(req.url, 200, {"Content-Length": "7"}, _RawStream(b"payload")),
    )

    cfg = _config()

    # Cold-cache simultaneous thread contention via Barrier.
    barrier = threading.Barrier(8)

    def _fetch_sdk() -> Any:
        barrier.wait(timeout=5)
        return ObjectStorageClient(cfg)._client()

    with ThreadPoolExecutor(max_workers=8) as pool:
        thread_sdks = list(pool.map(lambda _: _fetch_sdk(), range(8)))

    assert len(created) == 1
    assert all(sdk is created[0] for sdk in thread_sdks)

    sem = asyncio.Semaphore(4)

    async def _one_get(i: int) -> bytes:
        async with sem:
            return await ObjectStorageClient(cfg).get_bytes(f"obj/{i}.bin")

    results = await asyncio.gather(*(_one_get(i) for i in range(20)))
    assert results == [b"payload"] * 20

    url = await ObjectStorageClient(cfg).presign_get("images/0.png", expires_seconds=300)
    assert "X-Amz-Signature=" in url
    assert created[0]._client_config.max_pool_connections == 32
    assert len(created) == 1


def test_monkeypatched_create_sdk_client_bypasses_cache(
    monkeypatch: pytest.MonkeyPatch, cached_clients: list[_CacheEntry]
):
    cfg = _config()
    real_cached = ObjectStorageClient(cfg)._client()
    assert len(cached_clients) == 1

    fake_calls: list[ObjectStorageConfig] = []

    def _fake_factory(config: ObjectStorageConfig) -> object:
        fake_calls.append(config)
        return object()

    with monkeypatch.context() as mp:
        use_object_storage_sdk(mp, _fake_factory)
        fake_1 = ObjectStorageClient(cfg)._client()
        fake_2 = ObjectStorageClient(cfg)._client()

    assert fake_calls == [cfg, cfg]
    assert fake_1 is not real_cached
    assert fake_2 is not real_cached
    assert fake_1 is not fake_2

    # Real cache remained untouched while monkeypatched.
    assert ObjectStorageClient(cfg)._client() is real_cached
    assert len(cached_clients) == 1
