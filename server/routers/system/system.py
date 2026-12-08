"""系统级端点：诊断日志打包下载。"""

import tempfile
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from lib.infra.async_thread import run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from server.http.i18n import Translator
from server.routers.agent.assistant import get_assistant_service
from server.services.system.diagnostics import collect_diagnostics

router = APIRouter()

_MAX_FILE_BYTES = 100 * 1024 * 1024
_SPOOL_MAX = 50 * 1024 * 1024
_LOG_GLOB = "arcreel.log*"


def _agent_engines() -> str:
    caps = get_assistant_service().session_manager.drivers.list_capabilities()
    return ", ".join(sorted(c.engine_kind for c in caps)) if caps else "<none>"


def _write_diagnostics_zip(spooled: IO[bytes], log_dir: Path) -> None:
    """把 logs/ 下的日志与诊断信息打成 zip 写入 ``spooled``，写完回到开头。"""
    diagnostics_lines: list[str] = []
    with zipfile.ZipFile(spooled, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if log_dir.exists():
            for path in sorted(log_dir.glob(_LOG_GLOB)):
                if path.is_symlink() or not path.is_file():
                    continue
                size = path.stat().st_size
                if size > _MAX_FILE_BYTES:
                    diagnostics_lines.append(f"[skipped: too large: {path.name} ({size} bytes)]")
                    continue
                zf.write(path, arcname=f"logs/{path.name}")

        diagnostics_text = collect_diagnostics(agent_engines=_agent_engines)
        if diagnostics_lines:
            diagnostics_text += "\n" + "\n".join(diagnostics_lines) + "\n"
        zf.writestr("diagnostics.txt", diagnostics_text)

    spooled.seek(0)


@router.get("/system/logs/download")
async def download_logs(_t: Translator) -> StreamingResponse:
    """打包返回 logs/ 目录所有文件 + diagnostics.txt。"""
    log_dir = DataRootLayout.current().log_dir

    spooled = tempfile.SpooledTemporaryFile(max_size=_SPOOL_MAX)  # noqa: SIM115 -- 句柄要活过本函数、随 StreamingResponse 流式读完才关，不能收进 with
    try:
        await run_sync_transaction(_write_diagnostics_zip, spooled, log_dir)
    except BaseException:
        spooled.close()
        raise

    ts = datetime.now(UTC).strftime("%Y-%m-%d-%H%MZ")
    filename = f"arcreel-diagnostics-{ts}.zip"

    def _iter() -> Iterator[bytes]:
        try:
            while chunk := spooled.read(64 * 1024):
                yield chunk
        finally:
            spooled.close()

    return StreamingResponse(
        _iter(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
