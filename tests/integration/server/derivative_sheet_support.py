"""衍生资产图任务用例共享的项目 fixture 与出站请求解码器。

生成侧的判据落在「发往图像供应商的那次请求」上，因此这里搭的是一条真实通路：真
``ProjectManager`` + 真 ``MediaGenerator`` + 真图像后端，只把记账账本换成不碰数据库的
替身，出站流量交给 capture_http() 在 transport 层拦截。
"""

import asyncio
import base64
import json
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx2
from PIL import Image

from lib.artifacts.artifact_manifest import ArtifactKey
from lib.generation.media_generator import MediaGenerator
from lib.project.asset_types import DERIVATIVES_FIELD
from lib.project.project_manager import ProjectManager
from tests.fakes import FakeConfigResolver, FakeLedger, use_generation_context, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import register_stale_visual_claim

OWNER_SHEET_SIZE = (96, 48)
OWNER_LEFT_RGB = (220, 30, 40)
OWNER_RIGHT_RGB = (30, 60, 220)

RESULT_IMAGE_RGB = (20, 200, 90)

GENERATION_URL = "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
RESULT_URL = "https://dashscope.example/out.png"


def write_two_tone_png(path: Path, *, left: tuple[int, int, int], right: tuple[int, int, int]) -> bytes:
    """写一张左右双色 PNG 并返回它的字节。"""
    width, height = OWNER_SHEET_SIZE
    image = Image.new("RGB", OWNER_SHEET_SIZE, left)
    for x in range(width // 2, width):
        for y in range(height):
            image.putpixel((x, y), right)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG")
    return path.read_bytes()


def solid_png_bytes(rgb: tuple[int, int, int], size: tuple[int, int] = (32, 32)) -> bytes:
    """返回一张纯色 PNG 的字节，用作供应商回图。"""
    buffer = BytesIO()
    Image.new("RGB", size, rgb).save(buffer, format="PNG")
    return buffer.getvalue()


def decode_data_url_image(data_url: str) -> Image.Image:
    """把请求体里的 ``data:image/...;base64,`` 解回可按像素比对的图片。"""
    _header, _, encoded = data_url.partition(",")
    return Image.open(BytesIO(base64.b64decode(encoded)))


def close_to(pixel: tuple[int, ...], expected: tuple[int, int, int], *, tolerance: int = 24) -> bool:
    """有损压缩后的像素与期望色的逐通道距离判定。"""
    return all(abs(int(actual) - int(want)) <= tolerance for actual, want in zip(pixel[:3], expected, strict=True))


def seed_derivative_project(
    tmp_path: Path,
    *,
    asset_type: str = "character",
    owner: str = "阿岚",
    derivative: str = "战斗装",
    description: str = "换上黑色重甲",
    with_owner_sheet: bool = True,
) -> tuple[ProjectManager, Path]:
    """建一个只含「一个本体 + 一个衍生登记」的真实项目，返回管理器与项目目录。

    ``with_owner_sheet`` 为假时本体没有资产图，也没有对应的清单登记——那正是生成侧应当
    拒绝的形态。
    """
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    pm.upsert_assets("demo", f"{asset_type}s", {owner: {"description": "本体"}})

    def _register(entry: dict[str, Any]) -> None:
        entry.setdefault(DERIVATIVES_FIELD, {})[derivative] = {"description": description, f"{asset_type}_sheet": ""}

    pm.update_asset_entry(asset_type, "demo", owner, _register)

    project_path = pm.get_project_path("demo")
    if with_owner_sheet:
        sheet_path = f"{asset_type}s/{owner}.png"
        write_two_tone_png(project_path / sheet_path, left=OWNER_LEFT_RGB, right=OWNER_RIGHT_RGB)
        pm.update_asset_entry(asset_type, "demo", owner, lambda row: row.update({f"{asset_type}_sheet": sheet_path}))
        register_stale_visual_claim(project_path, ArtifactKey.asset_sheet(asset_type, owner), sheet_path)
    return pm, project_path


def read_project_json(project_path: Path) -> dict[str, Any]:
    return json.loads((project_path / "project.json").read_text(encoding="utf-8"))


def build_generator(project_path: Path, backend: Any, *, provider_id: str = "dashscope") -> MediaGenerator:
    """真 ``MediaGenerator``（真版本管理器 + 真图像后端），账本换成不落库的替身。"""
    generator = MediaGenerator(
        project_path,
        image_backend=backend,
        image_provider_id=provider_id,
        config_resolver=FakeConfigResolver(),
    )
    generator.ledger = FakeLedger()
    return generator


def wire_derivative_generation(monkeypatch: Any, pm: ProjectManager, generator: MediaGenerator) -> None:
    """把衍生资产图任务的项目管理器与生成上下文接到用例自己的真实项目与生成器上。"""
    from server.services.tasks import derivative_sheet_tasks
    from tests.integration.server.services.tasks.generation_tasks_support import fake_resolve_ctx

    monkeypatch.setattr(derivative_sheet_tasks, "get_project_manager", lambda: pm)
    monkeypatch.setattr(derivative_sheet_tasks, "resolve_generation_context", fake_resolve_ctx(generator))
    use_generation_context(monkeypatch, fake_resolve_ctx(generator))


def run_derivative_generation(
    pm: ProjectManager,
    project_path: Path,
    monkeypatch: Any,
    *,
    asset_type: str = "character",
    result_rgb: tuple[int, int, int] = RESULT_IMAGE_RGB,
    owner: str = "阿岚",
    derivative: str = "战斗装",
) -> bytes:
    """跑一次真实的衍生资产图生成（出站请求由 capture_http() 应答），返回落盘的图片字节。"""
    from lib.backends.image_backends.dashscope import DashScopeImageBackend
    from server.services.tasks import derivative_sheet_tasks
    from tests.http_capture import capture_http

    generator = build_generator(project_path, DashScopeImageBackend(api_key="sk", model="qwen-image-2.0"))
    use_project_manager(monkeypatch, pm)
    wire_derivative_generation(monkeypatch, pm, generator)

    result_bytes = solid_png_bytes(result_rgb)
    with capture_http() as router:
        router.post(GENERATION_URL).mock(
            return_value=httpx2.Response(
                200, json={"output": {"choices": [{"message": {"content": [{"image": RESULT_URL}]}}]}}
            )
        )
        router.get(RESULT_URL).mock(return_value=httpx2.Response(200, content=result_bytes))
        asyncio.run(
            derivative_sheet_tasks.execute_derivative_sheet_task(
                asset_type, "demo", f"{owner}/{derivative}", {}, task_id="task-1"
            )
        )
    return result_bytes
