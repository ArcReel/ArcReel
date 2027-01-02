import asyncio
import base64
import hashlib
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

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
from lib.infra.api_errors import BadRequestError
from server.agent_runtime.driver import EngineAuthProbe, EngineSessionHandle
from server.agent_runtime.image_adapters import codex
from server.agent_runtime.image_adapters.backend import AgentImageBackend
from server.agent_runtime.image_adapters.base import (
    AgentImageInputFidelityError,
    AgentImageQuotaExceededError,
)
from server.services.project.backend_validation import validate_backend_value


@pytest.fixture
def agent(tmp_path):
    return Agent(
        id=7,
        engine_kind="codex",
        source_kind="oauth",
        billing_mode="subscription",
        user_id="test",
        account_ref="shared",
        state_dir=str(tmp_path),
    )


@pytest.fixture
def saved(tmp_path):
    path = tmp_path / "generated_images" / "thread" / "file.png"
    path.parent.mkdir(parents=True)
    Image.new("RGB", (8, 8), "red").save(path)
    return path


def fake_driver(*items, result=None):
    async def events():
        for item in items:
            yield {"type": "image_generation", "status": "completed", **item}
        yield {"type": "result", **(result or {})}

    handle = Mock(spec=EngineSessionHandle)
    handle.events = events
    driver = Mock(open_session=AsyncMock(return_value=handle))
    return codex.CodexImageAdapter(lambda: driver), driver, handle


@pytest.mark.parametrize("inline", [True, False])
async def test_bitmap_usage_and_cleanup(tmp_path, agent, saved, inline):
    bitmap = saved.read_bytes()
    adapter, driver, handle = fake_driver(
        {"result": base64.b64encode(bitmap).decode() if inline else None, "saved_path": str(saved)}
    )
    request = ImageGenerationRequest("夕阳下的海边", tmp_path / "out.png", aspect_ratio="4:3")
    result = await adapter.generate(agent, "gpt-image", request)
    assert result.image_path.read_bytes() == bitmap
    assert result.provider == "agent-7"
    assert result.usage == per_image_usage(output_images=1, input_images=0, dimensions={"aspect_ratio": "4:3"})
    spec = driver.open_session.await_args.args[0]
    assert "4:3" in spec.append_system_prompt
    assert "Do not pass referenced_image_paths." in spec.append_system_prompt
    assert spec.role == "image_gen"
    assert handle.send_message.await_args.args[0] == request.prompt
    handle.close.assert_awaited_once_with(interrupt_first=True)
    assert not saved.parent.exists()
    assert not spec.project_cwd.exists()


async def test_generated_path_accepts_resolved_symlinked_parent(tmp_path):
    real_home = tmp_path / "real_home"
    link_home = tmp_path / "link_home"
    real_home.mkdir()
    link_home.symlink_to(real_home)
    saved_file = real_home / "generated_images" / "thread1" / "img.png"
    saved_file.parent.mkdir(parents=True)
    Image.new("RGB", (8, 8), "green").save(saved_file)
    symlinked_agent = Agent(
        id=9,
        engine_kind="codex",
        source_kind="oauth",
        billing_mode="subscription",
        user_id="test",
        state_dir=str(link_home),
    )
    assert codex._generated_path(symlinked_agent, str(saved_file.resolve())) == saved_file.resolve()


@pytest.mark.parametrize("mode", ["ok", "missing", "mismatch", "reversed"])
async def test_reference_fidelity(tmp_path, agent, saved, mode):
    refs = []
    hashes = []
    for color in ["red", "blue"]:
        ref = tmp_path / f"{color}.png"
        Image.new("RGB", (8, 8), color).save(ref)
        refs.append(ReferenceImage(str(ref)))
        hashes.append({"sha256": hashlib.sha256(ref.read_bytes()).hexdigest()})
    if mode == "missing":
        hashes = []
    elif mode == "mismatch":
        hashes[1] = {"sha256": "bad"}
    elif mode == "reversed":
        hashes.reverse()
    adapter, driver, handle = fake_driver({"saved_path": str(saved), "input_images": hashes})
    req = ImageGenerationRequest("图1和图2", tmp_path / "out.png", refs)

    def check_staged():
        spec = driver.open_session.await_args.args[0]
        for i, reference in enumerate(refs, 1):
            path = spec.project_cwd / f"ref_{i:02d}.png"
            assert path.read_bytes() == Path(reference.path).read_bytes()
            assert str(path) in spec.append_system_prompt

    handle.start.side_effect = check_staged
    if mode == "ok":
        result = await adapter.generate(agent, "gpt-image", req)
        assert result.usage == per_image_usage(output_images=1, input_images=2, dimensions={"aspect_ratio": "9:16"})
    else:
        with pytest.raises(AgentImageInputFidelityError) as exc:
            await adapter.generate(agent, "gpt-image", req)
        assert classify_call_failure(exc.value).error_code == "agent_image_input_mismatch"
        assert not req.output_path.exists()
    assert not saved.exists()


async def test_too_many_images_before_open(tmp_path, agent):
    adapter, driver, _ = fake_driver()
    with pytest.raises(ImageCapabilityError) as exc:
        await adapter.generate(
            agent, "gpt-image", ImageGenerationRequest("edit", tmp_path / "out", [ReferenceImage("x")] * 6)
        )
    assert exc.value.code == "image_reference_images_exceeded"
    driver.open_session.assert_not_awaited()


async def test_quota_cleans_up_even_after_partial_output(tmp_path, agent, saved):
    adapter, _, _ = fake_driver(
        {"saved_path": str(saved)}, result={"is_error": True, "error_code": "usageLimitExceeded"}
    )
    with pytest.raises(AgentImageQuotaExceededError) as exc:
        await adapter.generate(agent, "gpt-image", ImageGenerationRequest("x", tmp_path / "out"))
    assert classify_call_failure(exc.value).error_code == CallErrorCode.RATE_LIMITED
    assert not saved.exists()


async def test_missing_invalid_or_untrusted_output(tmp_path, agent):
    req = ImageGenerationRequest("x", tmp_path / "out")
    other = tmp_path / "private"
    other.write_bytes(b"secret")
    for items in [[], [{"saved_path": str(other)}]]:
        adapter, _, _ = fake_driver(*items)
        with pytest.raises(ImageOutputMissingError):
            await adapter.generate(agent, "gpt-image", req)
    assert other.read_bytes() == b"secret"
    adapter, _, _ = fake_driver({"result": "YWJj"})
    with pytest.raises(ImageOutputFormatError):
        await adapter.generate(agent, "gpt-image", req)
    assert not req.output_path.exists()


@pytest.mark.parametrize("cancel", [True, False])
async def test_interruption_removes_workdir(tmp_path, agent, monkeypatch, cancel):
    adapter, driver, handle = fake_driver()
    started = asyncio.Event()

    async def wait():
        started.set()
        await asyncio.Event().wait()

    handle.start.side_effect = wait
    if not cancel:
        monkeypatch.setattr(codex, "_TURN_TIMEOUT", 0.01)
    task = asyncio.create_task(adapter.generate(agent, "gpt-image", ImageGenerationRequest("x", tmp_path / "out")))
    await started.wait()
    if cancel:
        task.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else TimeoutError):
        await task
    handle.close.assert_awaited_once_with(interrupt_first=True)
    assert not driver.open_session.await_args.args[0].project_cwd.exists()


async def test_shared_account_serialized_across_backends(agent, tmp_path):
    adapter = Mock()
    active = 0

    async def generate(*args):
        nonlocal active
        active += 1
        await asyncio.sleep(0)
        assert active == 1
        active -= 1

    adapter.generate = generate
    second = Agent(id=8, account_ref=agent.account_ref)
    await asyncio.gather(
        *(
            AgentImageBackend(a, adapter, codex.GPT_IMAGE).generate(ImageGenerationRequest("x", tmp_path / "out"))
            for a in (agent, second)
        )
    )


@pytest.mark.parametrize(
    ("tier", "support", "available"),
    [("plus", True, True), ("free", True, False), ("plus", False, False), ("plus", None, True)],
)
async def test_probe_cache(agent, tier, support, available):
    probe = AsyncMock(
        return_value=EngineAuthProbe(
            engine_kind="codex", cli_installed=True, logged_in=True, plan_tier=tier, supports_image_generation=support
        )
    )
    adapter = codex.CodexImageAdapter(lambda: Mock(probe_auth=probe))
    assert await adapter.check_available(agent) is available
    assert await adapter.check_available(agent) is available
    probe.assert_awaited_once()
    adapter.invalidate()
    probe.return_value.logged_in = False
    assert not await adapter.check_available(agent)


def test_image_only_backend_validation():
    for field in ["default_image_backend", "image_provider_i2i", "image_provider_t2i"]:
        validate_backend_value("agent-7/gpt-image", field)
    for field in ["video_backend", "audio_backend", "default_decision_backend", "text_model"]:
        with pytest.raises(BadRequestError):
            validate_backend_value("agent-7/gpt-image", field)


@pytest.mark.parametrize(("suffix", "fmt"), [(".jpg", "JPEG"), (".JPEG", "JPEG"), (".webp", "WEBP"), ("", "PNG")])
async def test_output_encoding_matches_destination(tmp_path, agent, saved, suffix, fmt):
    Image.new("RGBA", (8, 8), "red").save(saved)
    adapter, _, _ = fake_driver({"saved_path": str(saved)})
    result = await adapter.generate(agent, "gpt-image", ImageGenerationRequest("x", tmp_path / f"out{suffix}"))
    with Image.open(result.image_path) as image:
        assert image.format == fmt
        image.verify()
