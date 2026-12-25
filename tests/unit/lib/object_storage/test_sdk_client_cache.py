"""S3 SDK 客户端按 ObjectStorageConfig 缓存的并发、LRU 淘汰与测试边界测试。"""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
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


@pytest.fixture
def spy_session_client(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """包装真实 Session.client 记录创建次数，同时不替换 create_sdk_client，完整覆盖真实缓存路径。"""
    created: list[Any] = []
    real_client = Session.client

    def _wrapped(self: Session, *args: Any, **kwargs: Any) -> Any:
        sdk = real_client(self, *args, **kwargs)
        created.append(sdk)
        return sdk

    monkeypatch.setattr(Session, "client", _wrapped)
    return created


async def test_same_config_reuses_single_sdk_client_across_20_operations(spy_session_client: list[Any]):
    cfg = _config()
    sdks = []
    for i in range(20):
        client = ObjectStorageClient(cfg)
        url = await client.presign_get(f"images/{i}.png", expires_seconds=300)
        assert "X-Amz-Signature=" in url
        sdks.append(client._client())

    assert len(spy_session_client) == 1
    assert all(sdk is spy_session_client[0] for sdk in sdks)
    assert spy_session_client[0]._client_config.max_pool_connections == 32


def test_distinct_configs_receive_distinct_sdk_clients(spy_session_client: list[Any]):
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

    assert len(spy_session_client) == len(variants)
    assert len({id(sdk) for sdk in sdks}) == len(variants)


def test_lru_cache_evicts_oldest_and_closes_evicted_client(spy_session_client: list[Any]):
    configs = [_config(bucket=f"bucket-{i}") for i in range(9)]
    first_pass = [ObjectStorageClient(cfg)._client() for cfg in configs[:8]]
    assert len(spy_session_client) == 8

    # Touch configs[0] so configs[1] becomes the least-recently used entry.
    assert ObjectStorageClient(configs[0])._client() is first_pass[0]

    closed_sdks: list[Any] = []
    evict_target = first_pass[1]
    real_close = evict_target.close

    def _track_close() -> None:
        closed_sdks.append(evict_target)
        real_close()

    evict_target.close = _track_close

    ninth = ObjectStorageClient(configs[8])._client()
    assert len(spy_session_client) == 9
    assert closed_sdks == [evict_target]

    # configs[0] is still cached; configs[1] must be re-created.
    assert ObjectStorageClient(configs[0])._client() is first_pass[0]
    recreated = ObjectStorageClient(configs[1])._client()
    assert recreated is not first_pass[1]
    assert ninth is spy_session_client[8]
    assert len(spy_session_client) == 10


def test_clear_sdk_client_cache_closes_and_resets(spy_session_client: list[Any]):
    cfg = _config()
    first = ObjectStorageClient(cfg)._client()
    closed = False
    real_close = first.close

    def _track_close() -> None:
        nonlocal closed
        closed = True
        real_close()

    first.close = _track_close
    clear_sdk_client_cache()
    assert closed is True

    second = ObjectStorageClient(cfg)._client()
    assert second is not first
    assert len(spy_session_client) == 2


async def test_concurrent_access_is_thread_safe_and_creates_once(
    monkeypatch: pytest.MonkeyPatch, spy_session_client: list[Any]
):
    import io

    class _RawStream(io.BytesIO):
        def stream(self, amt: int | None = None, decode_content: bool | None = None):
            yield self.getvalue()

    monkeypatch.setattr(
        URLLib3Session,
        "send",
        lambda _session, req: AWSResponse(req.url, 200, {"Content-Length": "7"}, _RawStream(b"payload")),
    )

    cfg = _config()

    # 1. Cold-cache simultaneous thread contention via Barrier.
    barrier = threading.Barrier(8)

    def _fetch_sdk() -> Any:
        barrier.wait(timeout=5)
        return ObjectStorageClient(cfg)._client()

    with ThreadPoolExecutor(max_workers=8) as pool:
        thread_sdks = list(pool.map(lambda _: _fetch_sdk(), range(8)))

    assert len(spy_session_client) == 1
    assert all(sdk is spy_session_client[0] for sdk in thread_sdks)

    # 2. Async Semaphore(4) batch get_bytes across 20 fresh ObjectStorageClient instances.
    sem = asyncio.Semaphore(4)

    async def _one_get(i: int) -> bytes:
        async with sem:
            return await ObjectStorageClient(cfg).get_bytes(f"obj/{i}.bin")

    results = await asyncio.gather(*(_one_get(i) for i in range(20)))
    assert results == [b"payload"] * 20
    assert len(spy_session_client) == 1


def test_monkeypatched_create_sdk_client_bypasses_cache(monkeypatch: pytest.MonkeyPatch, spy_session_client: list[Any]):
    cfg = _config()
    real_cached = ObjectStorageClient(cfg)._client()
    assert len(spy_session_client) == 1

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
    assert len(spy_session_client) == 1
