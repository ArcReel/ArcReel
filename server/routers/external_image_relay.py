"""实例公网单文件短时回源只读路由（独立安全边界，见 ``docs/adr/0131``）。

本路由故意不挂载 ``get_current_user``，也不调用 ``verify_download_token`` 或读取 ``AUTH_ENABLED``：
- 即使关闭登录认证（``AUTH_ENABLED=false``），访问单文件也必须严格携带与租约 SHA-256 摘要匹配的高熵随机 token；
- 未在设置页显式配置实例公网访问地址时直接拒绝（403）；
- 不接受项目名或路径参数、不可枚举，统一对缺失/错误/过期/摘要不匹配的请求返回 403；
- ``GET /api/v1/external-image-relay/ping`` 仅响应本进程发起的一次性可达性探测 challenge，平时返回 404。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from lib.db import get_async_session
from lib.material.external_image_supply import verify_and_read_public_relay
from lib.material.public_relay_probe import PING_SERVICE_ID, verify_ping_challenge
from lib.project.project_manager import get_project_manager

router = APIRouter(prefix="/external-image-relay", tags=["External Image Relay"])

_SECURITY_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}


@router.get("/ping", include_in_schema=False)
async def ping_external_image_relay(
    challenge: str | None = Query(default=None, max_length=128),
) -> dict[str, object]:
    """仅供本实例发起的实例公网访问地址可达性自测握手，未命中有效 challenge 一律返回 404。"""
    digest = verify_ping_challenge(challenge)
    if digest is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return {
        "ok": True,
        "service": PING_SERVICE_ID,
        "challenge_sha256": digest,
    }


@router.get("/{filename}", include_in_schema=False)
async def get_external_image_relay_file(
    filename: str,
    token: str | None = Query(default=None, max_length=256),
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    """只读返回单条有效租约对应的冻结图片字节；支持有效期内重复拉取。"""
    status, payload = await verify_and_read_public_relay(
        session,
        filename=filename,
        token=token,
        data_root=get_project_manager().data_root,
    )
    if status != "ok" or payload is None:
        raise HTTPException(status_code=403, detail="Forbidden")
    return Response(
        content=payload.data,
        media_type=payload.content_type,
        headers={
            **_SECURITY_HEADERS,
            "Content-Length": str(payload.size_bytes),
        },
    )


@router.head("/{filename}", include_in_schema=False)
async def head_external_image_relay_file(
    filename: str,
    token: str | None = Query(default=None, max_length=256),
    session: AsyncSession = Depends(get_async_session),
) -> Response:
    """支持外部供应商在拉取前做 HEAD 探查，执行与 GET 完全一致的鉴权与完整性校验。"""
    status, payload = await verify_and_read_public_relay(
        session,
        filename=filename,
        token=token,
        data_root=get_project_manager().data_root,
    )
    if status != "ok" or payload is None:
        raise HTTPException(status_code=403, detail="Forbidden")
    return Response(
        content=b"",
        media_type=payload.content_type,
        headers={
            **_SECURITY_HEADERS,
            "Content-Length": str(payload.size_bytes),
        },
    )
