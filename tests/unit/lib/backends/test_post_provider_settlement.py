"""供应商返回之后的落盘不被取消打断（docs/standards/backend.md「供应商返回之后的落账段不可中断」）。

通过公开 backend.generate()、stream_body_to_file() 与 faststart_video_artifact() 验证：取消落在写盘期间时，
已计费的产物照常写完，调用方后续的转码与产物提交照常执行。
"""

import base64
import os
from pathlib import Path
from types import SimpleNamespace

import httpx2

from arcreel_market_core.video_backend_contract import VideoCapabilities, VideoGenerationRequest, VideoGenerationResult
from lib.backends import artifact_download_guard
from lib.backends.artifact_download_guard import artifact_http_client, stream_body_to_file
from lib.backends.backend_runtime import faststart_video_artifact
from lib.backends.image_backends.agnes import AgnesImageBackend
from lib.backends.image_backends.base import ImageGenerationRequest, save_image_from_response_item
from lib.backends.image_backends.minimax import MiniMaxImageBackend
from lib.billing.ledger import Ledger
from lib.custom_provider.declarative_image_backend import DeclarativeImageBackend
from lib.generation.media_generator import MediaGenerator
from tests.factories import image_endpoint_definition
from tests.fakes import PNG_BYTES, write_backend_output
from tests.http_capture import capture_http
from tests.unit.lib.backends.write_cancel_gate import GatedWritePath, WriteGate, cancel_during_write

PNG_B64 = base64.b64encode(PNG_BYTES).decode("ascii")


def _inline_declarative_image_def() -> dict:
    definition = image_endpoint_definition()
    definition["poll"]["extract"]["image_b64"] = ["$.data.result.images[0].b64_json"]
    del definition["poll"]["extract"]["image_url"]
    return definition


def _gated_output(tmp_path: Path, gate: WriteGate) -> GatedWritePath:
    return GatedWritePath(tmp_path / "out.png").attach(gate)


def _written(tmp_path: Path) -> bytes:
    return (tmp_path / "out.png").read_bytes()


async def test_response_item_b64_write_settles_through_cancellation(tmp_path: Path):
    gate = WriteGate()
    output = _gated_output(tmp_path, gate)
    item = SimpleNamespace(b64_json=PNG_B64, url=None)

    steps = await cancel_during_write(lambda: save_image_from_response_item(item, output), gate)

    assert steps == ["follow-up"]
    assert _written(tmp_path) == PNG_BYTES


async def test_agnes_inline_b64_image_write_settles_through_cancellation(tmp_path: Path):
    gate = WriteGate()
    output = _gated_output(tmp_path, gate)
    backend = AgnesImageBackend(api_key="ag-key", base_url="https://agnes.test/v1")

    with capture_http() as router:
        router.post("https://agnes.test/v1/images/generations").respond(json={"data": [{"b64_json": PNG_B64}]})
        steps = await cancel_during_write(
            lambda: backend.generate(ImageGenerationRequest(prompt="p", output_path=output)), gate
        )

    assert steps == ["follow-up"]
    assert _written(tmp_path) == PNG_BYTES


async def test_minimax_inline_b64_image_write_settles_through_cancellation(tmp_path: Path):
    gate = WriteGate()
    output = _gated_output(tmp_path, gate)
    backend = MiniMaxImageBackend(api_key="mm-key", base_url="https://mm.test/v1")

    with capture_http() as router:
        router.post("https://mm.test/v1/image_generation").respond(
            json={"base_resp": {"status_code": 0}, "data": {"image_base64": [PNG_B64]}}
        )
        steps = await cancel_during_write(
            lambda: backend.generate(ImageGenerationRequest(prompt="p", output_path=output)), gate
        )

    assert steps == ["follow-up"]
    assert _written(tmp_path) == PNG_BYTES


async def test_declarative_inline_image_write_settles_through_cancellation(tmp_path: Path):
    gate = WriteGate()
    output = _gated_output(tmp_path, gate)
    backend = DeclarativeImageBackend(
        api_key="decl-key",
        base_url="https://relay.test",
        model="m1",
        definition=_inline_declarative_image_def(),
        provider="custom-1",
    )

    with capture_http() as router:
        router.post("https://relay.test/v1/images/generations").respond(
            json={"code": 200, "data": [{"status": "submitted", "task_id": "task_9"}]}
        )
        router.get("https://relay.test/v1/tasks/task_9").respond(
            json={"code": 200, "data": {"status": "completed", "result": {"images": [{"b64_json": PNG_B64}]}}}
        )
        steps = await cancel_during_write(
            lambda: backend.generate(ImageGenerationRequest(prompt="p", output_path=output)), gate
        )

    assert steps == ["follow-up"]
    assert _written(tmp_path) == PNG_BYTES


async def test_downloaded_artifact_rename_settles_through_cancellation(tmp_path: Path, monkeypatch):
    gate = WriteGate()
    real_replace = os.replace

    def gated_replace(source, destination):
        gate.block()
        real_replace(source, destination)

    monkeypatch.setattr(artifact_download_guard.os, "replace", gated_replace)
    output = tmp_path / "a.png"

    async def download() -> None:
        with capture_http() as router:
            router.get("https://cdn.example/a.png").mock(return_value=httpx2.Response(200, content=PNG_BYTES))
            async with (
                artifact_http_client(resolver=_resolver("93.184.216.34")) as client,
                client.stream("GET", "https://cdn.example/a.png") as resp,
            ):
                await stream_body_to_file(resp, output, max_bytes=1024)

    steps = await cancel_during_write(download, gate)

    assert steps == ["follow-up"]
    assert output.read_bytes() == PNG_BYTES
    assert not output.with_name(f"{output.name}.part").exists()


async def test_faststart_cancellation_preserves_staged_video_for_commit(tmp_path: Path, db_factory):
    """视频后端落盘后的 faststart 遇取消不可中断，暂存成片保留并完成正式提交。"""
    gate = WriteGate()

    class GatedReadPath(type(Path())):
        def stat(self, *, follow_symlinks=True):
            gate.block()
            return super().stat(follow_symlinks=follow_symlinks)

    class _FaststartVideoBackend:
        name = "test-video"
        model = "v1"
        video_capabilities = VideoCapabilities(text_to_video=True)

        async def generate(self, request: VideoGenerationRequest) -> VideoGenerationResult:
            await write_backend_output(request.output_path, b"paid-video")
            await faststart_video_artifact(GatedReadPath(request.output_path))
            return VideoGenerationResult(
                video_path=request.output_path, provider=self.name, model=self.model, duration_seconds=5
            )

        async def resume_video(self, job_id: str, request: VideoGenerationRequest) -> VideoGenerationResult:
            raise NotImplementedError

    project_path = tmp_path / "demo"
    project_path.mkdir()
    gen = MediaGenerator(
        project_path=project_path, video_backend=_FaststartVideoBackend(), video_provider_id="custom-1"
    )
    gen.ledger = Ledger(session_factory=db_factory)

    committed: list[Path] = []

    async def run() -> None:
        out, *_ = await gen.generate_video_async(
            prompt="p", resource_type="videos", resource_id="E1S01", duration_seconds=5
        )
        committed.append(out)

    steps = await cancel_during_write(run, gate)

    assert steps == ["follow-up"]
    assert committed
    assert committed[0].read_bytes() == b"paid-video"


def _resolver(address: str):
    async def resolve(host: str, port: int):
        return (address,)

    return resolve
