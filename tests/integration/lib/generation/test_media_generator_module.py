import asyncio
import contextlib
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import ClassVar

import httpx2
import pytest

from lib.artifacts.version_manager import VersionManager
from lib.backends.image_backends.base import ImageCapability, ImageGenerationResult
from lib.backends.image_backends.minimax import MiniMaxH3ImageBackend
from lib.generation.media_generator import (
    MediaGenerator,
    cleanup_staged_video_output,
    task_video_staging_path,
)
from tests.fakes import (
    PNG_BYTES,
    FakeConfigResolver,
    select_formal_video,
    write_backend_output,
    write_generation_targets,
)
from tests.http_capture import capture_http, request_form_files


class _FakeImageBackend:
    """Fake ImageBackend conforming to the protocol."""

    name = "fake-image"
    model = "img-model"
    capabilities: ClassVar[set[ImageCapability]] = {ImageCapability.TEXT_TO_IMAGE, ImageCapability.IMAGE_TO_IMAGE}

    async def reference_image_limit(self) -> int | None:
        return None

    def __init__(self):
        self.calls = []

    async def generate(self, request):
        self.calls.append(request)
        await write_backend_output(request.output_path, b"fake-image-data")
        return ImageGenerationResult(
            image_path=request.output_path,
            provider=self.name,
            model=self.model,
            usage_tokens=8,
        )


class _FakeVideoResult:
    def __init__(self, duration_seconds: int = 8):
        self.video_uri = "video-uri"
        self.usage_tokens = 0
        self.generate_audio = True
        self.duration_seconds = duration_seconds
        self.seed = None
        self.provenance = None


class _FakeVideoBackend:
    """Fake VideoBackend conforming to the protocol."""

    name = "fake-video"
    model = "video-model"

    def __init__(self, result_duration_seconds: int | None = None, video_capabilities=None):
        self.calls = []
        self._result_duration_seconds = result_duration_seconds
        self.video_capabilities = video_capabilities

    async def generate(self, request):
        self.calls.append(request)
        await write_backend_output(request.output_path, b"fake-video-data")
        duration = (
            self._result_duration_seconds if self._result_duration_seconds is not None else request.duration_seconds
        )
        return _FakeVideoResult(duration_seconds=duration)


class _FakeLedgerCall:
    def __init__(self, call_id):
        self.call_id = call_id
        self.declared = False
        self.result = None
        self.usage = None

    def success(self, result, *, usage=None):
        self.declared = True
        self.result = result
        self.usage = usage


class _FakeLedger:
    """记账账本假实现：捕获记账括号入参（started）与终态结果（outcomes）——新主缝。

    括号语义与真 Ledger 一致：CancelledError 穿透、Exception 记 failed 后重抛、
    正常退出未声明成功抛 RuntimeError。usage 字段的提取归属真 Ledger 的 union 分发，
    此处只捕获调用点递交的 backend 结果对象。
    """

    def __init__(self):
        self.started = []
        self.outcomes = []
        self.provider_responses = []
        self._n = 0

    async def record_provider_response(self, *, call_id, body):
        self.provider_responses.append((call_id, body))

    @asynccontextmanager
    async def record(self, **kwargs):
        self._n += 1
        self.started.append(kwargs)
        call = _FakeLedgerCall(self._n)
        try:
            yield call
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.outcomes.append({"status": "failed", "error": exc})
            raise
        else:
            if not call.declared:
                raise RuntimeError("ledger.record exited without success()")
            self.outcomes.append({"status": "success", "result": call.result})


def _build_generator(tmp_path: Path) -> MediaGenerator:
    gen = MediaGenerator(tmp_path / "projects" / "demo")
    gen.project_path.mkdir(parents=True, exist_ok=True)
    write_generation_targets(gen.project_path, segments=("E1S01",), video_units=("E1U1",))
    gen.project_name = "demo"
    gen._rate_limiter = None
    gen._image_backend = _FakeImageBackend()
    gen._video_backend = _FakeVideoBackend()
    gen._user_id = "default"
    gen._config = FakeConfigResolver(requested_generate_audio=False)
    gen._image_provider_id = "fake-image"
    gen._video_provider_id = None
    gen.versions = VersionManager(gen.project_path)
    gen.ledger = _FakeLedger()
    return gen


class TestMediaGenerator:
    @pytest.mark.asyncio
    async def test_video_before_submit_is_not_repeated_for_413_compression_retry(self, tmp_path):
        gen = _build_generator(tmp_path)
        ref = _solid_png(tmp_path, "ref-checkpoint.png", 16, 16)

        class _RetryBackend(_FakeVideoBackend):
            from arcreel_market_core.video_backend_contract import VideoCapabilities

            video_capabilities = VideoCapabilities(max_reference_images=9)

            def __init__(self):
                super().__init__(video_capabilities=type(self).video_capabilities)
                self.attempts = 0

            async def generate(self, request):
                self.attempts += 1
                self.calls.append(request)
                if self.attempts == 1:
                    raise _http_413_error()
                await write_backend_output(request.output_path, b"paid-video")
                return _FakeVideoResult()

        backend = _RetryBackend()
        gen._video_backend = backend
        checkpoint_calls = 0

        async def _checkpoint() -> None:
            nonlocal checkpoint_calls
            checkpoint_calls += 1

        await gen.generate_video_async(
            prompt="p",
            resource_type="reference_videos",
            resource_id="E1U1",
            reference_images=[ref],
            before_submit=_checkpoint,
        )

        assert backend.attempts == 2
        assert checkpoint_calls == 1

    @pytest.mark.asyncio
    async def test_video_413_after_provider_acceptance_never_resubmits(self, tmp_path):
        gen = _build_generator(tmp_path)
        ref = _solid_png(tmp_path, "ref-after-submit.png", 16, 16)

        class _Poll413Backend(_FakeVideoBackend):
            from arcreel_market_core.video_backend_contract import VideoCapabilities

            video_capabilities = VideoCapabilities(max_reference_images=9)

            def __init__(self):
                super().__init__(video_capabilities=type(self).video_capabilities)
                self.attempts = 0

            async def generate(self, request):
                self.attempts += 1
                if request.on_provider_resubmit_unsafe is not None:
                    request.on_provider_resubmit_unsafe()
                raise _http_413_error()

        backend = _Poll413Backend()
        gen._video_backend = backend

        with pytest.raises(httpx2.HTTPStatusError):
            await gen.generate_video_async(
                prompt="p",
                resource_type="reference_videos",
                resource_id="E1U1",
                reference_images=[ref],
            )

        assert backend.attempts == 1

    @pytest.mark.asyncio
    async def test_video_billed_duration_lands_in_ledger(self, tmp_path):
        """端到端：真 Ledger 落库，backend 返回与请求不同的实际计费时长，ApiCall 账本记录 backend 值。"""
        from sqlalchemy import select
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        from lib.billing.ledger import Ledger
        from lib.db.base import Base
        from lib.db.models.api_call import ApiCall

        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            gen = _build_generator(tmp_path)
            gen._video_backend = _FakeVideoBackend(result_duration_seconds=15)
            gen.ledger = Ledger(session_factory=factory)

            await gen.generate_video_async(
                prompt="p",
                resource_type="videos",
                resource_id="E1S11",
                duration_seconds="6",
            )

            async with factory() as session:
                item = (await session.execute(select(ApiCall))).scalars().one()
            assert item.status == "success"
            assert item.duration_seconds == 15
        finally:
            await engine.dispose()

    async def test_cancelled_formal_image_generation_never_replaces_the_canonical_file(self, tmp_path):
        gen = _build_generator(tmp_path)
        backend_written = asyncio.Event()
        keep_running = asyncio.Event()

        class _BlockingImageBackend(_FakeImageBackend):
            async def generate(self, request) -> ImageGenerationResult:
                await write_backend_output(request.output_path, b"new-image")
                backend_written.set()
                await keep_running.wait()
                return ImageGenerationResult(
                    image_path=request.output_path,
                    provider=self.name,
                    model=self.model,
                    usage_tokens=8,
                )

        gen._image_backend = _BlockingImageBackend()
        canonical = gen.project_path / "storyboards" / "scene_E1S01.png"
        canonical.parent.mkdir(parents=True, exist_ok=True)
        canonical.write_bytes(b"old-image")
        committed: list[Path] = []

        task = asyncio.create_task(
            gen.generate_image_async(
                prompt="p",
                resource_type="storyboards",
                resource_id="E1S01",
                formal_output=True,
                task_id="image-task",
                commit_formal_output=lambda staged, _current, _metadata: committed.append(staged) or 1,
            )
        )
        await backend_written.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert canonical.read_bytes() == b"old-image"
        assert committed == []
        assert gen.versions.get_versions("storyboards", "E1S01")["versions"] == []
        assert not any(canonical.parent.glob(".*.task-output.png"))

    @pytest.mark.asyncio
    async def test_formal_video_output_uses_staged_transaction_and_preserves_old_current_on_failure(
        self,
        tmp_path,
        monkeypatch,
    ):
        gen = _build_generator(tmp_path)
        current = gen.project_path / "reference_videos" / "E1U1.mp4"
        current.parent.mkdir(parents=True)
        current.write_bytes(b"old-current")

        class _FailAfterWrite(_FakeVideoBackend):
            async def generate(self, request):
                await write_backend_output(request.output_path, b"partial-new")
                raise RuntimeError("provider download failed")

        gen._video_backend = _FailAfterWrite()
        with pytest.raises(RuntimeError, match="provider download failed"):
            await gen.generate_video_async(
                prompt="p",
                resource_type="reference_videos",
                resource_id="E1U1",
                formal_output=True,
                task_id="task-output-failure",
            )

        assert current.read_bytes() == b"old-current"
        assert list(current.parent.glob(".E1U1.*.mp4")) == []

    @pytest.mark.asyncio
    async def test_formal_video_output_cleans_staging_when_ledger_settlement_fails(self, tmp_path, monkeypatch):
        gen = _build_generator(tmp_path)
        current = gen.project_path / "reference_videos" / "E1U1.mp4"
        current.parent.mkdir(parents=True)
        current.write_bytes(b"old-current")

        class _FailingSettlementLedger(_FakeLedger):
            @asynccontextmanager
            async def record(self, **kwargs):
                async with super().record(**kwargs) as call:
                    yield call
                raise RuntimeError("ledger settlement failed")

        gen.ledger = _FailingSettlementLedger()

        with pytest.raises(RuntimeError, match="ledger settlement failed"):
            await gen.generate_video_async(
                prompt="paid request",
                resource_type="reference_videos",
                resource_id="E1U1",
                formal_output=True,
                task_id="task-ledger-failure",
            )

        assert current.read_bytes() == b"old-current"
        assert list(current.parent.glob(".E1U1.*.mp4")) == []

    @pytest.mark.asyncio
    async def test_formal_video_output_reclaims_the_same_task_path_after_interruption(self, tmp_path, monkeypatch):
        gen = _build_generator(tmp_path)
        current = gen.project_path / "reference_videos" / "E1U1.mp4"
        current.parent.mkdir(parents=True)
        staged = task_video_staging_path(current, "task-restarted")
        staged.write_bytes(b"interrupted-download")

        class _CapturePathBackend(_FakeVideoBackend):
            async def generate(self, request):
                assert request.output_path == staged
                assert not await asyncio.to_thread(request.output_path.exists)
                return await super().generate(request)

        gen._video_backend = _CapturePathBackend()
        await gen.generate_video_async(
            prompt="paid request",
            resource_type="reference_videos",
            resource_id="E1U1",
            formal_output=True,
            task_id="task-restarted",
            commit_formal_output=select_formal_video(gen, prompt="paid request"),
        )

        assert current.read_bytes() == b"fake-video-data"
        assert not staged.exists()

    def test_formal_video_cleanup_unlinks_a_symlink_without_touching_its_target(self, tmp_path):
        gen = _build_generator(tmp_path)
        current = gen.project_path / "reference_videos" / "E1U1.mp4"
        current.parent.mkdir(parents=True)
        paid_history = tmp_path / "paid-history.mp4"
        paid_history.write_bytes(b"paid-history")
        staged = task_video_staging_path(current, "task-symlink")
        staged.symlink_to(paid_history)

        cleanup_staged_video_output(
            gen.project_path,
            "reference_videos",
            "E1U1",
            "task-symlink",
        )

        assert not staged.exists()
        assert paid_history.read_bytes() == b"paid-history"

    def test_formal_video_cleanup_removes_a_junction_without_file_unlink(self, tmp_path, monkeypatch):
        from lib.generation import media_generator

        gen = _build_generator(tmp_path)
        current = gen.project_path / "reference_videos" / "E1U1.mp4"
        current.parent.mkdir(parents=True)
        staged = task_video_staging_path(current, "task-junction")
        staged.mkdir()
        monkeypatch.setattr(
            media_generator.os.path,
            "isjunction",
            lambda path: Path(path) == staged,
            raising=False,
        )

        cleanup_staged_video_output(
            gen.project_path,
            "reference_videos",
            "E1U1",
            "task-junction",
        )

        assert not staged.exists()

    @pytest.fixture
    def user_added_video_model(self):
        """在内置供应商下装入一个用户添加的视频模型（模型键与 _FakeVideoBackend.model 一致），按参数给能力覆盖。"""
        from lib.catalog import query as catalog

        def install(provider_id: str, overrides: dict[str, object], *, entry_binding: str | None = None) -> None:
            catalog.install_user_added_models(
                [
                    catalog.UserAddedModel(
                        provider_id,
                        _FakeVideoBackend.model,
                        "video",
                        entry_binding=entry_binding,
                        capability_overrides=overrides,
                    )
                ]
            )

        yield install
        catalog.install_user_added_models(())


from PIL import Image

from lib.references.reference_compression import LADDER_STEPS, ReferencePayloadFloorError


def _http_413_error(method: str = "POST", status: int = 413) -> httpx2.HTTPStatusError:
    req = httpx2.Request(method, "https://example.test")
    resp = httpx2.Response(status_code=status, request=req)
    return httpx2.HTTPStatusError(
        "Request Entity Too Large" if status == 413 else "bad request", request=req, response=resp
    )


def _sdk_err(message: str, *, status_code: object = None, code: object = None) -> Exception:
    attrs: dict[str, object] = {}
    if status_code is not None:
        attrs["status_code"] = status_code
    if code is not None:
        attrs["code"] = code
    return type("_SdkErr", (Exception,), attrs)(message)


def _noise_png(tmp_path: Path, name: str, w: int, h: int) -> Path:
    p = tmp_path / name
    Image.effect_noise((w, h), 80).convert("RGB").save(p, format="PNG")
    return p


def _solid_png(tmp_path: Path, name: str, w: int, h: int) -> Path:
    p = tmp_path / name
    Image.new("RGB", (w, h), color=(200, 100, 50)).save(p, format="PNG")
    return p


class _ConfigurableImageBackend:
    """可配置首轮异常与 413 失败次数的 image backend，记录每次收到的参考图路径。"""

    name = "fake-image"
    model = "img-model"
    capabilities: ClassVar[set[ImageCapability]] = {ImageCapability.TEXT_TO_IMAGE, ImageCapability.IMAGE_TO_IMAGE}

    async def reference_image_limit(self) -> int | None:
        return None

    def __init__(self, fail_413_times: int = 0, *, error_factory=None):
        self.calls = []
        self.received_refs: list[list[Path]] = []
        self._fail_left = fail_413_times
        self._error_factory = error_factory or _http_413_error

    async def generate(self, request):
        self.calls.append(request)
        self.received_refs.append([Path(r.path) for r in request.reference_images])
        if self._fail_left > 0:
            self._fail_left -= 1
            raise self._error_factory()
        await write_backend_output(request.output_path, b"img")
        return ImageGenerationResult(
            image_path=request.output_path,
            provider=self.name,
            model=self.model,
            usage_tokens=8,
        )


class TestPayloadTooLargeRetryAndPathRecording:
    """通过公开生成入口验证 413 异常判定（HTTP/SDK/短语 vs 非 413）及记账输入相对路径归一。"""

    @pytest.mark.parametrize(
        "error_factory",
        [
            pytest.param(_http_413_error, id="httpx_413"),
            pytest.param(lambda: _sdk_err("Request payload size exceeds the limit", code=413), id="sdk_code_413"),
            pytest.param(lambda: _sdk_err("too big", status_code=413), id="sdk_status_code_413"),
            pytest.param(lambda: _sdk_err("too big", status_code="413"), id="string_status_code_413"),
            pytest.param(lambda: RuntimeError("oops: PAYLOAD TOO LARGE"), id="phrase_match"),
            pytest.param(
                lambda: _sdk_err("request entity too large", status_code="not-a-number"),
                id="non_numeric_status_code_phrase_fallback",
            ),
        ],
    )
    async def test_413_variants_retry_then_succeed_with_single_ledger_settlement(self, tmp_path, error_factory):
        gen = _build_generator(tmp_path)
        backend = _ConfigurableImageBackend(fail_413_times=1, error_factory=error_factory)
        gen._image_backend = backend

        src = _noise_png(tmp_path, "ref.png", 1200, 1200)
        await gen.generate_image_async(
            prompt="p",
            resource_type="storyboards",
            resource_id="E1S01",
            reference_images=[str(src)],
        )

        assert len(backend.calls) == 2
        assert len(gen.ledger.outcomes) == 1
        assert gen.ledger.outcomes[0]["status"] == "success"

    @pytest.mark.parametrize(
        "error_factory",
        [
            pytest.param(lambda: _http_413_error(method="GET"), id="get_413_no_retry"),
            pytest.param(lambda: _http_413_error(method="HEAD"), id="head_413_no_retry"),
            pytest.param(lambda: _http_413_error(status=400), id="http_400"),
            pytest.param(lambda: _sdk_err("bad request", code=400), id="sdk_code_400"),
            pytest.param(lambda: RuntimeError("only 41300 bytes uploaded"), id="byte_count_not_413"),
            pytest.param(
                lambda: _sdk_err("totally unrelated", status_code="not-a-number"),
                id="non_numeric_status_code_unrelated",
            ),
        ],
    )
    async def test_non_413_errors_fail_immediately_without_retry(self, tmp_path, error_factory):
        gen = _build_generator(tmp_path)
        err = error_factory()
        backend = _ConfigurableImageBackend(fail_413_times=1, error_factory=lambda: err)
        gen._image_backend = backend

        src = _noise_png(tmp_path, "ref.png", 400, 400)
        with pytest.raises(type(err)):
            await gen.generate_image_async(
                prompt="p",
                resource_type="storyboards",
                resource_id="E1S01",
                reference_images=[str(src)],
            )

        assert len(backend.calls) == 1
        assert [o["status"] for o in gen.ledger.outcomes] == ["failed"]


class TestReferenceCompressionSeam:
    async def test_cancel_during_compression_still_removes_the_compressed_copies(self, tmp_path, monkeypatch):
        """取消落在线程里压缩的那一程：压缩完成后照样清理临时副本，且不调用供应商。"""
        from lib.references import reference_compression

        gen = _build_generator(tmp_path)
        backend = _ConfigurableImageBackend()
        gen._image_backend = backend
        src = _noise_png(tmp_path, "ref.png", 64, 64)
        compressing = threading.Event()
        release = threading.Event()
        cleaned: list[bool] = []

        @contextlib.contextmanager
        def _slow_payload(specs, *, limits, start_step=0):
            compressing.set()
            release.wait(5)
            try:
                yield start_step, []
            finally:
                cleaned.append(True)

        monkeypatch.setattr(reference_compression, "compressed_reference_payload", _slow_payload)
        task = asyncio.create_task(
            gen.generate_image_async(
                prompt="p",
                resource_type="storyboards",
                resource_id="E1S01",
                reference_images=[str(src)],
            )
        )
        await asyncio.to_thread(compressing.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await task
        assert cleaned == [True]
        assert backend.calls == []

    async def test_cancel_during_compressed_copy_cleanup_keeps_the_paid_result(self, tmp_path, monkeypatch):
        """供应商已返回后，取消落在线程里清理压缩副本的那一程：清理结算后照常提交并返回付费结果。"""
        from lib.references import reference_compression

        gen = _build_generator(tmp_path)
        backend = _ConfigurableImageBackend()
        gen._image_backend = backend
        src = _noise_png(tmp_path, "ref.png", 64, 64)
        cleaning = threading.Event()
        release = threading.Event()

        @contextlib.contextmanager
        def _slow_cleanup_payload(specs, *, limits, start_step=0):
            try:
                yield start_step, [reference_compression.CompressedRef(spec.source, spec.role) for spec in specs]
            finally:
                cleaning.set()
                release.wait(5)

        monkeypatch.setattr(reference_compression, "compressed_reference_payload", _slow_cleanup_payload)
        task = asyncio.create_task(
            gen.generate_image_async(
                prompt="p",
                resource_type="storyboards",
                resource_id="E1S01",
                reference_images=[str(src)],
            )
        )
        await asyncio.to_thread(cleaning.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        release.set()

        output_path, version = await task
        assert version == 1
        assert await asyncio.to_thread(output_path.read_bytes) == b"img"
        assert len(backend.calls) == 1

    async def test_backend_receives_compressed_copy_source_untouched(self, tmp_path):
        gen = _build_generator(tmp_path)
        backend = _ConfigurableImageBackend()
        gen._image_backend = backend

        src = _noise_png(tmp_path, "ref.png", 3000, 3000)
        src_bytes_before = src.read_bytes()

        await gen.generate_image_async(
            prompt="p",
            resource_type="storyboards",
            resource_id="E1S01",
            reference_images=[str(src)],
        )

        received = backend.received_refs[-1]
        assert len(received) == 1
        assert received[0] != src
        assert src.read_bytes() == src_bytes_before
        assert not received[0].exists()

    @pytest.mark.parametrize("failure_phase", ["submit", "download"])
    async def test_h3_413_only_resubmits_rejected_input(self, tmp_path, failure_phase):
        gen = _build_generator(tmp_path)
        gen._image_backend = MiniMaxH3ImageBackend(api_key="sk", base_url="https://203.0.113.10")
        gen._image_provider_id = "custom-h3"
        src = _noise_png(tmp_path, "ref.png", 1200, 1200)
        accepted = httpx2.Response(200, json={"data": [{"url": "https://203.0.113.7/out.png"}]})

        with capture_http() as router:
            edits = router.post("https://203.0.113.10/v1/images/edits").mock(
                side_effect=[httpx2.Response(413), accepted] if failure_phase == "submit" else None,
                return_value=accepted,
            )
            download = router.get("https://203.0.113.7/out.png").mock(
                return_value=httpx2.Response(413, text="Payload Too Large")
                if failure_phase == "download"
                else httpx2.Response(200, content=PNG_BYTES),
            )
            generate = gen.generate_image_async(
                prompt="p", resource_type="storyboards", resource_id="E1S01", reference_images=[str(src)]
            )
            if failure_phase == "download":
                with pytest.raises(httpx2.HTTPStatusError) as error:
                    await generate
                assert error.value.request.method == "GET"
                assert error.value.response.status_code == 413
                assert edits.call_count == 1
                assert gen.ledger.outcomes[0]["status"] == "failed"
            else:
                await generate
                assert edits.call_count == 2
                uploads = [request_form_files(call.request)[0][3] for call in edits.calls]
                assert len(uploads[1]) < len(uploads[0])
                assert gen.ledger.outcomes[0]["status"] == "success"
            assert download.call_count == 1
            assert len(gen.ledger.outcomes) == 1

    async def test_413_exhausted_raises_floor_records_failed(self, tmp_path):
        gen = _build_generator(tmp_path)
        backend = _ConfigurableImageBackend(fail_413_times=99)
        gen._image_backend = backend

        src = _noise_png(tmp_path, "ref.png", 800, 800)
        with pytest.raises(ReferencePayloadFloorError):
            await gen.generate_image_async(
                prompt="p",
                resource_type="storyboards",
                resource_id="E1S01",
                reference_images=[str(src)],
            )

        assert len(backend.calls) == LADDER_STEPS + 1
        assert len(gen.ledger.outcomes) == 1
        assert gen.ledger.outcomes[0]["status"] == "failed"

    async def test_t2i_no_refs_413_not_converted_to_floor(self, tmp_path):
        gen = _build_generator(tmp_path)
        backend = _ConfigurableImageBackend(fail_413_times=99)
        gen._image_backend = backend

        with pytest.raises(httpx2.HTTPStatusError):
            await gen.generate_image_async(
                prompt="p",
                resource_type="storyboards",
                resource_id="E1S01",
            )
        assert len(backend.calls) == 1
