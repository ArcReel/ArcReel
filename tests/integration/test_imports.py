"""在独立进程中检查首位导入和轻量依赖边界。"""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.import_support import assert_first_import

_REPO_ROOT = Path(__file__).resolve().parents[2]

FIRST_IMPORT_MODULES = [
    "lib.backends.backend_runtime",
    "lib.backends.image_backends.base",
    "lib.config.resolver",
    "lib.custom_provider.backends",
    "lib.custom_provider.capabilities",
    "lib.custom_provider.comfyui.comfyui_backend",
    "lib.custom_provider.comfyui.comfyui_client",
    "lib.custom_provider.comfyui.import_shapes",
    "lib.custom_provider.comfyui.inference",
    "lib.custom_provider.comfyui.request_builder",
    "arcreel_market_core.comfyui.validator",
    "lib.custom_provider.discovery",
    "arcreel_market_core.endpoint_definition",
    "lib.custom_provider.endpoint_test",
    "lib.custom_provider.endpoints",
]


@pytest.mark.parametrize("module_name", FIRST_IMPORT_MODULES)
def test_module_imports_first_in_fresh_process(module_name: str) -> None:
    """该模块作为解释器里第一个被导入的项目模块时也能成功。

    ``lib.config`` 与 ``lib.custom_provider`` 互相引用（后者装配 backend、backend 又读前者的
    URL 工具）；端点定义的分派方与各 ``kind`` 的实现方也隔着包边界互指（``endpoint_definition``
    的分派表 import 各 kind 的校验实现，``comfyui.import_shapes`` 又回头取 ``kinds`` 的常量）。
    这类边一旦有一条退回模块级导入就会成环——而环只在特定模块打头时才炸，同进程的冒烟遍历因
    ``sys.modules`` 已被前序用例填热而看不见。全新子进程是唯一能锁定"任意顺序均可独立导入"的手段。
    """
    assert_first_import(module_name)


def test_video_backend_contract_first_import_stays_light() -> None:
    """视频契约首位导入不加载运行支持、第三方 HTTP/ORM 或视频实现包。"""
    code = """
import sys
import arcreel_market_core.video_backend_contract

forbidden = {
    "httpx2",
    "sqlalchemy",
    "lib.backends.backend_runtime",
    "lib.backends.video_backends",
}
assert forbidden.isdisjoint(sys.modules), forbidden & sys.modules.keys()
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, f"视频契约首位导入加载了运行依赖：\n{result.stderr}"


def test_server_startup_defers_provider_sdks_and_document_parsers() -> None:
    code = """
import sys
import uvicorn, server.app

deferred = {
    "anthropic", "openai", "google.genai", "grpc", "xai_sdk", "boto3", "botocore",
    "mammoth", "docx2txt", "pdf_oxide", "bs4",
}
assert deferred.isdisjoint(sys.modules), deferred & sys.modules.keys()
"""
    subprocess.run([sys.executable, "-c", code], cwd=_REPO_ROOT, check=True, timeout=120)
