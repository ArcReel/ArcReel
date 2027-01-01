"""Vidu (生数科技) 共享工具模块。

供 image_backends / video_backends / providers router 复用。包含：
- VIDU_BASE_URL — Vidu 开放平台 API 基础 URL
- resolve_vidu_api_key — API Key 解析（缺失即 raise，不走 env fallback）
- create_vidu_client — 经出站目的地校验的 httpx2.AsyncClient 工厂
- image_to_data_uri — 本地图片 → base64 data URI（API 限制 body ≤20MB）
- fetch_vidu_task / is_vidu_done / vidu_failure_reason / extract_vidu_url — 任务轮询工具
- VIDU_RETRYABLE_ERRORS — Vidu HTTPX 瞬态错误集合（仅 NetworkError / TimeoutException）
- VIDU_MAX_BODY_BYTES / assert_vidu_body_size — 20MB 请求体上限校验
- safe_body_for_log — 日志输出白名单视图（避免泄漏 base64 图片或意外字段）
- probe_vidu_connection — 连接测试
"""

import json
from collections.abc import Mapping
from pathlib import Path

import httpx2

from lib.backends.artifact_download_guard import artifact_http_client
from lib.backends.data_uri import image_to_data_uri as _image_to_data_uri
from lib.backends.external_image_inputs import ExternalImageUrlSession
from lib.backends.http_status_errors import InvalidProviderResponseError, raise_for_status_redacted
from lib.backends.transport_layer import TransportLayer
from lib.infra.logging_utils import redact_diagnostic_text
from lib.infra.retry import BASE_RETRYABLE_ERRORS

VIDU_BASE_URL = "https://api.vidu.cn/ent/v2"

VIDU_RETRYABLE_ERRORS: tuple[type[Exception], ...] = (
    *BASE_RETRYABLE_ERRORS,
    httpx2.NetworkError,
    httpx2.TimeoutException,
)

VIDU_MAX_BODY_BYTES = 18 * 1024 * 1024

_IMAGE_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


def resolve_vidu_api_key(api_key: str | None = None) -> str:
    if api_key is None or not api_key.strip():
        raise ValueError("请到系统配置页填写 Vidu API Key")
    return api_key.strip()


def create_vidu_client(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout: float = 60.0,
    transport_layer: TransportLayer | None = None,
) -> httpx2.AsyncClient:
    """创建带 Authorization 头、经出站目的地校验的 ``httpx2.AsyncClient``。"""
    token = resolve_vidu_api_key(api_key)
    return artifact_http_client(
        base_url=base_url or VIDU_BASE_URL,
        headers={
            "Authorization": f"Token {token}",
            "Content-Type": "application/json",
        },
        timeout=timeout,
        transport_layer=transport_layer,
    )


def image_to_data_uri(image_path: Path) -> str:
    """本地图片 → base64 data URI（Vidu 接受 URL 或 data URI；走 data URI 免依赖文件服务）。"""
    return _image_to_data_uri(image_path, _IMAGE_MIME_TYPES)


_SAFE_LOG_KEYS: frozenset[str] = frozenset(
    {"model", "duration", "resolution", "aspect_ratio", "seed", "audio", "off_peak"}
)


def safe_body_for_log(body: dict) -> dict:
    """生成安全的日志视图：仅保留白名单字段 + prompt 截断 + images、sounds 仅计数。"""
    view: dict = {k: body[k] for k in _SAFE_LOG_KEYS if k in body}
    if "prompt" in body:
        prompt = body["prompt"] or ""
        view["prompt"] = prompt[:120] + ("…" if len(prompt) > 120 else "")
    for key in ("images", "sounds"):
        items = body.get(key) or []
        if items:
            view[key] = f"<{len(items)} data uri>"
    return view


def assert_vidu_body_size(body: dict) -> None:
    """Vidu 单次请求体硬上限 20MB；这里在序列化后估算并提前拒绝（留 2MB 余量）。"""
    encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if len(encoded) > VIDU_MAX_BODY_BYTES:
        raise ValueError(
            f"Vidu 请求体大小 {len(encoded) / 1024 / 1024:.1f}MB 超过上限 "
            f"{VIDU_MAX_BODY_BYTES / 1024 / 1024:.0f}MB（base64 编码自带 ~33% 膨胀，"
            f"请减少参考图数量或压缩图片后重试）。"
        )


_DONE_STATE = "success"
_FAILED_STATE = "failed"


async def fetch_vidu_task(
    client: httpx2.AsyncClient, task_id: str, *, url_session: ExternalImageUrlSession | None = None
) -> dict:
    """查询 Vidu 任务状态（GET /tasks/{id}/creations）。"""
    resp = await client.get(f"/tasks/{task_id}/creations")
    raise_for_status_redacted(resp)
    task = resp.json()
    if url_session is not None and task.get("state") in (_DONE_STATE, _FAILED_STATE):
        url_session.mark_settled()
    return task


def is_vidu_done(payload: dict) -> bool:
    return payload.get("state") == _DONE_STATE


def vidu_failure_reason(payload: dict) -> str | None:
    if payload.get("state") == _FAILED_STATE:
        err = payload.get("err_code") or "unknown"
        return f"Vidu 任务失败: err_code={err}"
    return None


def extract_vidu_url(payload: dict) -> str:
    """从 success 响应中提取生成物 URL。"""
    creations = payload.get("creations") or []
    if not creations:
        raise InvalidProviderResponseError(f"Vidu 任务无 creations: task_id={payload.get('id')}", body=payload)
    url = creations[0].get("url")
    if not url:
        raise InvalidProviderResponseError(f"Vidu creations[0].url 为空: task_id={payload.get('id')}", body=payload)
    return url


class ViduProbeStatusError(RuntimeError):
    """Vidu 连通性探针收到非预期 HTTP 状态码；保留 ``status_code`` 供统一诊断层分类。"""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


def probe_vidu_connection(config: Mapping[str, str], *, timeout_seconds: float = 10.0) -> None:
    """通过查询不存在的 task id 验证 Vidu API Key。

    Vidu 无 list-models 端点，借助 ``GET /tasks/<bogus>/creations`` 校验认证。
    Vidu 服务端把 task id 当作整数解析，必须传数字字符串；非数字会在 auth 检查
    之前返回 400 CODEC parse error，让连接测试始终失败。

    采用白名单：凭证有效时返回 404（task 不存在）；401/403 视为凭证无效；
    其他状态码（含 5xx）一律视为不可判定，抛错避免误判成功。
    """
    from lib.backends.probe_clients import validate_probe_base_url

    api_key = resolve_vidu_api_key(config.get("api_key"))
    base_url = validate_probe_base_url((config.get("base_url") or VIDU_BASE_URL).strip()).rstrip("/")
    headers = {"Authorization": f"Token {api_key}"}
    with httpx2.Client(timeout=timeout_seconds) as client:
        resp = client.get(f"{base_url}/tasks/0/creations", headers=headers)
    if resp.status_code == 404:
        return
    if resp.status_code in (401, 403):
        raise ViduProbeStatusError(resp.status_code, f"HTTP {resp.status_code}: 凭证无效")
    body_preview = redact_diagnostic_text(resp.text)[:200]
    raise ViduProbeStatusError(resp.status_code, f"HTTP {resp.status_code}: 连接测试无法判定（{body_preview}）")
