"""Shared thin transport/external-boundary test stubs.

Only objects shared across multiple test files belong here.
Do NOT re-implement production business logic here; use real collaborators
(ProjectManager, ConfigService, SQLite DB) and stub only external boundaries.
"""

import ast
import asyncio
import functools
import importlib
import itertools
import json
import os
import sqlite3
import tempfile
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import portalocker

if TYPE_CHECKING:
    import pytest

    from lib.artifacts.version_manager import PaidVersionCommit
    from lib.generation.media_generator import MediaGenerator
    from tests.http_capture import HttpMockRoute, HttpMockRouter

#: Valid container headers for media download / upload stubs.
MP4_BYTES = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00mp4-bytes"
PNG_BYTES = b"\x89PNG\r\n\x1a\npng-bytes"


def intercept_sqlite_connect(monkeypatch: pytest.MonkeyPatch, replacement: Callable[..., sqlite3.Connection]) -> None:
    monkeypatch.setattr(sqlite3, "connect", replacement)


def intercept_file_replace(monkeypatch: pytest.MonkeyPatch, replacement: Callable[..., None]) -> None:
    monkeypatch.setattr(os, "replace", replacement)


@contextmanager
def captured_vertex_credentials() -> Generator[MagicMock]:
    """Stub Google service-account key parsing while capturing credential path & scopes."""
    with patch("google.oauth2.service_account.Credentials.from_service_account_file", autospec=True) as load:
        yield load


async def write_backend_output(path: Path, data: bytes) -> None:
    """Write stub backend output bytes off the event loop (matching real backends)."""

    def _write() -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    await asyncio.to_thread(_write)


def persist_fake_script(project_path: Path, script_file: object, script: object) -> None:
    """Write an episode script JSON under the project's scripts/ directory."""
    normalized = str(script_file).replace("\\", "/").removeprefix("scripts/")
    target = project_path / "scripts" / normalized
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")


def write_generation_targets(
    project_path: Path, *, segments: tuple[str, ...] = (), video_units: tuple[str, ...] = ()
) -> None:
    """Write minimal project.json + episode_1.json declaring target segment / video_unit IDs."""
    (project_path / "project.json").write_text(
        json.dumps({"episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}]}), encoding="utf-8"
    )
    persist_fake_script(
        project_path,
        "episode_1.json",
        {
            "segments": [{"segment_id": item_id} for item_id in segments],
            "video_units": [{"unit_id": item_id} for item_id in video_units],
        },
    )


def select_formal_video(
    generator: MediaGenerator,
    *,
    resource_type: str = "reference_videos",
    resource_id: str = "E1U1",
    prompt: str = "",
) -> Callable[[Path, Path, int, Mapping[str, Any]], PaidVersionCommit]:
    """Build the minimal paid-video formal commit callback used by generator tests."""

    def _commit(
        staged_file: Path,
        current_file: Path,
        duration_seconds: int,
        version_metadata: Mapping[str, Any],
    ) -> PaidVersionCommit:
        return generator.versions.commit_staged_paid_version(
            resource_type=resource_type,
            resource_id=resource_id,
            prompt=prompt,
            staged_file=staged_file,
            current_file=current_file,
            select_current=True,
            duration_seconds=duration_seconds,
            **version_metadata,
        )

    return _commit


class FakeTextGenerator:
    """LLM text-backend transport stub: replays queued responses/exceptions and records requests."""

    planning_output_budget = 64000
    model = "fake-text"

    def __init__(self, *responses: str | BaseException):
        self._responses = list(responses)
        self.requests: list[Any] = []
        self.require_complete: list[bool] = []

    async def create(self, _task_type: object, _project_name: str | None = None, **_kwargs: Any) -> FakeTextGenerator:
        return self

    async def generate(self, request: Any, project_name: str | None = None, *, require_complete: bool = False) -> Any:
        from lib.backends.text_backends.base import TextGenerationResult

        self.requests.append(request)
        self.require_complete.append(require_complete)
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return TextGenerationResult(text=response, provider="fake", model="fake-text")


def fake_reference_request_facts(
    *,
    durations: tuple[int, ...] = (),
    failures: Mapping[str, Any] | None = None,
    **overrides: Any,
):
    """Per-bucket video request facts lookup stub for reference-route projection tests."""
    from tests.factories import make_video_request_facts

    async def lookup(generation_type):
        if failures is not None and generation_type in failures:
            return failures[generation_type]
        fields: dict[str, Any] = {
            "route": "reference_video",
            "generation_type": generation_type,
            "provider_id": "fake",
            "model_id": "fake-model",
            "resolution": "1080p",
            "supported_durations": durations,
            "allowed_durations": durations,
            "max_reference_images": 9,
            "audio_switch_controllable": True,
        }
        fields.update(overrides)
        return make_video_request_facts(**fields)

    return lookup


def fake_reference_request_projector(
    *,
    durations: tuple[int, ...] | None = None,
    max_reference_images: int | None = 9,
    text_to_video: bool = True,
    request_facts=None,
):
    """Run real ReferenceUnitRequestProjector with stubbed video request facts."""
    from lib.script.reference_video.request_projection import (
        FilesystemReferenceAssets,
        ReferenceRequestOptions,
        ReferenceUnitRequestProjection,
        ReferenceUnitRequestProjector,
        resolve_reference_assets,
    )

    if request_facts is not None:
        facts_lookup = request_facts
    else:
        if durations is None:
            raise ValueError("durations are required when request_facts are not supplied")
        facts_lookup = fake_reference_request_facts(
            durations=durations,
            max_reference_images=max_reference_images,
            text_to_video=text_to_video,
        )

    async def _project(
        *,
        project: dict,
        script: dict,
        unit: dict,
        project_path: Path,
        options: ReferenceRequestOptions | None = None,
        **_kwargs: object,
    ) -> ReferenceUnitRequestProjection:
        return await ReferenceUnitRequestProjector(
            facts_lookup,
            FilesystemReferenceAssets(project_path),
        ).project_current(
            project=project,
            script=script,
            unit=unit,
            resolved_assets=resolve_reference_assets(project, project_path, unit),
            options=options,
        )

    return _project


class FakeConfigResolver:
    """Thin capability-resolver stub for tests that do not seed a config DB.

    Kept minimal to serve frozen script-review and agent-toolset harnesses without
    duplicating capability synthesis logic.
    """

    def __init__(
        self,
        *,
        supported_durations: tuple[int, ...] | list[int] = (4, 6, 8),
        default_duration: int | None = 4,
        provider_id: str = "fake",
        model: str = "fake-video",
        requested_generate_audio: bool = True,
        error: BaseException | None = None,
        image_backend_error: BaseException | None = None,
        **extra: Any,
    ) -> None:
        durations = list(supported_durations)
        self._base: dict[str, Any] = {
            "provider_id": provider_id,
            "model": model,
            "supported_durations": durations,
            "max_duration": max(durations) if durations else 0,
            "max_reference_images": 3,
            "max_reference_audio_count": 0,
            "reference_audio_per_image": False,
            "generate_audio": True,
            "requested_generate_audio": requested_generate_audio,
            "voice_consistency": "soft",
            "source": "registry",
            "default_duration": default_duration,
            **extra,
        }
        self._error = error
        self._image_backend_error = image_backend_error
        self.generation_type_calls: list[str | None] = []
        self.project_payloads: list[dict[str, Any]] = []
        self.image_generation_type_calls: list[str | None] = []

    @asynccontextmanager
    async def session(self, *, snapshot_settings: bool = False):
        del snapshot_settings
        yield self

    async def configured_video_identity(self, *args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        raise ValueError("FakeConfigResolver does not implement execution model resolution")

    def _resolve(self, generation_type: str | None) -> dict[str, Any]:
        self.generation_type_calls.append(generation_type)
        if self._error is not None:
            raise self._error
        return dict(self._base)

    async def video_capabilities_for_project(
        self,
        project: dict[str, Any],
        *,
        generation_type: str | None = None,
    ) -> dict[str, Any]:
        self.project_payloads.append(project)
        return self._resolve(generation_type)

    def fake_video_read_snapshot(self, project: dict[str, Any] | None, generation_type: str | None = None) -> Any:
        from lib.capabilities.kernel import AudioProtocol, Endpoint, resolve
        from lib.video_runtime.resolution import VideoReadSnapshot

        if project is not None:
            self.project_payloads.append(project)
        caps = self._resolve(generation_type)
        durations = tuple(caps.get("supported_durations") or ())
        endpoint = Endpoint(
            "video",
            slots=frozenset({"text_to_video", "first_frame", "last_frame", "reference_images"}),
            audio=AudioProtocol.SWITCH,
            defaults={"durations": durations},
        )
        snapshot = resolve(
            endpoint,
            facts={"durations": durations},
            provider_id=str(caps.get("provider_id", "fake")),
            model_id=str(caps.get("model", "fake-video")),
        )
        return VideoReadSnapshot(snapshot=snapshot, requested_audio=bool(caps.get("requested_generate_audio", True)))

    async def configured_image_identity(
        self,
        project: dict[str, Any] | None,
        payload: dict[str, Any] | None,
        generation_type: str,
    ) -> Any:
        from lib.config.resolver import ProviderModel

        del project, payload
        self.image_generation_type_calls.append(generation_type)
        if self._image_backend_error is not None:
            raise self._image_backend_error
        return ProviderModel("gemini-aistudio", "gemini-3-pro-image")

    async def video_generate_audio_for_project(self, project: dict[str, Any] | None) -> bool:
        del project
        return bool(self._base["requested_generate_audio"])

    async def video_generate_audio(self, project_name: str | None = None) -> bool:
        del project_name
        return bool(self._base["requested_generate_audio"])

    async def reference_payload_limits(self, provider_id: str | None = None) -> tuple[int, int]:
        from lib.config.service import DEFAULT_REFERENCE_SINGLE_MAX_BYTES, DEFAULT_REFERENCE_TOTAL_MAX_BYTES

        del provider_id
        return DEFAULT_REFERENCE_TOTAL_MAX_BYTES, DEFAULT_REFERENCE_SINGLE_MAX_BYTES


class _SteppingClock:
    def __init__(self, step: float) -> None:
        self._ticks = itertools.count(0.0, step)

    def monotonic(self) -> float:
        return next(self._ticks)

    async def sleep(self, delay: float) -> None:
        await asyncio.sleep(0)


@contextmanager
def bounded_poll_clock(step: float = 30.0) -> Generator[None]:
    """Bind a zero-sleep stepping AsyncClock for retry/polling loops."""
    from lib.infra.retry import bind_clock

    with bind_clock(_SteppingClock(step)):
        yield


@contextmanager
def captured_provider_job_ids(fail: Exception | None = None) -> Generator[list[dict[str, Any]]]:
    """Capture persist_provider_job_id boundary calls without touching DB."""
    records: list[dict[str, Any]] = []

    async def _record(
        task_id: str,
        job_id: str,
        *,
        provider: str,
        endpoint: str | None = None,
        base_url: str | None = None,
    ) -> None:
        if fail is not None:
            raise fail
        records.append(
            {"task_id": task_id, "job_id": job_id, "provider": provider, "endpoint": endpoint, "base_url": base_url}
        )

    with patch("lib.backends.backend_runtime.persist_provider_job_id", _record):
        yield records


def ark_video_routes(
    router: HttpMockRouter, task_id: str, video_url: str, *, seed: int | None = None, tokens: int | None = None
) -> HttpMockRoute:
    """Register a standard Ark video submit + succeeded poll route pair."""
    tasks = "https://ark.cn-beijing.volces.com/api/v3/contents/generations/tasks"
    submit = router.post(tasks).respond(200, json={"id": task_id})
    router.get(f"{tasks}/{task_id}").respond(
        200,
        json={
            "status": "succeeded",
            "content": {"video_url": video_url},
            "seed": seed,
            "usage": {"completion_tokens": tokens} if tokens is not None else None,
        },
    )
    return submit


@contextmanager
def captured_grok_clients(module: str, client: Any = None) -> Generator[list[dict[str, Any]]]:
    created: list[dict[str, Any]] = []
    instance = MagicMock() if client is None else client

    def _create(**kwargs: Any) -> Any:
        created.append(kwargs)
        return instance

    with patch(f"{module}.create_grok_client", _create):
        yield created


@contextmanager
def captured_openai_clients(client: Any = None) -> Generator[list[dict[str, Any]]]:
    created: list[dict[str, Any]] = []
    instance = AsyncMock() if client is None else client

    def _create(**kwargs: Any) -> Any:
        created.append(kwargs)
        return instance

    with patch("lib.backends.openai_shared.AsyncOpenAI", _create):
        yield created


@contextmanager
def patched_genai_client(client: Any = None, *, error: Exception | None = None) -> Generator[Any]:
    with patch("google.genai.Client", side_effect=error) as factory:
        if client is not None:
            factory.return_value = client
        yield factory


class _BlockingFileReadGate:
    """Gate a synchronous Path read to verify async callers offload it off the event loop."""

    TIMEOUT_SECONDS = 5.0

    def __init__(self, path: Path, method: str) -> None:
        self.path = path
        self.method = method
        self.event_loop_blocked = False
        self._started = threading.Event()
        self._release = threading.Event()

    def enter_read(self) -> None:
        self._started.set()
        if not self._release.wait(self.TIMEOUT_SECONDS):
            self.event_loop_blocked = True

    async def wait_until_read_started(self) -> None:
        started = await asyncio.to_thread(self._started.wait, self.TIMEOUT_SECONDS)
        assert started, f"{self.path.name} 的 {self.method} 未在 {self.TIMEOUT_SECONDS} 秒内开始"

    def release(self) -> None:
        self._release.set()

    def assert_read_was_offloaded(self) -> None:
        assert not self.event_loop_blocked, f"{self.path.name} 的 {self.method} 卡在事件循环线程上：该读未卸载到线程"


@contextmanager
def blocking_file_read_gate(
    monkeypatch: Any, path: Path, *, method: str = "read_bytes"
) -> Generator[_BlockingFileReadGate]:
    gate = _BlockingFileReadGate(path, method)
    original = getattr(Path, method)
    target = path.resolve()

    def gated(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.resolve() == target:
            gate.enter_read()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, gated)
    try:
        yield gate
    finally:
        gate.release()


def hook_claim_recheck(monkeypatch, *, before=None, after_first_pass=None) -> None:
    """Inject a concurrent artifact mutation around assert_current_artifact_input_claims_usable."""
    from server.services.tasks import generation_tasks

    real_recheck = generation_tasks.assert_current_artifact_input_claims_usable
    fired = False

    def _recheck(*args, **kwargs):
        nonlocal fired
        if before is not None:
            before()
        result = real_recheck(*args, **kwargs)
        if after_first_pass is not None and not fired:
            fired = True
            after_first_pass()
        return result

    monkeypatch.setattr(generation_tasks, "assert_current_artifact_input_claims_usable", _recheck)


async def refuse_resume_execution(task: dict[str, Any], *, job_id: str) -> dict[str, Any]:
    raise AssertionError(f"unexpected resume execution: {task.get('task_id')}")


class HangingProcess:
    """Subprocess boundary stub that hangs until terminated or killed."""

    def __init__(self, *, honors_terminate: bool) -> None:
        self._honors_terminate = honors_terminate
        self._exited = asyncio.Event()
        self.waiting = asyncio.Event()
        self.terminate_requested = asyncio.Event()
        self.returncode: int | None = None
        self.signals: list[str] = []

    def terminate(self) -> None:
        self.signals.append("terminate")
        self.terminate_requested.set()
        if self._honors_terminate:
            self._exit(-15)

    def kill(self) -> None:
        self.signals.append("kill")
        self._exit(-9)

    def _exit(self, code: int) -> None:
        self.returncode = code
        self._exited.set()

    async def wait(self) -> int:
        self.waiting.set()
        await self._exited.wait()
        assert self.returncode is not None
        return self.returncode

    async def communicate(self) -> tuple[bytes, None]:
        await self.wait()
        return b"", None


def use_private_tempdir(monkeypatch, root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def observe_file_lock_contention(monkeypatch) -> asyncio.Event:
    contended = asyncio.Event()
    lock = portalocker.lock

    def observe_lock_attempt(handle, flags):
        try:
            lock(handle, flags)
        except portalocker.AlreadyLocked:
            contended.set()
            raise

    monkeypatch.setattr(portalocker, "lock", observe_lock_attempt)
    return contended


_REPO_ROOT = Path(__file__).resolve().parent.parent


@functools.cache
def _project_manager_consumers() -> tuple[tuple[str, str], ...]:
    consumers: list[tuple[str, str]] = []
    for root in ("lib", "server"):
        for path in sorted((_REPO_ROOT / root).rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if "get_project_manager" not in text:
                continue
            tree = ast.parse(text, filename=str(path))
            parts = path.relative_to(_REPO_ROOT).with_suffix("").parts
            if parts[-1] == "__init__":
                parts = parts[:-1]
            module_name = ".".join(parts)
            if module_name == "lib.project.project_manager":
                continue
            for node in tree.body:
                if not isinstance(node, ast.ImportFrom):
                    continue
                consumers.extend(
                    (module_name, alias.asname or alias.name)
                    for alias in node.names
                    if alias.name == "get_project_manager"
                )
    return tuple(consumers)


def use_project_manager(monkeypatch, pm: Any) -> None:
    """Bind *pm* across lib.project.project_manager and all top-level importers."""

    def _for_pm() -> Any:
        return pm

    consumers = [(importlib.import_module(name), attr) for name, attr in _project_manager_consumers()]
    source = importlib.import_module("lib.project.project_manager")
    store = importlib.import_module("lib.project.project_store")
    for module, attr in consumers:
        monkeypatch.setattr(module, attr, _for_pm)
    monkeypatch.setattr(store, "get_project_manager", _for_pm)
    monkeypatch.setattr(source, "get_project_manager", _for_pm)


def use_generation_context(monkeypatch, resolve: Callable[..., Any]) -> None:
    async def _resolve(*args, **kwargs):
        ctx = await resolve(*args, **kwargs)
        generator = getattr(ctx, "generator", None)
        if isinstance(generator, MagicMock) and not isinstance(generator.choose_reference_image_assets, AsyncMock):
            generator.choose_reference_image_assets = AsyncMock(side_effect=lambda sources: (None,) * len(sources))
        return ctx

    monkeypatch.setattr("server.services.tasks.formal_image_commit.resolve_generation_context", _resolve)
    monkeypatch.setattr("server.services.tasks.generation_tasks.resolve_generation_context", _resolve)
    monkeypatch.setattr("server.services.tasks.reference_video_tasks.resolve_generation_context", _resolve)


def use_image_admission_context(monkeypatch, resolve: Callable[..., Any]) -> None:
    monkeypatch.setattr("server.services.admission.image_references.resolve_generation_context", resolve)


def use_video_thumbnail_extractor(monkeypatch, extract: Callable[..., Any]) -> None:
    monkeypatch.setattr("server.services.tasks.generation_tasks.extract_video_thumbnail", extract)
    monkeypatch.setattr("server.services.tasks.reference_video_tasks.extract_video_thumbnail", extract)


def use_text_generator(monkeypatch, create: Callable[..., Any]) -> None:
    monkeypatch.setattr("lib.backends.text_generator.TextGenerator.generate", create)


class _MonkeypatchFinalizer:
    """Run *callback* in LIFO order when pytest.MonkeyPatch.undo() tears down."""

    def __init__(self, callback: Callable[[], None]) -> None:
        self._callback = callback
        self._armed = False

    @property
    def armed(self) -> bool:
        return self._armed

    @armed.setter
    def armed(self, value: bool) -> None:
        if self._armed and not value:
            self._callback()
        self._armed = value


def bind_session_factory(monkeypatch: pytest.MonkeyPatch, factory: Any, *, engine: Any = None) -> None:
    """Bind lib.db.engine runtime database for the test and restore on monkeypatch teardown."""
    from lib.db.engine import RuntimeDatabaseBinding, set_runtime_database

    previous = set_runtime_database(RuntimeDatabaseBinding(engine=engine, session_factory=factory))
    finalizer = _MonkeypatchFinalizer(lambda: set_runtime_database(previous))
    monkeypatch.setattr(finalizer, "armed", True)


def use_object_storage_sdk(monkeypatch, factory: Callable[..., Any]) -> None:
    monkeypatch.setattr("lib.object_storage.client.create_sdk_client", factory)


def s3_client_error(status: int, code: str, message: str = "failed", operation: str = "S3Operation") -> Any:
    from botocore.exceptions import ClientError

    return ClientError(
        {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {"HTTPStatusCode": status}},
        operation,
    )


def use_artifact_registration(monkeypatch, register: Callable[..., Any]) -> None:
    monkeypatch.setattr("lib.artifacts.artifact_activation.register_current_artifact_if_provable", register)


def use_upload_claim_registration(monkeypatch, register: Callable[..., Any]) -> None:
    monkeypatch.setattr("server.services.currency.upload_finalize.register_current_resource_artifact", register)


def use_reference_projection(monkeypatch, project: Callable[..., Any]) -> None:
    monkeypatch.setattr("server.routers.generation.reference_videos.project_reference_unit_request", project)
    monkeypatch.setattr("server.services.admission.video_batch_admission.project_reference_unit_request", project)


def use_active_tasks_lookup(monkeypatch, lookup: Callable[..., Any]) -> None:
    monkeypatch.setattr("server.services.admission.video_batch_admission.get_active_tasks_for_resources", lookup)


def fail_project_json_write(monkeypatch, project_file: Path, *, after_write: bool = False) -> None:
    """``ProjectManager`` 写 *project_file* 时抛 ``OSError("injected project write failure")``，其余文件照常写。

    文件系统边界上的失败注入：用来验证 project.json 写失败时清单与磁盘文件保持一致。
    """
    import lib.project.asset_operations as asset_operations_module
    import lib.project.project_manager as project_manager_module
    import lib.project.project_store as project_store_module
    import lib.project.script_store as script_store_module

    real_write = project_store_module.atomic_write_json

    def _fail_project_write(path, data):
        if path == project_file:
            if after_write:
                real_write(path, data)
            raise OSError("injected project write failure")
        return real_write(path, data)

    for target_mod in (
        project_manager_module,
        project_store_module,
        script_store_module,
        asset_operations_module,
    ):
        monkeypatch.setattr(target_mod, "atomic_write_json", _fail_project_write)


_QUEUE_OVERRIDE_GEN: list[int] = [0]
_QUEUE_OVERRIDE_BASE: list[Any] = []
_QUEUE_OVERRIDE_STACK: list[tuple[object, Any]] = []


def use_generation_queue(monkeypatch, queue: Any) -> None:
    import lib.generation.generation_queue as generation_queue_module

    if _QUEUE_OVERRIDE_STACK and generation_queue_module._QUEUE_INSTANCE is not _QUEUE_OVERRIDE_STACK[-1][1]:
        _QUEUE_OVERRIDE_GEN[0] += 1
        _QUEUE_OVERRIDE_STACK.clear()
        _QUEUE_OVERRIDE_BASE.clear()

    if not _QUEUE_OVERRIDE_STACK:
        _QUEUE_OVERRIDE_BASE[:] = [generation_queue_module._QUEUE_INSTANCE]
    gen = _QUEUE_OVERRIDE_GEN[0]
    token = object()
    _QUEUE_OVERRIDE_STACK.append((token, queue))
    generation_queue_module._QUEUE_INSTANCE = queue

    def _restore() -> None:
        if _QUEUE_OVERRIDE_GEN[0] != gen:
            return
        active_top = _QUEUE_OVERRIDE_STACK[-1][1] if _QUEUE_OVERRIDE_STACK else None
        _QUEUE_OVERRIDE_STACK[:] = [entry for entry in _QUEUE_OVERRIDE_STACK if entry[0] is not token]
        if generation_queue_module._QUEUE_INSTANCE is active_top:
            if _QUEUE_OVERRIDE_STACK:
                generation_queue_module._QUEUE_INSTANCE = _QUEUE_OVERRIDE_STACK[-1][1]
            elif _QUEUE_OVERRIDE_BASE:
                generation_queue_module._QUEUE_INSTANCE = _QUEUE_OVERRIDE_BASE.pop()
        else:
            _QUEUE_OVERRIDE_GEN[0] += 1
            _QUEUE_OVERRIDE_STACK.clear()
            _QUEUE_OVERRIDE_BASE.clear()

    finalizer = _MonkeypatchFinalizer(_restore)
    monkeypatch.setattr(finalizer, "armed", True)


def use_video_read_bucket(monkeypatch, handler: Callable[..., Any]) -> None:
    from lib.video_runtime.resolution import VideoRuntime

    monkeypatch.setattr(VideoRuntime, "read_bucket", handler)


def use_image_read_bucket(monkeypatch, handler: Callable[..., Any]) -> None:
    from lib.video_runtime.image_resolution import ImageRuntime

    monkeypatch.setattr(ImageRuntime, "read_bucket", handler)


def use_image_read_identity(monkeypatch, handler: Callable[..., Any]) -> None:
    from lib.video_runtime.image_resolution import ImageRuntime

    monkeypatch.setattr(ImageRuntime, "read_identity", handler)


def use_audio_read_identity(monkeypatch, handler: Callable[..., Any]) -> None:
    from lib.video_runtime.audio import AudioRuntime

    monkeypatch.setattr(AudioRuntime, "read_identity", handler)


def use_image_assembler(monkeypatch, assemble: Callable[..., Any]) -> None:
    monkeypatch.setattr("server.services.tasks.generation_context.assemble_image", assemble)


async def stage_and_commit(commit_formal_output, staged: Path, current: Path, content: bytes, metadata: dict) -> int:
    def _run() -> int:
        staged.write_bytes(content)
        return commit_formal_output(staged, current, metadata)

    return await asyncio.to_thread(_run)
