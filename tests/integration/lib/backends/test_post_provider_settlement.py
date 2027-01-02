"""供应商返回之后的落盘不被取消打断（ADR 0011 与 lib/infra/async_thread.py）。

通过公开 backend.generate()、stream_body_to_file() 与 faststart_video_artifact() 验证：取消落在写盘期间时，
已计费的产物照常写完，调用方后续的转码与产物提交照常执行。
"""

from pathlib import Path

from arcreel_market_core.video_backend_contract import VideoCapabilities, VideoGenerationRequest, VideoGenerationResult
from lib.backends.backend_runtime import faststart_video_artifact
from lib.billing.ledger import Ledger
from lib.generation.media_generator import MediaGenerator
from tests.fakes import write_backend_output
from tests.write_cancel_gate import WriteGate, cancel_during_write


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
