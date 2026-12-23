"""预置与自定义供应商路由共用的连通性检查响应模型。"""

from pydantic import BaseModel

from lib.backends.connectivity import ConnectivityErrorCode, ConnectivityOperation, ConnectivityResult
from lib.telemetry.client import telemetry


class ConnectivityCheckResponse(BaseModel):
    """统一的凭证连通性结构化诊断响应（预置与自定义供应商共用）。"""

    success: bool
    operation: ConnectivityOperation | None = None
    latency_ms: int | None = None
    error_code: ConnectivityErrorCode | None = None
    message: str


def connectivity_response_from_result(
    result: ConnectivityResult, *, url: str | None, provider: str | None = None
) -> ConnectivityCheckResponse:
    telemetry.provider_tested(
        "connectivity", result.success, result.error_code, result.latency_ms, provider=provider, url=url
    )
    return ConnectivityCheckResponse(
        success=result.success,
        operation=result.operation,
        latency_ms=result.latency_ms,
        error_code=result.error_code,
        message=result.message,
    )
