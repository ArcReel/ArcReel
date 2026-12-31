"""统一外部图片 URL 供给、实例公网单文件回源安全边界、泛化租约清理与对象存储收敛协作集成测试。"""

import gzip
import hashlib
import json
import shutil
from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.asset_library import ingest
from lib.backends.external_image_inputs import external_image_url_session
from lib.db import get_async_session
from lib.db.base import utc_now
from lib.db.models.asset_library import AssetLibraryAccount, ProviderAssetLink
from lib.db.models.external_image_lease import ExternalImageLease
from lib.db.models.object_storage import FormalObject
from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
from lib.infra.data_root_layout import DataRootLayout
from lib.material.external_image_supply import (
    ExternalImageSupplyUnavailableError,
    FrozenImageSource,
    ensure_external_image_supply_ready,
    issue_external_image_url,
    mark_lease_outcome,
    sweep_external_image_leases,
)
from lib.material.formal_objects import ObjectStorageRelocatingError, holding_object_count
from lib.material.public_relay_probe import probe_public_base_url
from lib.material.storage import ObjectLocator
from lib.object_storage.client import ObjectStorageError
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.assets import provider_asset_links
from server.routers.projects import files
from server.routers.providers import external_image_relay
from server.routers.system import object_storage
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import s3_client_error, use_object_storage_sdk, use_project_manager
from tests.http_capture import capture_http
from tests.integration.server.derivative_sheet_support import solid_png_bytes
from tests.integration.server.routers.remote_storage_support import upload

BUCKET = "supply-bucket"
S3_CONN = {
    "kind": "s3",
    "region": "cn-beijing",
    "endpoint": "https://tos-s3-cn-beijing.volces.com",
    "bucket": BUCKET,
    "addressing_style": "virtual",
    "access_key_id": "TEST-S3-AK-0001",
    "secret_access_key": "TEST-S3-SECRET-0001",
}
VOLC_HOST = "https://ark.cn-beijing.volcengineapi.com/"
LINKS = "/api/v1/projects/demo/provider-asset-links"


class _MemoryBucket:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.content_types: dict[tuple[str, str], str | None] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.fail_put = False

    def client(self, _config: Any) -> Any:
        store = self

        class _Client:
            def head_bucket(self, *, Bucket: str):
                store.calls.append(("head_bucket", Bucket, ""))
                return {}

            def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None):
                store.calls.append(("put", Bucket, Key))
                if store.fail_put:
                    raise s3_client_error(503, "ServiceUnavailable")
                store.objects[(Bucket, Key)] = Body
                store.content_types[(Bucket, Key)] = ContentType
                return {"ETag": "etag"}

            def get_object(self, *, Bucket: str, Key: str):
                store.calls.append(("get", Bucket, Key))
                if (Bucket, Key) not in store.objects:
                    raise s3_client_error(404, "NoSuchKey")
                import io

                return {"Body": io.BytesIO(store.objects[(Bucket, Key)])}

            def head_object(self, *, Bucket: str, Key: str):
                store.calls.append(("head", Bucket, Key))
                if (Bucket, Key) not in store.objects:
                    raise s3_client_error(404, "NoSuchKey")
                return {"ContentLength": len(store.objects[(Bucket, Key)]), "ETag": "etag"}

            def generate_presigned_url(self, _client_method: str, *, Params: dict[str, Any], ExpiresIn: int) -> str:
                b, k = Params["Bucket"], Params["Key"]
                store.calls.append(("presign", b, k))
                return f"https://{b}.s3.example/{k}?X-Amz-Signature=signed-{ExpiresIn}"

            def delete_object(self, *, Bucket: str, Key: str):
                store.calls.append(("delete", Bucket, Key))
                store.objects.pop((Bucket, Key), None)
                return {}

        return _Client()


def _build_test_app(sessions: async_sessionmaker[AsyncSession], *, authenticated: bool = True) -> FastAPI:
    test_app = FastAPI()

    async def _session():
        async with sessions() as session:
            yield session

    test_app.dependency_overrides[get_async_session] = _session
    if authenticated:
        test_app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="u1", sub="tester", role="admin")
    for router in (files.router, object_storage.router, provider_asset_links.router):
        test_app.include_router(router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    test_app.include_router(external_image_relay.router, prefix="/api/v1")
    register_error_handlers(test_app)
    return test_app


@pytest.fixture
def supply_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectManager:
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path))
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.add_character("demo", "Alice", "银发少女")
    use_project_manager(monkeypatch, pm)
    return pm


@pytest.fixture
def supply_bucket(monkeypatch: pytest.MonkeyPatch) -> _MemoryBucket:
    store = _MemoryBucket()
    use_object_storage_sdk(monkeypatch, store.client)
    return store


@pytest.fixture
def supply_app(bound_db_factory, supply_project, supply_bucket) -> FastAPI:
    return _build_test_app(bound_db_factory, authenticated=True)


@pytest.fixture
def supply_api(supply_app: FastAPI) -> Generator[TestClient]:
    with TestClient(supply_app) as client:
        yield client


async def _add_account(sessions: async_sessionmaker[AsyncSession]) -> int:
    async with sessions() as session:
        account = AssetLibraryAccount(
            site="volcengine",
            name="Volc",
            region="cn-beijing",
            project_name="film",
            access_key_id="AK-VOLC-0001",
            secret_access_key="SK-VOLC-0001",
        )
        session.add(account)
        await session.commit()
        return account.id


class _FakeVolcControl:
    def __init__(self, *, asset_status: str = "Active") -> None:
        self.asset_status = asset_status
        self.created_urls: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        action = request.url.params.get("Action")
        if action == "ListAssetGroups":
            return httpx2.Response(200, json={"Result": {"Items": []}})
        if action == "CreateAssetGroup":
            return httpx2.Response(200, json={"Result": {"Id": "grp-1"}})
        if action == "CreateAsset":
            body = json.loads(request.content.decode("utf-8"))
            self.created_urls.append(body["URL"])
            return httpx2.Response(200, json={"Result": {"Id": "asset-public-1"}})
        if action == "GetAsset":
            return httpx2.Response(
                200,
                json={
                    "Result": {
                        "Id": "asset-public-1",
                        "Status": self.asset_status,
                        "Name": "Alice",
                        "AssetType": "Image",
                    }
                },
            )
        raise AssertionError(f"unexpected action {action}")


async def _store_formal_png(
    sessions: async_sessionmaker[AsyncSession], bucket: _MemoryBucket, image_bytes: bytes
) -> tuple[str, ObjectLocator]:
    digest = hashlib.sha256(image_bytes).hexdigest()
    async with sessions() as session:
        conn = await ObjectStorageConnectionRepository(session).get()
        assert conn is not None
        formal_key = f"arcreel-materials/sha256/{digest[:2]}/{digest}.png"
        bucket.objects[(BUCKET, formal_key)] = image_bytes
        session.add(
            FormalObject(
                connection_id=conn.id,
                endpoint=conn.endpoint,
                bucket=conn.bucket,
                object_key=formal_key,
                content_digest=digest,
                size=len(image_bytes),
                state="stored",
            )
        )
        await session.commit()
        return digest, ObjectLocator(conn.id, conn.bucket, formal_key)


async def test_supply_priority_formal_object_zero_get_put_and_no_silent_fallback(
    supply_api, bound_db_factory, supply_project, supply_bucket
):
    """对象存储优先：正式对象直签做到 GET=0, PUT=0；故障或收敛时明确报错，绝不静默降级至公网回源。"""
    api, sessions, project, bucket = supply_api, bound_db_factory, supply_project, supply_bucket
    async with sessions() as session:
        with pytest.raises(ExternalImageSupplyUnavailableError):
            await ensure_external_image_supply_ready(session)

    assert api.put(
        "/api/v1/object-storage/public-base-url", json={"public_base_url": "https://pub.example.com"}
    ).is_success
    assert api.put("/api/v1/object-storage/connection", json=S3_CONN).is_success
    assert api.put("/api/v1/object-storage/new-image-target", json={"target": "object_storage"}).is_success

    image_bytes = solid_png_bytes((20, 120, 220), size=(64, 64))
    digest, locator = await _store_formal_png(sessions, bucket, image_bytes)

    bucket.calls.clear()
    load_called = False

    async def _never_read() -> bytes:
        nonlocal load_called
        load_called = True
        return image_bytes

    issued = await issue_external_image_url(
        sessions,
        source=FrozenImageSource(
            content_digest=digest,
            file_ext=".png",
            content_version_id="cv-formal-1",
            formal_locator=locator,
            load_bytes=_never_read,
        ),
        holder_kind="task",
        holder_id="task-direct-1",
        data_root=project.data_root,
    )
    assert issued.mode == "formal_object"
    assert load_called is False
    assert [op for op, _b, _k in bucket.calls if op in ("get", "put")] == []
    assert [op for op, _b, _k in bucket.calls if op == "presign"] == ["presign"]

    bucket.fail_put = True
    relay_dir = DataRootLayout(project.data_root).external_image_relay_dir
    local_bytes = solid_png_bytes((99, 10, 10), size=(32, 32))
    local_digest = hashlib.sha256(local_bytes).hexdigest()
    with pytest.raises(ObjectStorageError):
        await issue_external_image_url(
            sessions,
            source=FrozenImageSource(content_digest=local_digest, file_ext=".png", inline_bytes=local_bytes),
            holder_kind="task",
            holder_id="task-fail-no-fallback",
            data_root=project.data_root,
        )
    bucket.fail_put = False
    assert not relay_dir.exists() or list(relay_dir.iterdir()) == []

    async with sessions() as session:
        conn = await ObjectStorageConnectionRepository(session).get()
        assert conn is not None
        await ObjectStorageConnectionRepository(session).set_relocating(conn.id, delete_remote=False, mode="delete")
        await session.commit()
    with pytest.raises(ObjectStorageRelocatingError):
        await issue_external_image_url(
            sessions,
            source=FrozenImageSource(content_digest=local_digest, file_ext=".png", inline_bytes=local_bytes),
            holder_kind="trial_run",
            holder_id="tr-relocating",
            data_root=project.data_root,
        )
    assert not relay_dir.exists() or list(relay_dir.iterdir()) == []


@pytest.mark.parametrize(("ext", "mime"), [(".mp3", "audio/mpeg"), (".wav", "audio/wav"), (".m4a", "audio/mp4")])
async def test_reference_audio_url_preserves_bytes_and_mime_on_both_relays(
    tmp_path, supply_api, bound_db_factory, supply_project, supply_bucket, ext, mime
):
    audio = tmp_path / f"voice{ext}"
    audio.write_bytes(b"reference audio")
    assert supply_api.put(
        "/api/v1/object-storage/public-base-url", json={"public_base_url": "https://relay.example.com"}
    ).is_success
    async with external_image_url_session(session_factory=bound_db_factory, data_root=supply_project.data_root) as urls:
        public = urlsplit(await urls.issue_url(audio))
        assert public.scheme == "https"
        assert public.hostname == "relay.example.com"
        assert public.path.endswith(ext)
        response = supply_api.get(f"{public.path}?{public.query}")
        assert response.status_code == 200
        assert response.headers["content-type"] == mime
        assert response.content == b"reference audio"
        assert supply_api.get(f"{public.path[:-4]}.png?{public.query}").status_code == 403

    assert supply_api.put("/api/v1/object-storage/connection", json=S3_CONN).is_success
    async with external_image_url_session(session_factory=bound_db_factory, data_root=supply_project.data_root) as urls:
        signed = urlsplit(await urls.issue_url(audio))
        assert signed.scheme == "https"
        assert "X-Amz-Signature" in signed.query
        assert signed.path.endswith(ext)
        key = (BUCKET, signed.path.lstrip("/"))
        assert supply_bucket.objects[key] == b"reference audio"
        assert supply_bucket.content_types[key] == mime


async def test_public_relay_security_boundary_auth_disabled_restart_and_project_deletion(
    supply_api, bound_db_factory, supply_project, monkeypatch
):
    """公网回源独立安全边界：AUTH_ENABLED=false 仍强制校验 token、跨重启与整项目删除存活、篡改/过期/未配置拒绝。"""
    api, sessions, project = supply_api, bound_db_factory, supply_project
    monkeypatch.setenv("AUTH_ENABLED", "false")
    assert api.put(
        "/api/v1/object-storage/public-base-url", json={"public_base_url": "https://relay.example.com"}
    ).is_success

    image_bytes = solid_png_bytes((40, 180, 90), size=(64, 64))
    digest = hashlib.sha256(image_bytes).hexdigest()
    t0 = utc_now()

    issued = await issue_external_image_url(
        sessions,
        source=FrozenImageSource(content_digest=digest, file_ext=".png", inline_bytes=image_bytes),
        holder_kind="task",
        holder_id="task-sec-1",
        data_root=project.data_root,
        now=t0,
    )
    assert issued.mode == "public_relay"
    parsed = urlsplit(issued.url)
    raw_token = parse_qs(parsed.query)["token"][0]
    path = parsed.path

    async with sessions() as session:
        lease = (
            await session.execute(select(ExternalImageLease).where(ExternalImageLease.lease_id == issued.lease_id))
        ).scalar_one()
        assert lease.token_sha256 == hashlib.sha256(raw_token.encode("ascii")).hexdigest()
        assert lease.token_sha256 != raw_token
        assert lease.connection_id is None

    shutil.rmtree(project.get_project_path("demo"))
    with TestClient(_build_test_app(sessions, authenticated=False)) as unauth:
        r1 = unauth.get(f"{path}?token={raw_token}")
        r2 = unauth.get(f"{path}?token={raw_token}")
        h1 = unauth.head(f"{path}?token={raw_token}")
        assert r1.status_code == 200
        assert r1.content == image_bytes
        assert r2.status_code == 200
        assert r2.content == image_bytes
        assert h1.status_code == 200
        assert h1.headers["content-type"].startswith("image/png")
        assert r1.headers["cache-control"] == "private, no-store"
        assert r1.headers["x-content-type-options"] == "nosniff"

        assert unauth.get(path).status_code == 403
        assert unauth.get(f"{path}?token=").status_code == 403
        assert unauth.get(f"{path}?token={raw_token}tampered").status_code == 403
        assert unauth.get(f"/api/v1/external-image-relay/{'0' * 32}.png?token={raw_token}").status_code == 403
        assert unauth.get(f"/api/v1/external-image-relay/demo.png?token={raw_token}").status_code == 403
        assert unauth.get(f"/api/v1/external-image-relay/../../arcreel.db?token={raw_token}").status_code in (403, 404)

    with TestClient(_build_test_app(sessions, authenticated=False)) as restarted:
        after_restart = restarted.get(f"{path}?token={raw_token}")
        assert after_restart.status_code == 200
        assert after_restart.content == image_bytes

        relay_file = DataRootLayout(project.data_root).external_image_relay_dir / f"{issued.lease_id}.png"
        relay_file.write_bytes(b"corrupted-bytes")
        assert restarted.get(f"{path}?token={raw_token}").status_code == 403
        relay_file.write_bytes(image_bytes)
        assert restarted.get(f"{path}?token={raw_token}").status_code == 200

        async with sessions() as session:
            await session.execute(
                update(ExternalImageLease)
                .where(ExternalImageLease.lease_id == issued.lease_id)
                .values(expires_at=utc_now() - timedelta(seconds=1))
            )
            await session.commit()
        assert restarted.get(f"{path}?token={raw_token}").status_code == 403

        async with sessions() as session:
            await session.execute(
                update(ExternalImageLease)
                .where(ExternalImageLease.lease_id == issued.lease_id)
                .values(expires_at=utc_now() + timedelta(hours=12))
            )
            await session.commit()
        assert restarted.get(f"{path}?token={raw_token}").status_code == 200

        clear_resp = api.put("/api/v1/object-storage/public-base-url", json={"public_base_url": None})
        assert clear_resp.status_code == 200, clear_resp.text
        assert clear_resp.json()["public_base_url"] is None
        assert restarted.get(f"{path}?token={raw_token}").status_code == 403


async def test_public_base_url_validation_and_reachability_probe(supply_api, supply_app):
    """公网基址校验、显式 JSON null 回归与可达性自测（禁重定向、限体长、区分自测、不从 Host 推导）。"""
    api, test_app = supply_api, supply_app
    initial = api.get("/api/v1/object-storage/public-base-url")
    assert initial.status_code == 200
    assert initial.json() == {
        "public_base_url": None,
        "active_public_relay_leases": 0,
        "supply_mode": "none",
        "object_storage_configured": False,
    }

    no_url = api.post("/api/v1/object-storage/public-base-url/test", json={"public_base_url": None})
    assert no_url.status_code == 422

    for bad in (
        "example.com",
        "ftp://example.com",
        "https://999.1.2.3",
        "https://user:pass@example.com",
        "https://example.com?a=1",
        "https://example.com#hash",
        "https://example.com/a/../b",
    ):
        resp = api.put("/api/v1/object-storage/public-base-url", json={"public_base_url": bad})
        assert resp.status_code == 422, f"expected 422 for {bad!r}, got {resp.status_code}"

    saved = api.put(
        "/api/v1/object-storage/public-base-url", json={"public_base_url": "HTTPS://ArcReel.Example.com/app/"}
    )
    assert saved.status_code == 200
    assert saved.json()["public_base_url"] == "https://arcreel.example.com/app"
    assert saved.json()["supply_mode"] == "public_relay"

    assert api.get("/api/v1/external-image-relay/ping").status_code == 404
    assert api.get("/api/v1/external-image-relay/ping?challenge=forged").status_code == 404

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=test_app), base_url="https://arcreel.example.com"
    ) as asgi_client:
        ok = await probe_public_base_url("https://arcreel.example.com", http_client=asgi_client)
        assert ok.success is True
        assert ok.self_check_only is True
        assert ok.tested_url == "https://arcreel.example.com/api/v1/external-image-relay/ping"

    with capture_http(assert_all_called=True) as router:
        router.get("https://arcreel.example.com/api/v1/external-image-relay/ping").mock(
            return_value=httpx2.Response(302, headers={"Location": "https://other.example.com/ping"})
        )
        redir = await probe_public_base_url("https://arcreel.example.com")
        assert redir.success is False
        assert redir.error_kind == "redirect_blocked"

    with capture_http(assert_all_called=True) as router:
        router.get("https://arcreel.example.com/api/v1/external-image-relay/ping").mock(
            return_value=httpx2.Response(200, content=b"x" * 5000)
        )
        oversized = await probe_public_base_url("https://arcreel.example.com")
        assert oversized.success is False
        assert oversized.error_kind == "response_too_large"

    with capture_http(assert_all_called=True) as router:
        router.get("https://arcreel.example.com/api/v1/external-image-relay/ping").mock(
            return_value=httpx2.Response(200, json={"ok": True, "service": "other-app"})
        )
        mismatch = await probe_public_base_url("https://arcreel.example.com")
        assert mismatch.success is False
        assert mismatch.error_kind == "mismatch"


async def test_public_relay_retries_cleanup_after_symlink_is_removed(supply_api, bound_db_factory, supply_project):
    assert supply_api.put(
        "/api/v1/object-storage/public-base-url", json={"public_base_url": "https://pub.example.com"}
    ).is_success
    root = supply_project.data_root
    t0 = utc_now()
    data = solid_png_bytes((11, 22, 33))
    issued = await issue_external_image_url(
        bound_db_factory,
        source=FrozenImageSource(content_digest=hashlib.sha256(data).hexdigest(), file_ext=".png", inline_bytes=data),
        holder_kind="task",
        holder_id="retry",
        data_root=root,
        now=t0,
    )
    directory = DataRootLayout(root).external_image_relay_dir
    moved = directory.rename(directory.with_name("moved"))
    directory.symlink_to(moved, target_is_directory=True)
    due = t0 + timedelta(hours=26)
    stats = await sweep_external_image_leases(bound_db_factory, data_root=root, now=due)
    assert stats.public_relays_deleted == 0
    directory.unlink()
    moved.rename(directory)
    file = directory / f"{issued.lease_id}.png"
    assert file.read_bytes() == data
    stats = await sweep_external_image_leases(bound_db_factory, data_root=root, now=due + timedelta(minutes=5))
    assert stats.public_relays_deleted == 1
    assert not file.exists()


async def test_generalized_lease_cleanup_for_task_and_trial_run_and_pre_delete_recheck(
    supply_api, bound_db_factory, supply_project, supply_bucket
):
    """泛化租约清理（按时间参数驱动不 sleep）：确定拒绝/终态满 1h 清理，结果不明/孤儿保留至过期后 1h，删除前复核。"""
    api, sessions, project, bucket = supply_api, bound_db_factory, supply_project, supply_bucket
    assert api.put(
        "/api/v1/object-storage/public-base-url", json={"public_base_url": "https://pub.example.com"}
    ).is_success
    t0 = utc_now()
    img1 = solid_png_bytes((11, 22, 33), size=(32, 32))
    img2 = solid_png_bytes((44, 55, 66), size=(32, 32))
    img3 = solid_png_bytes((77, 88, 99), size=(32, 32))

    l_rejected = await issue_external_image_url(
        sessions,
        source=FrozenImageSource(content_digest=hashlib.sha256(img1).hexdigest(), file_ext=".png", inline_bytes=img1),
        holder_kind="trial_run",
        holder_id="tr-1",
        data_root=project.data_root,
        now=t0,
    )
    await mark_lease_outcome(
        sessions, lease_ids=[l_rejected.lease_id], outcome="rejected", now=t0 + timedelta(minutes=2)
    )

    l_settled = await issue_external_image_url(
        sessions,
        source=FrozenImageSource(content_digest=hashlib.sha256(img2).hexdigest(), file_ext=".png", inline_bytes=img2),
        holder_kind="task",
        holder_id="task-1",
        data_root=project.data_root,
        now=t0,
    )
    await mark_lease_outcome(sessions, holder_key="task:task-1", outcome="settled", now=t0 + timedelta(minutes=5))

    l_ambiguous = await issue_external_image_url(
        sessions,
        source=FrozenImageSource(content_digest=hashlib.sha256(img3).hexdigest(), file_ext=".png", inline_bytes=img3),
        holder_kind="task",
        holder_id="task-ambiguous",
        data_root=project.data_root,
        now=t0,
    )
    await mark_lease_outcome(
        sessions, lease_ids=[l_ambiguous.lease_id], outcome="ambiguous", now=t0 + timedelta(minutes=3)
    )

    relay_dir = DataRootLayout(project.data_root).external_image_relay_dir
    assert (relay_dir / f"{l_rejected.lease_id}.png").is_file()
    assert (relay_dir / f"{l_settled.lease_id}.png").is_file()
    assert (relay_dir / f"{l_ambiguous.lease_id}.png").is_file()

    stats_59m = await sweep_external_image_leases(sessions, data_root=project.data_root, now=t0 + timedelta(minutes=59))
    assert stats_59m.public_relays_deleted == 0

    stats_1h = await sweep_external_image_leases(
        sessions, data_root=project.data_root, now=t0 + timedelta(hours=1, minutes=1)
    )
    assert stats_1h.public_relays_deleted == 2
    assert not (relay_dir / f"{l_rejected.lease_id}.png").exists()
    assert not (relay_dir / f"{l_settled.lease_id}.png").exists()
    assert (relay_dir / f"{l_ambiguous.lease_id}.png").is_file()

    stats_24h30m = await sweep_external_image_leases(
        sessions, data_root=project.data_root, now=t0 + timedelta(hours=24, minutes=30)
    )
    assert stats_24h30m.public_relays_deleted == 0
    assert (relay_dir / f"{l_ambiguous.lease_id}.png").is_file()

    stats_25h = await sweep_external_image_leases(
        sessions, data_root=project.data_root, now=t0 + timedelta(hours=25, minutes=1)
    )
    assert stats_25h.public_relays_deleted == 1
    assert not (relay_dir / f"{l_ambiguous.lease_id}.png").exists()

    assert api.put("/api/v1/object-storage/connection", json=S3_CONN).is_success
    formal_bytes = solid_png_bytes((200, 200, 10), size=(32, 32))
    formal_digest, locator = await _store_formal_png(sessions, bucket, formal_bytes)

    l_formal_a = await issue_external_image_url(
        sessions,
        source=FrozenImageSource(content_digest=formal_digest, file_ext=".png", formal_locator=locator),
        holder_kind="task",
        holder_id="task-formal-a",
        data_root=project.data_root,
        now=t0,
    )
    l_formal_b = await issue_external_image_url(
        sessions,
        source=FrozenImageSource(content_digest=formal_digest, file_ext=".png", formal_locator=locator),
        holder_kind="trial_run",
        holder_id="tr-formal-b",
        data_root=project.data_root,
        now=t0,
    )
    async with sessions() as session:
        assert await holding_object_count(session, locator.connection_id) == 0

    await mark_lease_outcome(
        sessions, lease_ids=[l_formal_a.lease_id], outcome="settled", now=t0 + timedelta(minutes=1)
    )
    stats_partial = await sweep_external_image_leases(
        sessions, data_root=project.data_root, now=t0 + timedelta(hours=1, minutes=5)
    )
    assert stats_partial.formal_refs_released == 1
    assert stats_partial.formal_objects_deleted == 0
    assert (BUCKET, locator.key) in bucket.objects

    await mark_lease_outcome(sessions, lease_ids=[l_formal_b.lease_id], outcome="settled", now=t0 + timedelta(hours=1))
    stats_final = await sweep_external_image_leases(sessions, data_root=project.data_root, now=t0 + timedelta(hours=2))
    assert stats_final.formal_refs_released == 1
    assert stats_final.formal_objects_deleted == 1
    assert (BUCKET, locator.key) not in bucket.objects


async def test_asset_library_ingest_via_public_relay_and_storage_disposal_does_not_harm_public_leases(
    supply_api, bound_db_factory, supply_project
):
    """免对象存储经公网回源完成火山素材库入库闭环；对象存储处置仅计数并清理旧桶租约，绝不误伤公网回源租约。"""
    api, sessions, project = supply_api, bound_db_factory, supply_project
    account_id = await _add_account(sessions)
    image_a = solid_png_bytes((220, 40, 40), size=(64, 64))
    image_b = solid_png_bytes((40, 40, 220), size=(64, 64))

    resp = api.post(
        "/api/v1/projects/demo/upload/character?name=Alice", files={"file": ("alice.png", image_a, "image/png")}
    )
    assert resp.status_code == 200

    panel0 = api.get(LINKS, params={"resource_type": "characters", "resource_id": "Alice"}).json()
    assert panel0["object_storage_configured"] is False
    assert panel0["external_image_url_ready"] is False
    assert panel0["external_image_url_mode"] == "none"
    assert (
        api.post(
            LINKS, json={"resource_type": "characters", "resource_id": "Alice", "account_id": account_id}
        ).status_code
        == 422
    )

    assert api.put(
        "/api/v1/object-storage/public-base-url", json={"public_base_url": "https://pub.example.com"}
    ).is_success
    panel1 = api.get(LINKS, params={"resource_type": "characters", "resource_id": "Alice"}).json()
    assert panel1["object_storage_configured"] is False
    assert panel1["external_image_url_ready"] is True
    assert panel1["external_image_url_mode"] == "public_relay"

    public_job = api.post(LINKS, json={"resource_type": "characters", "resource_id": "Alice", "account_id": account_id})
    assert public_job.status_code == 202
    public_link_id = public_job.json()["id"]

    t0 = utc_now()
    control = _FakeVolcControl(asset_status="Active")
    with capture_http() as router:
        router.post(VOLC_HOST).mock(side_effect=control)
        await ingest.run_once(sessions, now=t0, data_root=project.data_root)

    assert len(control.created_urls) == 1
    submitted_url = control.created_urls[0]
    assert submitted_url.startswith("https://pub.example.com/api/v1/external-image-relay/")
    parsed = urlsplit(submitted_url)
    with TestClient(_build_test_app(sessions, authenticated=False)) as unauth:
        fetched = unauth.get(f"{parsed.path}?{parsed.query}")
        assert fetched.status_code == 200
        assert fetched.content == image_a

        assert api.put("/api/v1/object-storage/connection", json=S3_CONN).is_success
        assert (
            api.post(
                "/api/v1/projects/demo/upload/character?name=Alice",
                files={"file": ("alice2.png", image_b, "image/png")},
            ).status_code
            == 200
        )
        s3_job = api.post(LINKS, json={"resource_type": "characters", "resource_id": "Alice", "account_id": account_id})
        assert s3_job.status_code == 202
        s3_link_id = s3_job.json()["id"]

        with capture_http() as router:
            router.post(VOLC_HOST).mock(side_effect=_FakeVolcControl(asset_status="Processing"))
            await ingest.run_once(sessions, now=t0 + timedelta(seconds=10), data_root=project.data_root)

        conn_envelope = api.get("/api/v1/object-storage/connection").json()
        assert conn_envelope["pending_ingest_tasks"] == 1

        del_resp = api.delete("/api/v1/object-storage/connection?delete_remote_objects=true")
        assert del_resp.status_code == 200

        async with sessions() as session:
            public_link = await session.get(ProviderAssetLink, public_link_id)
            s3_link = await session.get(ProviderAssetLink, s3_link_id)
            assert public_link is not None
            assert public_link.state == "processing"
            assert s3_link is not None
            assert s3_link.state == "failed"
            assert s3_link.error_code == "object_storage_changed"

        assert unauth.get(f"{parsed.path}?{parsed.query}").status_code == 200
        with capture_http() as router:
            router.post(VOLC_HOST).mock(side_effect=control)
            await ingest.run_once(sessions, now=t0 + timedelta(minutes=10), data_root=project.data_root)
        async with sessions() as session:
            public_link = await session.get(ProviderAssetLink, public_link_id)
            assert public_link is not None
            assert public_link.state == "active"

        await ingest.run_once(sessions, now=t0 + timedelta(hours=2), data_root=project.data_root)
        assert unauth.get(f"{parsed.path}?{parsed.query}").status_code == 403
        relay_dir = DataRootLayout(project.data_root).external_image_relay_dir
        assert list(relay_dir.iterdir()) == []


async def test_public_relay_rejects_non_ascii_token_and_ping_challenge_without_500(
    supply_api, bound_db_factory, supply_project
):
    """非 ASCII token 与 ping challenge 必须统一返回 403 / 404，绝不触发 500。"""
    api, sessions, project = supply_api, bound_db_factory, supply_project
    assert api.put(
        "/api/v1/object-storage/public-base-url", json={"public_base_url": "https://pub.example.com"}
    ).is_success

    image = solid_png_bytes((22, 33, 44), size=(32, 32))
    issued = await issue_external_image_url(
        sessions,
        source=FrozenImageSource(
            content_digest=hashlib.sha256(image).hexdigest(),
            file_ext=".png",
            inline_bytes=image,
        ),
        holder_kind="task",
        holder_id="non-ascii-check",
        data_root=project.data_root,
    )
    path = urlsplit(issued.url).path
    with TestClient(_build_test_app(sessions, authenticated=False)) as unauth:
        assert unauth.get(f"{path}?token=中文token").status_code == 403
        assert unauth.get("/api/v1/external-image-relay/ping?challenge=中文").status_code == 404


async def test_public_base_url_probe_rejects_spoofed_challenge_echo_and_compressed_body():
    """外部服务仅回显 challenge 的 SHA-256 或返回压缩响应时，自测必须拒绝。"""
    with capture_http(assert_all_called=True) as router:

        def _spoof(request: httpx2.Request) -> httpx2.Response:
            challenge = request.url.params.get("challenge", "")
            return httpx2.Response(
                200,
                json={
                    "ok": True,
                    "service": "arcreel-external-image-relay",
                    "challenge_sha256": hashlib.sha256(challenge.encode("ascii")).hexdigest(),
                },
            )

        router.get("https://arcreel.example.com/api/v1/external-image-relay/ping").mock(side_effect=_spoof)
        spoofed = await probe_public_base_url("https://arcreel.example.com")
        assert spoofed.success is False
        assert spoofed.error_kind == "mismatch"

    with capture_http(assert_all_called=True) as router:
        router.get("https://arcreel.example.com/api/v1/external-image-relay/ping").mock(
            return_value=httpx2.Response(
                200,
                headers={"Content-Encoding": "gzip"},
                content=gzip.compress(b'{"ok":true}'),
            )
        )
        compressed = await probe_public_base_url("https://arcreel.example.com")
        assert compressed.success is False
        assert compressed.error_kind == "mismatch"
        assert compressed.error_code == "CompressedResponseRejected"


async def test_frozen_image_source_does_not_drift_when_project_remote_version_changes(
    supply_api, bound_db_factory, supply_project, supply_bucket, tmp_path
):
    """同摘要时可直签原图；原图换版后，冻结来源必须仍提供旧字节。"""
    from lib.backends.input_limits import reference_image_sources
    from lib.config.repository import SystemSettingRepository
    from lib.material.external_image_supply import resolve_frozen_image_source_for_path
    from lib.material.formal_objects import MATERIAL_STORAGE_TARGET_SETTING

    api, sessions, project = supply_api, bound_db_factory, supply_project
    assert api.put("/api/v1/object-storage/connection", json=S3_CONN).is_success
    async with sessions() as session:
        await SystemSettingRepository(session).set(MATERIAL_STORAGE_TARGET_SETTING, "object_storage")
        await session.commit()

    image_v1 = solid_png_bytes((10, 20, 30), size=(32, 32))
    image_v2 = solid_png_bytes((200, 100, 50), size=(32, 32))
    v1_sha = hashlib.sha256(image_v1).hexdigest()

    first = upload(api, image_v1)
    assert first.status_code == 200, first.text
    orig_path = project.get_project_path("demo") / first.json()["path"]
    frozen_copy = tmp_path / "0000-character_sheet.png"
    frozen_copy.write_bytes(image_v1)
    with reference_image_sources({frozen_copy: orig_path}):
        matching = await resolve_frozen_image_source_for_path(frozen_copy, session_factory=sessions)
    assert matching.formal_locator is not None
    assert matching.content_digest == v1_sha

    second = upload(api, image_v2)
    assert second.status_code == 200, second.text
    assert second.json()["path"] == first.json()["path"]
    current = await resolve_frozen_image_source_for_path(orig_path, session_factory=sessions)
    assert current.formal_locator is not None
    assert current.content_digest == hashlib.sha256(image_v2).hexdigest()
    assert supply_bucket.objects[(BUCKET, current.formal_locator.key)] == image_v2

    with reference_image_sources({frozen_copy: orig_path}):
        source = await resolve_frozen_image_source_for_path(frozen_copy, session_factory=sessions)

    assert source.content_digest == v1_sha
    assert source.formal_locator is None
    assert source.inline_bytes == image_v1
    frozen_copy.unlink()
    with reference_image_sources({frozen_copy: orig_path}), pytest.raises(FileNotFoundError):
        await resolve_frozen_image_source_for_path(frozen_copy, session_factory=sessions)


@pytest.mark.parametrize(
    ("action", "unknown", "expected"),
    [("CreateAsset", True, "uncertain"), ("CreateAsset", False, "failed"), ("ListAssetGroups", False, "failed")],
)
async def test_ingest_persists_error_before_lease_write(
    supply_api, bound_db_factory, supply_project, monkeypatch, action, unknown, expected
):
    api = supply_api
    account = await _add_account(bound_db_factory)
    assert api.put(
        "/api/v1/object-storage/public-base-url", json={"public_base_url": "https://pub.example.com"}
    ).is_success
    image = solid_png_bytes((3, 4, 5), size=(32, 32))
    assert api.post(
        "/api/v1/projects/demo/upload/character?name=Alice", files={"file": ("alice.png", image, "image/png")}
    ).is_success
    job = api.post(LINKS, json={"resource_type": "characters", "resource_id": "Alice", "account_id": account})
    assert job.status_code == 202
    control = _FakeVolcControl()

    def respond(request):
        if request.url.params.get("Action") == action:
            if unknown:
                raise httpx2.ReadTimeout("read timed out", request=request)
            return httpx2.Response(
                403, json={"ResponseMetadata": {"Error": {"Code": "AccessDenied", "Message": "denied"}}}
            )
        return control(request)

    observed = []

    async def fail_write(*args, **kwargs):
        async with bound_db_factory() as session:
            observed.append((await session.get(ProviderAssetLink, job.json()["id"])).state)
        raise RuntimeError("fixture write failure")

    monkeypatch.setattr(ingest, "mark_lease_outcome", fail_write)
    with capture_http() as router:
        router.post(VOLC_HOST).mock(side_effect=respond)
        await ingest.run_once(bound_db_factory, data_root=supply_project.data_root)
    assert observed == [expected]
    async with bound_db_factory() as session:
        assert (await session.get(ProviderAssetLink, job.json()["id"])).state == expected


async def test_public_relay_cannot_reactivate_cleaned_lease(supply_api, bound_db_factory, supply_project, monkeypatch):
    import asyncio
    import os
    import threading

    assert supply_api.put(
        "/api/v1/object-storage/public-base-url", json={"public_base_url": "https://pub.example.com"}
    ).is_success
    relay_dir = DataRootLayout(supply_project.data_root).external_image_relay_dir
    write_started = threading.Event()
    resume_write = threading.Event()
    real_replace = os.replace

    def paused_replace(src, dst):
        real_replace(src, dst)
        if Path(dst).parent == relay_dir:
            write_started.set()
            assert resume_write.wait(timeout=5)

    monkeypatch.setattr(os, "replace", paused_replace)
    data = b"fixture"
    t0 = utc_now()
    issue_task = asyncio.create_task(
        issue_external_image_url(
            bound_db_factory,
            source=FrozenImageSource(
                content_digest=hashlib.sha256(data).hexdigest(), file_ext=".png", inline_bytes=data
            ),
            holder_kind="task",
            holder_id="stale",
            data_root=supply_project.data_root,
            now=t0,
        )
    )
    try:
        assert await asyncio.to_thread(write_started.wait, 5)
        swept = await sweep_external_image_leases(
            bound_db_factory,
            now=t0 + timedelta(hours=1),
            data_root=supply_project.data_root,
        )
        assert swept.public_relays_deleted == 1
    finally:
        resume_write.set()
    with pytest.raises(ExternalImageSupplyUnavailableError):
        await issue_task
    assert not list(relay_dir.iterdir())
    async with bound_db_factory() as session:
        assert (await session.scalars(select(ExternalImageLease.state))).one() == "cleaned"


@pytest.mark.parametrize("use_s3", [False, True])
async def test_lease_ttl_starts_at_signing(
    supply_api, bound_db_factory, supply_project, supply_bucket, monkeypatch, use_s3
):
    from lib.material import external_image_supply as supply

    if use_s3:
        assert supply_api.put("/api/v1/object-storage/connection", json=S3_CONN).is_success
    else:
        assert supply_api.put(
            "/api/v1/object-storage/public-base-url", json={"public_base_url": "https://pub.example.com"}
        ).is_success
    prepared_at = utc_now()
    signed_at = prepared_at + timedelta(minutes=7)
    times = iter((prepared_at, signed_at))
    monkeypatch.setattr(supply, "utc_now", lambda: next(times))
    data = b"fixture"
    ttl = timedelta(hours=1)
    issued = await issue_external_image_url(
        bound_db_factory,
        source=FrozenImageSource(content_digest=hashlib.sha256(data).hexdigest(), file_ext=".png", inline_bytes=data),
        holder_kind="task",
        holder_id="slow",
        data_root=supply_project.data_root,
        ttl=ttl,
    )
    assert issued.expires_at == signed_at + ttl
    async with bound_db_factory() as session:
        lease = (await session.scalars(select(ExternalImageLease))).one()
        assert lease.signed_at == signed_at.replace(tzinfo=None)
        assert lease.expires_at == (signed_at + ttl).replace(tzinfo=None)


async def test_public_probe_handles_parser_recursion_error():
    deeply_nested = b"[" * 2000 + b"]" * 2000
    assert len(deeply_nested) < 4096
    with capture_http() as router:
        router.get("https://pub.example.com/api/v1/external-image-relay/ping").mock(
            return_value=httpx2.Response(200, content=deeply_nested)
        )
        result = await probe_public_base_url("https://pub.example.com")
    assert result.success is False
    assert result.error_kind == "mismatch"
    assert result.error_code in {"UnexpectedResponse", "InstanceMismatch"}
