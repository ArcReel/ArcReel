"""从已保存的连接配置构造对象存储配置。"""

from lib.db.models.object_storage import ObjectStorageConnection
from lib.object_storage.client import ObjectStorageConfig


def config_from_connection(conn: ObjectStorageConnection) -> ObjectStorageConfig:
    return ObjectStorageConfig(
        kind=conn.kind,
        region=conn.region,
        endpoint=conn.endpoint,
        bucket=conn.bucket,
        access_key_id=conn.access_key_id,
        secret_access_key=conn.secret_access_key,
        addressing_style=conn.addressing_style,
    )
