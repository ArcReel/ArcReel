"""项目与全局资产库远端存储测试共用的 S3 替身、请求和数据库查询。"""

from fastapi.testclient import TestClient
from sqlalchemy import select

from lib.db.models.object_storage import FormalObject, FormalObjectRef
from tests.fakes import s3_client_error
from tests.integration.s3_support import MemoryS3


class MemoryBucket(MemoryS3):
    etag = "etag"

    def __init__(self) -> None:
        super().__init__(store_content_type=False)
        self.fail: set[str] = set()

    def _record(self, op: str, bucket: str, key: str) -> None:
        super()._record(op, bucket, key)
        if op in self.fail:
            raise s3_client_error(503, "ServiceUnavailable")

    def stored_keys(self) -> list[str]:
        return sorted(key for _bucket, key in self.objects)


def upload(api: TestClient, content: bytes, project_name: str = "demo"):
    return api.post(
        f"/api/v1/projects/{project_name}/upload/character?name=Alice",
        files={"file": ("alice.png", content, "image/png")},
    )


async def objects(sessions) -> list[FormalObject]:
    async with sessions() as session:
        return list((await session.execute(select(FormalObject).order_by(FormalObject.id))).scalars())


async def refs(sessions) -> list[FormalObjectRef]:
    async with sessions() as session:
        return list((await session.execute(select(FormalObjectRef).order_by(FormalObjectRef.id))).scalars())


def cleanup(api: TestClient) -> dict[str, int]:
    resp = api.post("/api/v1/object-storage/work-cache/cleanup", json={})
    assert resp.status_code == 200, resp.text
    return resp.json()


def upload_sheet(api: TestClient, content: bytes) -> None:
    response = upload(api, content)
    assert response.status_code == 200, response.text
