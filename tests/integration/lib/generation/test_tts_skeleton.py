"""TTS 骨架跨层集成测试：generate_audio_async + 真实 VersionManager + 用量结算 + 真实队列与 worker audio lane。"""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, ClassVar

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from lib.artifacts.version_manager import VersionManager
from lib.backends.audio_backends.base import AudioCapability, AudioSynthesisResult
from lib.billing.metering import Usage
from lib.config.resolver import ProviderModel
from lib.db.base import Base
from lib.db.models.api_call import ApiCall
from lib.db.repositories.usage_repo import SettlementInput, UsageRepository
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_worker import CapacityTable, GenerationWorker
from lib.generation.media_generator import MediaGenerator
from tests.fakes import refuse_resume_execution, use_audio_read_identity, write_backend_output
from tests.integration.lib.generation.worker_support import db_queue, seed_running_task, task_status


class _FakeAudioBackend:
    name = "fake-audio"
    model = "tts-model"
    capabilities: ClassVar[set[AudioCapability]] = {AudioCapability.TEXT_TO_SPEECH}

    def __init__(self):
        self.calls = []

    async def synthesize(self, request):
        self.calls.append(request)
        await write_backend_output(request.output_path, b"RIFFfakewav")
        return AudioSynthesisResult(
            provider=self.name, model=self.model, text=request.text, output_path=request.output_path
        )


class _FakeLedgerCall:
    def __init__(self, call_id):
        self.call_id = call_id
        self.declared = False
        self.result = None

    def success(self, result):
        self.declared = True
        self.result = result


class _FakeLedger:
    """记账账本假实现：捕获记账括号入参与递交的 backend 结果对象。"""

    def __init__(self):
        self.started = []
        self.outcomes = []
        self._n = 0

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
    gen = object.__new__(MediaGenerator)
    gen.project_path = tmp_path / "projects" / "demo"
    gen.project_path.mkdir(parents=True, exist_ok=True)
    gen.project_name = "demo"
    gen._rate_limiter = None
    gen._image_backend = None
    gen._video_backend = None
    gen._audio_backend = _FakeAudioBackend()
    gen._audio_provider_id = "fake-audio"
    gen._user_id = "default"
    gen._config = None
    gen.versions = VersionManager(gen.project_path)
    gen.ledger = _FakeLedger()
    return gen


class TestGenerateAudioAsync:
    async def test_success_and_regeneration_track_versions(self, tmp_path: Path):
        gen = _build_generator(tmp_path)
        output_path, version = await gen.generate_audio_async(text="你好世界", resource_id="E1S01", voice="Cherry")
        assert output_path.relative_to(gen.project_path) == Path("audio/segment_E1S01.wav")
        assert output_path.read_bytes() == b"RIFFfakewav"
        assert gen._audio_backend.calls[0].output_path != output_path
        assert not gen._audio_backend.calls[0].output_path.exists()
        assert version == 1
        assert (gen.project_path / "versions" / "audio").is_dir()
        assert gen.ledger.started[0]["call_type"] == "audio"
        assert gen.ledger.started[0]["model"] == "tts-model"
        assert gen.ledger.outcomes[0]["status"] == "success"
        assert gen.ledger.outcomes[0]["result"].text == "你好世界"

        _, version2 = await gen.generate_audio_async(text="第二次", resource_id="E1S01", voice="Cherry")
        assert version2 == 2
        history = gen.versions.get_versions("audio", "E1S01")
        assert history["current_version"] == 2
        assert [record["prompt"] for record in history["versions"]] == ["你好世界", "第二次"]

    async def test_before_submit_failure_prevents_audio_backend_call(self, tmp_path: Path):
        gen = _build_generator(tmp_path)

        async def _reject() -> None:
            raise ValueError("formal input is no longer admitted")

        with pytest.raises(ValueError, match="no longer admitted"):
            await gen.generate_audio_async(
                text="你好世界",
                resource_id="E1S01",
                voice="Cherry",
                before_submit=_reject,
            )

        assert gen._audio_backend.calls == []
        assert gen.ledger.outcomes[-1]["status"] == "failed"

    @pytest.mark.parametrize("failure", [RuntimeError("boom"), asyncio.CancelledError()])
    async def test_backend_failure_or_cancellation_preserves_existing_formal_audio(
        self, tmp_path: Path, failure: BaseException
    ):
        gen = _build_generator(tmp_path)
        formal = gen.project_path / "audio" / "segment_E1S04.wav"
        formal.parent.mkdir(parents=True)
        formal.write_bytes(b"paid-old-audio")

        async def _overwrite_then_fail(request):
            await write_backend_output(request.output_path, b"broken-new-audio")
            raise failure

        gen._audio_backend.synthesize = _overwrite_then_fail
        with pytest.raises(type(failure)):
            await gen.generate_audio_async(text="new", resource_id="E1S04", voice="Cherry")

        assert formal.read_bytes() == b"paid-old-audio"
        assert list(formal.parent.iterdir()) == [formal]
        assert gen.versions.get_versions("audio", "E1S04")["versions"] == []
        if isinstance(failure, Exception):
            assert gen.ledger.outcomes[-1]["status"] == "failed"

    async def test_no_backend_raises(self, tmp_path: Path):
        gen = _build_generator(tmp_path)
        gen._audio_backend = None
        with pytest.raises(RuntimeError):
            await gen.generate_audio_async(text="x", resource_id="E1S03", voice="Cherry")

    @pytest.mark.parametrize("failure", [RuntimeError("manifest failed"), asyncio.CancelledError()])
    async def test_finalize_failure_or_cancellation_preserves_formal_audio_and_current_version(
        self,
        tmp_path: Path,
        failure: BaseException,
    ):
        gen = _build_generator(tmp_path)
        formal = gen.project_path / "audio" / "segment_E1S07.wav"
        formal.parent.mkdir(parents=True)
        formal.write_bytes(b"paid-old-audio")
        old_version = gen.versions.add_version("audio", "E1S07", "old text", source_file=formal)

        def _commit(staged_path: Path, output_path: Path) -> int:
            def _fail_after_promotion() -> None:
                raise failure

            return gen.versions.commit_staged_version(
                resource_type="audio",
                resource_id="E1S07",
                prompt="new text",
                staged_file=staged_path,
                current_file=output_path,
                on_commit=_fail_after_promotion,
            )

        with pytest.raises(type(failure)):
            await gen.generate_audio_async(
                text="new text",
                resource_id="E1S07",
                voice="Cherry",
                commit_staged=_commit,
            )

        assert formal.read_bytes() == b"paid-old-audio"
        history = gen.versions.get_versions("audio", "E1S07")
        assert history["current_version"] == old_version
        assert [record["prompt"] for record in history["versions"]] == ["old text"]
        assert not any(path.name.startswith(".segment_E1S07") for path in formal.parent.iterdir())

    async def test_paid_history_only_commit_does_not_require_a_formal_audio_file(self, tmp_path: Path):
        gen = _build_generator(tmp_path)

        def _commit(staged_path: Path, output_path: Path):
            return gen.versions.commit_staged_paid_version(
                resource_type="audio",
                resource_id="E1S08",
                prompt="late text",
                staged_file=staged_path,
                current_file=output_path,
                select_current=False,
            )

        output_path, version = await gen.generate_audio_async(
            text="late text",
            resource_id="E1S08",
            voice="Cherry",
            commit_staged=_commit,
        )

        assert version == 1
        assert not output_path.exists()
        history = gen.versions.get_versions("audio", "E1S08")
        assert history["current_version"] == 0
        assert (gen.project_path / history["versions"][0]["file"]).read_bytes() == b"RIFFfakewav"


class TestAudioCallSettlement:
    async def test_audio_call_settles_as_a_cny_cost_row(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                repo = UsageRepository(session)
                call_id = await repo.start_call(
                    project_name="demo", call_type="audio", model="qwen3-tts-flash", provider="dashscope"
                )
                await repo.finish_call(
                    call_id,
                    status="success",
                    settlement=SettlementInput(usage_tokens=1500, usage=(Usage(text="念" * 1500),)),
                )
                stored = (await session.execute(select(ApiCall))).scalars().all()
                assert [row.call_type for row in stored] == ["audio"]
                assert stored[0].currency == "CNY"
                assert stored[0].cost_amount is not None
                assert stored[0].cost_amount > 0
        finally:
            await engine.dispose()


@pytest.mark.usefixtures("worker_db")
class TestAudioQueueAndWorkerLane:
    async def test_tts_enqueue_records_resolved_audio_provider(self, worker_db, tmp_path, monkeypatch):
        from tests.integration.lib.generation.worker_support import use_worker_project

        async def _read_identity(self, project, payload=None):
            del self, project, payload
            return ProviderModel("dashscope", "qwen3-tts-flash")

        use_worker_project(monkeypatch, tmp_path, {})
        use_audio_read_identity(monkeypatch, _read_identity)
        queue = GenerationQueue(session_factory=worker_db)
        enqueued = await queue.enqueue_task(
            project_name="demo",
            task_type="tts",
            media_type="audio",
            resource_id="E1S01",
            payload={},
            script_file="ep1.json",
        )
        row = await queue.get_task(enqueued["task_id"])
        assert row is not None
        assert row["provider_id"] == "dashscope"

    async def test_audio_lane_claims_projects_provider_and_respects_capacity(
        self, concurrent_session_factory, tmp_path, monkeypatch
    ):
        from lib.config.service import ConfigService
        from tests.fakes import bind_session_factory
        from tests.integration.lib.generation.worker_support import use_worker_project

        factory = concurrent_session_factory
        bind_session_factory(monkeypatch, factory)
        use_worker_project(monkeypatch, tmp_path, {})
        async with factory() as session:
            await ConfigService(session).set_provider_config("dashscope", "audio_max_workers", "1")
            await session.commit()
        queue = db_queue(factory)
        await seed_running_task(
            factory,
            "audio-1",
            task_type="tts",
            media_type="audio",
            status="queued",
            started_at=None,
            provider_id=None,
            payload_json={"audio_provider": "dashscope", "audio_model": "qwen3-tts-flash"},
        )
        await seed_running_task(
            factory,
            "audio-2",
            task_type="tts",
            media_type="audio",
            resource_id="E1S02",
            status="queued",
            started_at=None,
            provider_id="dashscope",
        )

        first_started = asyncio.Event()
        release_first = asyncio.Event()
        second_succeeded = asyncio.Event()
        claimed_calls: list[tuple[str, str]] = []
        orig_mark_succeeded = queue.mark_task_succeeded

        async def _track_succeeded(task_id: str, *args: Any, **kwargs: Any):
            result = await orig_mark_succeeded(task_id, *args, **kwargs)
            if task_id == "audio-2":
                second_succeeded.set()
            return result

        monkeypatch.setattr(queue, "mark_task_succeeded", _track_succeeded)

        async def _execute(task: dict[str, Any], *, claimed_provider_id: str) -> dict[str, Any]:
            claimed_calls.append((task["task_id"], claimed_provider_id))
            if task["task_id"] == "audio-1":
                first_started.set()
                await release_first.wait()
            return {"ok": True}

        worker = GenerationWorker(
            queue=queue,
            capacity=CapacityTable(
                _limits={"dashscope": {"image": 0, "video": 0, "audio": 1}},
                _defaults={"image": 5, "video": 3, "audio": 10},
            ),
            lanes=("audio",),
            executor=_execute,
            resume_executor=refuse_resume_execution,
        )
        worker.poll_interval = 0.01
        worker.heartbeat_interval = 0.01
        await worker.start()
        try:
            await asyncio.wait_for(first_started.wait(), timeout=3)
            # audio capacity=1 prevents audio-2 from starting while audio-1 holds the slot
            assert await task_status(factory, "audio-2") == "queued"
            assert claimed_calls == [("audio-1", "dashscope")]
            release_first.set()
            await asyncio.wait_for(second_succeeded.wait(), timeout=3)
        finally:
            release_first.set()
            await worker.stop()

        assert claimed_calls == [("audio-1", "dashscope"), ("audio-2", "dashscope")]
        assert (await queue.get_task("audio-1"))["provider_id"] == "dashscope"

    async def test_orphan_audio_running_marked_restart_lost(self, worker_db, monkeypatch):
        queue = db_queue(worker_db)
        orphan_failed = asyncio.Event()
        orig_mark_failed = queue.mark_task_failed

        async def _track_failed(task_id: str, *args: Any, **kwargs: Any):
            result = await orig_mark_failed(task_id, *args, **kwargs)
            if task_id == "A1":
                orphan_failed.set()
            return result

        monkeypatch.setattr(queue, "mark_task_failed", _track_failed)
        await seed_running_task(
            worker_db,
            "A1",
            task_type="tts",
            media_type="audio",
            status="running",
            provider_id="dashscope",
        )
        worker = GenerationWorker(
            queue=queue,
            capacity=CapacityTable(_limits={}, _defaults={"image": 5, "video": 3, "audio": 10}),
            executor=lambda *_a, **_kw: asyncio.sleep(0),
            resume_executor=refuse_resume_execution,
        )
        worker.poll_interval = 0.01
        worker.heartbeat_interval = 0.01
        await worker.start()
        try:
            await asyncio.wait_for(orphan_failed.wait(), timeout=3)
        finally:
            await worker.stop()

        row = await queue.get_task("A1")
        assert row is not None
        assert (row["status"], row["error_message"]) == ("failed", "[restart_lost_audio]")
