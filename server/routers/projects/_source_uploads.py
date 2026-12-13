"""上传的源文件规范化为文本时的失败（``SourceLoader`` 的异常）→ HTTP 响应的共享映射。"""

import logging
import shutil
import tempfile
from pathlib import Path

from fastapi import HTTPException, UploadFile
from pydantic import ValidationError as PydanticValidationError

from lib.backends.http_status_errors import TextWaitTimeout
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.catalog.errors import ModelNotInCatalogError
from lib.generation.task_failure import failure_message_key
from lib.i18n import render_message
from lib.project.project_change_hints import project_change_source
from lib.project.project_manager import ProjectManager
from lib.script.source_loader import (
    CorruptFileError,
    FileSizeExceededError,
    SourceDecodeError,
    SourceLoader,
    UnsupportedFormatError,
)
from server.http.i18n import DisplayNamesCatalog, Translator

logger = logging.getLogger(__name__)

SourceLoaderError = UnsupportedFormatError | FileSizeExceededError | SourceDecodeError | CorruptFileError


def source_loader_http_error(exc: SourceLoaderError, _t: Translator) -> HTTPException:
    if isinstance(exc, UnsupportedFormatError):
        return HTTPException(status_code=400, detail=_t("source_unsupported_format", ext=exc.ext))
    if isinstance(exc, FileSizeExceededError):
        return HTTPException(
            status_code=413,
            detail=_t(
                "source_too_large",
                filename=exc.filename,
                size_mb=round(exc.size_bytes / 1024 / 1024, 1),
                limit_mb=round(exc.limit_bytes / 1024 / 1024, 1),
            ),
        )
    if isinstance(exc, SourceDecodeError):
        return HTTPException(
            status_code=422,
            detail=_t("source_decode_failed", filename=exc.filename, tried=", ".join(exc.tried_encodings)),
        )
    return HTTPException(status_code=422, detail=_t("source_corrupt_file", filename=exc.filename, reason=exc.reason))


def extract_uploaded_source_text(file: UploadFile, _t: Translator) -> str:
    """把上传的文件规范化为 UTF-8 文本，不落到 ``source/``；格式或内容不合格时抛出对应的 ``HTTPException``。

    同步执行，经临时文件读取上传内容；路由里用 ``asyncio.to_thread`` 调用。
    """
    original_filename = file.filename or ""
    with tempfile.NamedTemporaryFile(suffix=Path(original_filename).suffix, delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        with tmp_path.open("wb") as out:
            shutil.copyfileobj(file.file, out)
        return SourceLoader.extract(tmp_path, original_filename=original_filename).text
    except (UnsupportedFormatError, FileSizeExceededError, SourceDecodeError, CorruptFileError) as exc:
        raise source_loader_http_error(exc, _t) from exc
    finally:
        tmp_path.unlink(missing_ok=True)  # hard-delete: temp -- 上传临时文件


__all__ = ["extract_uploaded_source_text", "source_loader_http_error"]


async def initial_overview(manager: ProjectManager, name: str, _t: Translator, names: DisplayNamesCatalog) -> dict:
    result: dict = {}
    try:
        with project_change_source("webui"):
            overview = await manager.generate_overview(name, initial=True)
        result["overview"] = overview
    except TextWaitTimeout as exc:
        result["overview"] = None
        result["overview_error"] = _t(exc.code)
    except UnsupportedReasoningEffortError as ov_err:
        logger.warning("上传后概览生成失败：推理强度不受支持 (%s)", ov_err)
        result["overview"] = None
        result["overview_error"] = _t(ov_err.code, **ov_err.params)
    except ModelNotInCatalogError as ov_err:
        logger.warning("上传后概览生成失败：模型不在清单中 (%s)", ov_err)
        result["overview"] = None
        result["overview_error"] = render_message(
            failure_message_key(ov_err.code, ov_err.params), ov_err.params, _t, names
        )
    except Exception as ov_err:
        logger.exception("上传后概览生成失败")
        result["overview"] = None
        result["overview_error"] = (
            _t("overview_ai_response_invalid")
            if isinstance(ov_err, PydanticValidationError)
            else _t("overview_generation_failed")
        )

    return result
