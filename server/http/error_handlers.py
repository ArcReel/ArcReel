"""app 级异常处理器：异常→状态码→detail 映射的单点。

路由函数体只保留 happy path，领域异常与 lib 层异常在此统一完成：

- 状态码映射（``ApiError`` 自带；lib 异常按类型固定）
- 按请求 ``Accept-Language`` 翻译（复用 ``get_translator``），供应商与模型 ID 换成显示名
- 脱敏：除 i18n key 显式声明的 params 外，异常消息一律不回传客户端——
  ``FileNotFoundError`` / 未预期异常的 ``str(exc)`` 可能含服务器绝对路径，只进日志

渐进迁移：仍自行 try/except 的路由不受影响（异常不会传播到这里）；
迁移一个端点 = 删掉它的 except 阶梯，让异常自然传播。
"""

import logging
from collections.abc import Callable, Sequence

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from lib.backends.image_errors import AgentImageUnavailableError
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.catalog.errors import ModelNotInCatalogError
from lib.generation.asset_admission import AssetResourceBusy
from lib.generation.generation_queue import ActiveTaskRequestConflict
from lib.generation.generation_queue_client import TaskSpecValidationError
from lib.generation.task_failure import failure_message_key
from lib.i18n import render_generation_input_error, render_message
from lib.infra.api_errors import ApiError, ConflictError, UnprocessableError
from lib.project.project_migration_failure import MIGRATION_FAILURE_CODE, UnsupportedProjectSchemaError
from lib.script.script_editor import ScriptEditError
from server.http.i18n import get_translator, request_display_names
from server.services.project.episode_display import item_location, present_request_diagnostics, with_problem_locations

logger = logging.getLogger(__name__)


def script_edit_detail(exc: ScriptEditError, _t: Callable[..., str]) -> str:
    """``ScriptEditError`` → 用户可见 detail 的单点映射。

    reason 走 ``exc.key``/``exc.params`` 按请求语言翻译，不嵌 ``str(exc)``——后者文案固定
    中文，会在 en/vi 响应里混入中文原文。仍自行 ``except ScriptEditError`` 的路由与本模块
    的全局 handler 共用本函数，避免同一表达式散落多处各自演化。
    """
    return _t("script_data_corrupted", reason=_t(exc.key, **exc.params))


def _cors_headers_for(
    request: Request,
    *,
    allow_origins: Sequence[str],
    allow_credentials: bool,
) -> dict[str, str]:
    """为兜底 500 响应手工补 CORS 头，逻辑对齐 Starlette ``CORSMiddleware.send()``。

    ``ServerErrorMiddleware`` 发送未预期异常的 500 响应时用的是最外层原始
    ``send``（闭包参数），绕过所有内层中间件的 send 包装——包括注册在更内层的
    ``CORSMiddleware``。跨域前端因此只会看到 network error，看不到真正的
    500 body。调整中间件注册顺序无效（``Exception``/500 恒定路由到
    ``ServerErrorMiddleware``），只能在 handler 内按与 app 一致的 CORS 配置
    手工计算并附加响应头。
    """
    origin = request.headers.get("origin")
    if origin is None:
        return {}

    allow_all_origins = "*" in allow_origins
    headers: dict[str, str] = {}
    if allow_all_origins:
        headers["Access-Control-Allow-Origin"] = "*"
    if allow_credentials:
        headers["Access-Control-Allow-Credentials"] = "true"

    if (allow_all_origins and allow_credentials) or (not allow_all_origins and origin in allow_origins):
        headers["Access-Control-Allow-Origin"] = origin
        headers["Vary"] = "Origin"

    return headers


def register_error_handlers(
    app: FastAPI,
    *,
    cors_allow_origins: Sequence[str] = ("*",),
    cors_allow_credentials: bool = False,
) -> None:
    """注册全部 app 级异常处理器。测试中对 bare ``FastAPI()`` 同样适用。

    ``cors_allow_origins``/``cors_allow_credentials`` 须与 app 上实际注册的
    ``CORSMiddleware`` 配置一致（见 ``_handle_unexpected`` 内的说明与
    ``server/app.py`` 调用处），默认值对应「未配置 CORS」的保守场景。
    """

    @app.exception_handler(ApiError)
    async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        _t = get_translator(request)
        names = await request_display_names(request)
        content: dict[str, object] = {"detail": render_generation_input_error(exc.key, exc.params, _t, names)}
        if isinstance(exc, AssetResourceBusy) or exc.key.startswith("auxiliary_"):
            content["code"] = exc.key
        if exc.diagnostic is not None:
            content["diagnostic"] = exc.diagnostic
        content.update(item_location(request, exc.params))
        content = await present_request_diagnostics(content, request, _t)
        return JSONResponse(status_code=exc.status_code, content=content)

    @app.exception_handler(HTTPException)
    async def _handle_http_error(request: Request, exc: HTTPException) -> JSONResponse:
        detail = await present_request_diagnostics(exc.detail, request, get_translator(request))
        detail = with_problem_locations(request, detail)
        return JSONResponse(status_code=exc.status_code, content={"detail": detail}, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        _t = get_translator(request)
        error_types = {error["type"] for error in exc.errors()}
        if "assistant_image_too_large" in error_types:
            return JSONResponse(status_code=422, content={"detail": _t("assistant_image_too_large")})
        if "assistant_images_total_too_large" in error_types:
            return JSONResponse(status_code=422, content={"detail": _t("assistant_images_total_too_large")})
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})

    @app.exception_handler(TaskSpecValidationError)
    async def _handle_task_spec_error(request: Request, exc: TaskSpecValidationError) -> JSONResponse:
        _t = get_translator(request)
        names = await request_display_names(request)
        detail = await present_request_diagnostics(render_message(exc.code, exc.params, _t, names), request, _t)
        return JSONResponse(status_code=400, content={"detail": detail})

    @app.exception_handler(UnsupportedReasoningEffortError)
    async def _handle_unsupported_reasoning_effort(
        request: Request, exc: UnsupportedReasoningEffortError
    ) -> JSONResponse:
        return await _handle_api_error(request, UnprocessableError(exc.code, **exc.params))

    @app.exception_handler(AgentImageUnavailableError)
    async def _handle_unavailable_image_agent(request: Request, exc: AgentImageUnavailableError) -> JSONResponse:
        return await _handle_api_error(request, UnprocessableError(exc.code, **exc.params))

    @app.exception_handler(ModelNotInCatalogError)
    async def _handle_model_not_in_catalog(request: Request, exc: ModelNotInCatalogError) -> JSONResponse:
        _t = get_translator(request)
        names = await request_display_names(request)
        message = render_message(failure_message_key(exc.code, exc.params), exc.params, _t, names)
        detail = await present_request_diagnostics(message, request, _t)
        return JSONResponse(status_code=400, content={"detail": detail})

    @app.exception_handler(ActiveTaskRequestConflict)
    async def _handle_active_task_request_conflict(
        request: Request,
        exc: ActiveTaskRequestConflict,
    ) -> JSONResponse:
        _t = get_translator(request)
        detail = await present_request_diagnostics(
            _t("video_request_conflicts_with_active_task", resource_id=exc.resource_id), request, _t
        )
        return JSONResponse(
            status_code=409,
            content={"detail": detail},
        )

    @app.exception_handler(UnsupportedProjectSchemaError)
    async def _handle_unsupported_project_schema(request: Request, exc: UnsupportedProjectSchemaError) -> JSONResponse:
        project_name = (
            exc.project_name or request.path_params.get("project_name") or request.path_params.get("name") or ""
        )
        return await _handle_api_error(
            request,
            ConflictError(MIGRATION_FAILURE_CODE, name=project_name, reason=exc.violation),
        )

    @app.exception_handler(ScriptEditError)
    async def _handle_script_edit_error(request: Request, exc: ScriptEditError) -> JSONResponse:
        _t = get_translator(request)
        detail = await present_request_diagnostics(script_edit_detail(exc, _t), request, _t)
        return JSONResponse(status_code=400, content={"detail": detail})

    @app.exception_handler(FileNotFoundError)
    async def _handle_file_not_found(request: Request, exc: FileNotFoundError) -> JSONResponse:
        logger.warning("资源不存在: %s %s (%s)", request.method, request.url.path, exc)
        _t = get_translator(request)
        return JSONResponse(status_code=404, content={"detail": _t("resource_not_found")})

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        # 未预期异常的消息可能含服务器路径等内部细节，一律通用 500。
        # Starlette 发送本响应后会 re-raise，堆栈由 request_logging_middleware /
        # uvicorn 记录，此处不重复打印。
        #
        # ServerErrorMiddleware 恒定用最外层原始 send 发送本响应，绕过
        # CORSMiddleware（见 _cors_headers_for 文档）——手工补上 CORS 头，
        # 否则跨域前端会把这个 500 当成 network error。
        _t = get_translator(request)
        headers = _cors_headers_for(
            request,
            allow_origins=cors_allow_origins,
            allow_credentials=cors_allow_credentials,
        )
        return JSONResponse(status_code=500, content={"detail": _t("internal_server_error")}, headers=headers)
