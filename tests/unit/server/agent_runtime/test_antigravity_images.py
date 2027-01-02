import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from lib.agent.image_generation import supports_agent_images
from lib.backends.image_backends.base import (
    ImageCapabilityError,
    ImageGenerationRequest,
    ImageOutputFormatError,
    ImageOutputMissingError,
    ReferenceImage,
    per_image_usage,
)
from lib.billing.call_failure import CallErrorCode, classify_call_failure
from lib.db.models.agent import Agent
from server.agent_runtime import image_adapters
from server.agent_runtime.driver import EngineAuthProbe, EngineSessionHandle, EngineSessionSpec
from server.agent_runtime.drivers import acp
from server.agent_runtime.image_adapters import antigravity, get_adapter_for_agent
from server.agent_runtime.image_adapters.base import AgentImageInputFidelityError, AgentImageQuotaExceededError


@pytest.fixture
def agent(tmp_path):
    return Agent(
        id=8,
        engine_kind="acp",
        source_kind="oauth",
        billing_mode="subscription",
        user_id="test",
        preset_id="antigravity",
        state_dir=str(tmp_path),
    )


@pytest.mark.parametrize("isolated", [True, False])
async def test_antigravity_auth_and_sandbox(tmp_path, monkeypatch, agent, isolated):
    if not isolated:
        agent.state_dir = " "
    monkeypatch.setattr(acp, "resolve_cli_executable", lambda *a, **kw: SimpleNamespace(executable_path="agy"))
    inherited = {
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "0",
        "AGY_ACP_FORCE_FILE_STORAGE": "1",
        "GEMINI_HOME": "/other",
        "ANTIGRAVITY_APP_DATA_DIR": "/other",
        "ANTIGRAVITY_CSRF_TOKEN": "other",
        "PATH": "/bin",
    }
    monkeypatch.setattr(acp, "build_agent_cli_env", inherited.copy)
    monkeypatch.setattr(acp, "probe_cli_version", AsyncMock(return_value="1.6.7"))
    proc = Mock(stdin=Mock(drain=AsyncMock()), stdout=asyncio.StreamReader())
    proc.stdout.feed_data(b'{"id":1,"result":{}}\n{"id":2,"result":{"sessionId":"probe"}}\n')
    spawn = AsyncMock(return_value=proc)
    monkeypatch.setattr(acp, "spawn_cli", spawn)
    monkeypatch.setattr(acp, "terminate_subprocess", AsyncMock())
    probe = await acp.AcpEngineDriver().probe_auth(state_dir=agent.state_dir, fast_probe=False)
    assert probe.logged_in
    assert probe.supports_image_generation

    spec = EngineSessionSpec("image", "demo", tmp_path, tmp_path, "test", role="image_gen", connection=agent)
    handle = acp.AcpSessionHandle(spec=spec)
    attach = AsyncMock()
    rpc = AsyncMock(
        side_effect=[
            {"agentCapabilities": {"permissions": True}},
            {"sessionId": "image", "modes": {"availableModes": [{"id": "default"}, {"id": "bypass"}]}},
            {},
        ]
    )
    monkeypatch.setattr(handle, "_spawn_and_attach", attach)
    monkeypatch.setattr(handle, "_send_rpc", rpc)
    await handle.start()
    assert handle.spawned_argv[:5] == ("agy", "acp", "--stdio", "--process-per-session", "--sandbox")
    assert handle._host is None
    assert rpc.await_args_list[0].args[1]["clientCapabilities"] == {
        "fs": {"readTextFile": False, "writeTextFile": False},
        "terminal": False,
    }
    assert rpc.await_args_list[1].args[1]["mcpServers"] == []
    assert rpc.await_args.args == ("session/set_mode", {"sessionId": "image", "modeId": "default"})
    response = await handle._handle_permission_request(
        {"options": [{"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}]}
    )
    assert response["outcome"]["optionId"] == "no"
    for env in (spawn.await_args.kwargs["env"], attach.await_args.args[2]):
        if isolated:
            assert env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
        else:
            assert env.keys() & inherited.keys() == {"PATH"}
    await handle.close(interrupt_first=True)


@pytest.fixture
def brain(tmp_path):
    return tmp_path / "app-data" / "brain" / "session"


def fake_turn(
    *,
    write=None,
    prompt="",
    tool_text="",
    final="",
    kind="image-generator",
    failed=False,
    error=None,
    session_id="session",
):
    handle = Mock(spec=EngineSessionHandle, engine_thread_id=session_id)
    driver = Mock(open_session=AsyncMock(return_value=handle))

    async def send_message(*args, **kwargs):
        if write:
            await asyncio.to_thread(write)

    handle.send_message.side_effect = send_message

    async def events():
        spec = driver.open_session.await_args.args[0]
        if kind:
            block = {
                "type": "tool_use",
                "name": "invoke_subagent",
                "id": "sub",
                "input": {
                    "TypeName": kind,
                    "Prompt": await asyncio.to_thread(prompt, spec) if callable(prompt) else prompt,
                },
            }
            yield {"type": "stream_event", "event": {"type": "content_block_start", "content_block": block}}
            yield {
                "type": "user",
                "content": [{"type": "tool_result", "tool_use_id": "sub", "is_error": failed, "content": tool_text}],
            }
        if error:
            yield {"type": "result", "subtype": "error_during_execution", "result": error}
        else:
            yield {"type": "result", "subtype": "success", "result": final}

    handle.events = events
    return antigravity.AntigravityImageAdapter(lambda: driver), driver, handle


def save_jpeg(path, size=(16, 9)):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, "red").save(path, "JPEG")


@pytest.mark.parametrize("reported", ["final", "tool", "neither"])
async def test_jpeg_to_png_prefers_report_then_newest(tmp_path, agent, brain, reported):
    chosen = brain / "image 1.jpg"
    newer = brain / "new.jpg"

    def write_images():
        save_jpeg(chosen)
        os.utime(chosen, (1, 1))
        save_jpeg(newer, (9, 16))

    adapter, driver, handle = fake_turn(
        write=write_images,
        final=str(chosen) if reported == "final" else "",
        tool_text=f"Saved `{chosen}`" if reported == "tool" else "",
    )

    request = ImageGenerationRequest("夕阳", tmp_path / "out.png", aspect_ratio="16:9")
    result = await adapter.generate(agent, "nano-banana", request)
    assert result.provider == "agent-8"
    assert result.model == "nano-banana"
    assert result.usage == per_image_usage(output_images=1, input_images=0, dimensions={"aspect_ratio": "16:9"})
    with Image.open(result.image_path) as image:
        assert image.format == "PNG"
        assert image.size == ((9, 16) if reported == "neither" else (16, 9))
        image.verify()
    spec = driver.open_session.await_args.args[0]
    assert spec.role == "image_gen"
    assert "16:9" in spec.append_system_prompt
    assert "Do not use reference images" in spec.append_system_prompt
    assert handle.send_message.await_args.args[0] == request.prompt
    handle.close.assert_awaited_once_with(interrupt_first=True)
    assert not brain.exists()
    assert not spec.project_cwd.exists()


@pytest.mark.parametrize("drop_second", [False, True])
async def test_image_generator_must_receive_both_references(tmp_path, monkeypatch, agent, drop_second):
    agent.state_dir = None
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    source = tmp_path / ".gemini" / "antigravity-cli" / "brain" / "session" / "edited.jpg"
    refs = []
    for i in (1, 2):
        original = tmp_path / f"input{i}.jpg"
        save_jpeg(original, (i, 9))
        refs.append(ReferenceImage(str(original)))

    def prompt(spec):
        paths = [spec.project_cwd / f"ref_{i:02d}.jpg" for i in (1, 2)]
        for i, path in enumerate(paths, 1):
            assert path.is_absolute()
            assert path.read_bytes() == Path(refs[i - 1].path).read_bytes()
            assert f"ref_{i:02d} = 图{i}: {path}" in spec.append_system_prompt
        return " ".join(map(str, paths[:1] if drop_second else paths))

    adapter, _, _ = fake_turn(prompt=prompt, write=lambda: save_jpeg(source))
    req = ImageGenerationRequest("图1与图2", tmp_path / "out.webp", refs)
    if drop_second:
        with pytest.raises(AgentImageInputFidelityError):
            await adapter.generate(agent, "nano-banana", req)
        assert not req.output_path.exists()
    else:
        result = await adapter.generate(agent, "nano-banana", req)
        assert result.usage == per_image_usage(output_images=1, input_images=2, dimensions={"aspect_ratio": "9:16"})
        with Image.open(result.image_path) as image:
            assert image.format == "WEBP"
    assert not source.parent.exists()


@pytest.mark.parametrize("mode", ["outside", "traversal", "symlink", "directory_link", "existing", "nested"])
async def test_never_consumes_or_deletes_untrusted_or_existing_images(tmp_path, agent, brain, mode):
    private = tmp_path / "private" / "secret.jpg"
    save_jpeg(private)
    original = private.read_bytes()
    candidate = private
    if mode == "directory_link":
        brain.parent.mkdir(parents=True)
        brain.symlink_to(private.parent, target_is_directory=True)
        candidate = brain / private.name
    elif mode == "symlink":
        brain.mkdir(parents=True)
        candidate = brain / private.name
    elif mode == "existing":
        candidate = brain / "old.jpg"
        save_jpeg(candidate)
    elif mode == "nested":
        candidate = brain / "nested" / private.name

    def write():
        if mode == "symlink":
            candidate.symlink_to(private)
        elif mode == "nested":
            save_jpeg(candidate)

    adapter, _, handle = fake_turn(
        write=write, final=str(candidate), session_id="../../../private" if mode == "traversal" else "session"
    )
    request = ImageGenerationRequest("x", tmp_path / "out.png")
    with pytest.raises(ImageOutputMissingError):
        await adapter.generate(agent, "nano-banana", request)
    assert private.read_bytes() == original
    assert candidate.read_bytes() == original
    assert not request.output_path.exists()
    if mode in {"directory_link", "traversal"}:
        handle.send_message.assert_not_awaited()


@pytest.mark.parametrize(("kind", "failed"), [(None, False), ("research", False), ("image-generator", True)])
async def test_requires_completed_image_generator(tmp_path, brain, agent, kind, failed):
    path = brain / "unrelated.jpg"
    adapter, _, _ = fake_turn(kind=kind, failed=failed, final=str(path), write=lambda: save_jpeg(path))
    with pytest.raises(ImageOutputMissingError):
        await adapter.generate(agent, "nano-banana", ImageGenerationRequest("x", tmp_path / "out.png"))
    assert not brain.exists()


async def test_invalid_bitmap_removed(tmp_path, brain, agent):
    brain.mkdir(parents=True)
    adapter, _, _ = fake_turn(write=lambda: (brain / "bad.png").write_bytes(b"<svg/>"))
    with pytest.raises(ImageOutputFormatError):
        await adapter.generate(agent, "nano-banana", ImageGenerationRequest("x", tmp_path / "out.png"))
    assert not brain.exists()


async def test_cleans_up_turn_tempmedia_storage_without_touching_preexisting(tmp_path, brain, agent):
    out_jpg = brain / "generated.jpg"
    temp_jpg = brain / ".tempmediaStorage" / "media_abc.jpg"

    def write():
        save_jpeg(out_jpg)
        save_jpeg(temp_jpg)

    adapter, _, _ = fake_turn(write=write, final=str(out_jpg))
    result = await adapter.generate(agent, "nano-banana", ImageGenerationRequest("x", tmp_path / "out.png"))
    assert result.image_path.is_file()
    assert not temp_jpg.exists()
    assert not (brain / ".tempmediaStorage").exists()
    assert not brain.exists()


async def test_limit_before_session(tmp_path, agent):
    adapter, driver, _ = fake_turn()
    request = ImageGenerationRequest("x", tmp_path / "out.png", [ReferenceImage("x")] * 6)
    with pytest.raises(ImageCapabilityError) as exc:
        await adapter.generate(agent, "nano-banana", request)
    assert exc.value.code == "image_reference_images_exceeded"
    driver.open_session.assert_not_awaited()


@pytest.mark.parametrize("error", ["RESOURCE_EXHAUSTED", "quota", "Rate limit", "429", "Too many requests"])
async def test_quota_classification(tmp_path, agent, error):
    adapter, _, _ = fake_turn(error=error)
    with pytest.raises(AgentImageQuotaExceededError) as exc:
        await adapter.generate(agent, "nano-banana", ImageGenerationRequest("x", tmp_path / "out.png"))
    assert classify_call_failure(exc.value).error_code == CallErrorCode.RATE_LIMITED


@pytest.mark.parametrize("cancel", [True, False])
async def test_interrupt_cleans_up_partial_images(tmp_path, agent, brain, monkeypatch, cancel):
    adapter, driver, handle = fake_turn()
    started = asyncio.Event()

    async def wait(*a, **kw):
        await asyncio.to_thread(save_jpeg, brain / "partial.jpg")
        started.set()
        await asyncio.Event().wait()

    handle.send_message.side_effect = wait
    if not cancel:
        monkeypatch.setattr(antigravity, "_TURN_TIMEOUT", 0.2)
    task = asyncio.create_task(
        adapter.generate(agent, "nano-banana", ImageGenerationRequest("x", tmp_path / "out.png"))
    )
    await asyncio.wait_for(started.wait(), timeout=3)
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
        await task
    handle.close.assert_awaited_once_with(interrupt_first=True)
    assert not driver.open_session.await_args.args[0].project_cwd.exists()
    assert not brain.exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("source_kind", "local_acp"),
        ("source_kind", "provider"),
        ("billing_mode", "metered"),
        ("preset_id", "custom"),
        ("preset_id", None),
        ("engine_kind", "claude_code"),
    ],
)
async def test_only_subscription_antigravity_agents_are_eligible(agent, field, value):
    setattr(agent, field, value)
    assert get_adapter_for_agent(agent) is None
    assert not supports_agent_images(agent)


async def test_availability_probe_and_invalidation(agent, monkeypatch):
    driver = acp.AcpEngineDriver()
    probe = AsyncMock(return_value=EngineAuthProbe(engine_kind="acp", cli_installed=True, logged_in=True))
    monkeypatch.setattr(driver, "probe_auth", probe)
    adapter = antigravity.AntigravityImageAdapter(lambda: driver)
    monkeypatch.setattr(image_adapters, "AGENT_IMAGE_ADAPTERS", (adapter,))
    assert await asyncio.gather(adapter.check_available(agent), adapter.check_available(agent)) == [True, True]
    probe.assert_awaited_once_with(cli_path=None, state_dir=agent.state_dir, fast_probe=False)
    image_adapters.invalidate_agent_image_adapters()
    probe.return_value.supports_image_generation = False
    assert not await adapter.check_available(agent)
