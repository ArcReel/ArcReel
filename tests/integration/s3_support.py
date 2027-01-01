import io
from typing import Any

import pytest
from botocore.exceptions import EndpointConnectionError

from tests.fakes import s3_client_error, use_object_storage_sdk


class MemoryS3:
    """多桶内存 S3 客户端替身，记录全部网络操作并支持故障与字节篡改注入。"""

    etag = '"etag"'

    def __init__(self, *, store_content_type: bool = True, record_presign_method: bool = True) -> None:
        self.store_content_type = store_content_type
        self.record_presign_method = record_presign_method
        self.objects: dict[tuple[str, str], bytes] = {}
        self.content_types: dict[tuple[str, str], str | None] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.unreachable_buckets: set[str] = set()
        self.denied_get_keys: set[str] = set()
        self.fail_get_keys: set[str] = set()
        self.unreachable_get_keys: set[str] = set()

    def _record(self, op: str, bucket: str, key: str) -> None:
        self.calls.append((op, bucket, key))
        if bucket in self.unreachable_buckets or (op == "get" and key in self.unreachable_get_keys):
            raise EndpointConnectionError(endpoint_url=f"https://{bucket}.unreachable.invalid")

        if op == "get" and key in self.fail_get_keys:
            raise s3_client_error(503, "ServiceUnavailable", "injected get failure")
        if op == "get" and key in self.denied_get_keys:
            raise s3_client_error(403, "AccessDenied")

    def head_bucket(self, *, Bucket: str) -> dict[str, Any]:
        self._record("head_bucket", Bucket, "")
        return {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None) -> dict[str, Any]:
        self._record("put", Bucket, Key)
        self.objects[(Bucket, Key)] = Body
        if self.store_content_type:
            self.content_types[(Bucket, Key)] = ContentType
        return {"ETag": self.etag}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._record("head", Bucket, Key)
        if (Bucket, Key) not in self.objects:
            raise s3_client_error(404, "NoSuchKey")
        return {
            "ContentLength": len(self.objects[(Bucket, Key)]),
            "ETag": self.etag,
            "ContentType": self.content_types.get((Bucket, Key)),
        }

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._record("get", Bucket, Key)
        if (Bucket, Key) not in self.objects:
            raise s3_client_error(404, "NoSuchKey")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._record("delete", Bucket, Key)
        self.objects.pop((Bucket, Key), None)
        return {}

    def generate_presigned_url(self, client_method: str, *, Params: dict[str, Any], ExpiresIn: int) -> str:
        op = f"presign:{client_method}" if self.record_presign_method else "presign"
        self._record(op, Params["Bucket"], Params["Key"])
        return f"https://{Params['Bucket']}.example/{Params['Key']}?expires={ExpiresIn}"


def use_memory_s3(
    monkeypatch: pytest.MonkeyPatch, *, store_content_type: bool = True, record_presign_method: bool = True
) -> MemoryS3:
    memory = MemoryS3(store_content_type=store_content_type, record_presign_method=record_presign_method)
    use_object_storage_sdk(monkeypatch, lambda _config: memory)
    return memory
