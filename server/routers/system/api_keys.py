"""
API Key 管理路由

提供 API Key 的创建、列表查询和删除接口。
"""

import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from lib.db import async_session_factory
from lib.db.repositories.api_key_repository import ApiKeyRepository
from server.http.auth import (
    API_KEY_PREFIX,
    CurrentUser,
    CurrentUserInfo,
    hash_api_key,
    invalidate_api_key_cache,
    reject_embedded_agent,
)
from server.http.i18n import Translator

router = APIRouter()


def _require_jwt_auth(user: CurrentUserInfo, _t: Callable[..., str]) -> None:
    """确保请求通过 JWT 认证（非 API Key）。API Key 管理操作不允许由 API Key 本身执行，内嵌 Agent 令牌由路由守卫拒绝。"""
    if user.sub.startswith("apikey:"):
        raise HTTPException(status_code=403, detail=_t("jwt_auth_required"))


API_KEY_DEFAULT_EXPIRY_DAYS = 30


def _generate_api_key() -> str:
    """生成格式为 arc-<32位随机字符> 的 API Key。"""
    random_part = secrets.token_hex(16)
    return f"{API_KEY_PREFIX}{random_part}"


def _default_expires_at() -> datetime:
    return datetime.now(UTC) + timedelta(days=API_KEY_DEFAULT_EXPIRY_DAYS)


class CreateApiKeyRequest(BaseModel):
    name: str
    expires_days: int | None = Field(None, ge=0)


class CreateApiKeyResponse(BaseModel):
    id: int
    name: str
    key: str
    key_prefix: str
    created_at: str
    expires_at: str | None


class ApiKeyInfo(BaseModel):
    id: int
    name: str
    key_prefix: str
    created_at: str
    expires_at: str | None
    last_used_at: str | None


@router.post("/api-keys", status_code=201, dependencies=[Depends(reject_embedded_agent)])
async def create_api_key(
    body: CreateApiKeyRequest,
    user: CurrentUser,
    _t: Translator,
) -> CreateApiKeyResponse:
    """创建新 API Key。完整 key 仅在响应中出现一次，之后无法再查看。"""
    _require_jwt_auth(user, _t)
    key = _generate_api_key()
    key_hash = hash_api_key(key)
    key_prefix = key[:8]

    if body.expires_days == 0:
        expires_at: datetime | None = None
    elif body.expires_days is not None:
        expires_at = datetime.now(UTC) + timedelta(days=body.expires_days)
    else:
        expires_at = _default_expires_at()

    try:
        async with async_session_factory() as session, session.begin():
            repo = ApiKeyRepository(session)
            row = await repo.create(
                name=body.name,
                key_hash=key_hash,
                key_prefix=key_prefix,
                expires_at=expires_at,
            )
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail=_t("api_key_name_exists", name=body.name)) from exc

    return CreateApiKeyResponse(
        id=row["id"],
        name=row["name"],
        key=key,
        key_prefix=row["key_prefix"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
    )


@router.get("/api-keys", dependencies=[Depends(reject_embedded_agent)])
async def list_api_keys(
    user: CurrentUser,
    _t: Translator,
) -> list[ApiKeyInfo]:
    """查询所有 API Key 的元数据（不含完整 key）。"""
    _require_jwt_auth(user, _t)
    async with async_session_factory() as session, session.begin():
        repo = ApiKeyRepository(session)
        rows = await repo.list_all()

    return [ApiKeyInfo(**row) for row in rows]


@router.delete("/api-keys/{key_id}", status_code=204, dependencies=[Depends(reject_embedded_agent)])
async def delete_api_key(
    key_id: int,
    user: CurrentUser,
    _t: Translator,
) -> None:
    """删除（吊销）指定 API Key，并立即清除内存缓存。"""
    _require_jwt_auth(user, _t)
    async with async_session_factory() as session, session.begin():
        repo = ApiKeyRepository(session)
        row = await repo.get_by_id(key_id)
        if row is None:
            raise HTTPException(status_code=404, detail=_t("api_key_not_found", key_id=key_id))
        key_hash = row["key_hash"]
        invalidate_api_key_cache(key_hash)
        deleted = await repo.delete(key_id)

    if not deleted:
        raise HTTPException(status_code=404, detail=_t("api_key_not_found", key_id=key_id))
