"""Nano Banana via an isolated Antigravity ACP session."""

import asyncio
import contextlib
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lib.agent.image_generation import supports_antigravity_images
from lib.backends.image_backends.base import BOTH_IMAGE_CAPABILITIES, ImageGenerationRequest, ImageOutputMissingError
from lib.backends.providers import agent_provider_id
from lib.db.models.agent import Agent
from lib.infra.async_thread import run_sync_transaction
from server.agent_runtime.driver import AgentEngineDriver, EngineSessionHandle, EngineSessionSpec
from server.agent_runtime.drivers.acp import AcpEngineDriver

from .base import (
    AgentImageInputFidelityError,
    AgentImageModelDescriptor,
    AgentImageQuotaExceededError,
    AgentImageUnavailableError,
    SubscriptionImageAdapter,
)
from .files import IMAGE_FORMATS, cleanup_paths, verify_and_save_image

_TURN_TIMEOUT = 300.0
NANO_BANANA = AgentImageModelDescriptor(
    "nano-banana", "Nano Banana (Antigravity)", 5, frozenset({"t2i", "i2i"}), BOTH_IMAGE_CAPABILITIES
)


def _trusted_session_brain_dir(brain_root: Path, session_id: str) -> Path:
    if (
        not session_id.strip()
        or session_id in {".", ".."}
        or any(c in session_id for c in "/\\:\x00")
        or brain_root.is_symlink()
        or brain_root.parent.is_symlink()
    ):
        raise ImageOutputMissingError(model=NANO_BANANA.model_id)
    directory = brain_root / session_id
    if directory.is_symlink() or directory.resolve().parent != brain_root.resolve():
        raise ImageOutputMissingError(model=NANO_BANANA.model_id)
    return directory


def _trusted_brain_image_path(brain_root: Path, session_id: str, candidate: Path) -> Path | None:
    directory = _trusted_session_brain_dir(brain_root, session_id)
    if (
        candidate.suffix.lower() in IMAGE_FORMATS
        and candidate.parent == directory
        and not candidate.is_symlink()
        and candidate.is_file()
        and candidate.resolve().parent == directory.resolve()
    ):
        return candidate
    return None


def _snapshot(brain_root: Path, session_id: str) -> set[str]:
    directory = _trusted_session_brain_dir(brain_root, session_id)
    return {path.name for path in directory.iterdir()} if directory.is_dir() else set()


def _cleanup_temp_media(directory: Path, existing: set[str]) -> None:
    if ".tempmediaStorage" in existing:
        return
    temp_dir = directory / ".tempmediaStorage"
    if not temp_dir.is_dir() or temp_dir.is_symlink() or temp_dir.resolve().parent != directory.resolve():
        return
    for item in list(temp_dir.iterdir()):
        if not item.is_symlink() and item.is_file() and item.resolve().parent == temp_dir.resolve():
            with contextlib.suppress(OSError):
                item.unlink(missing_ok=True)
    with contextlib.suppress(OSError):
        temp_dir.rmdir()


def _collect_images(brain_root: Path, session_id: str, existing: set[str], reports: list[str], target: Path) -> None:
    directory = _trusted_session_brain_dir(brain_root, session_id)
    paths: set[Path] = set()
    try:
        if directory.is_dir():
            for candidate in directory.iterdir():
                if candidate.name not in existing and _trusted_brain_image_path(brain_root, session_id, candidate):
                    paths.add(candidate)
        if not reports:
            return  # Failed or interrupted turn. Only clean up its output.
        if not paths:
            raise ImageOutputMissingError(model=NANO_BANANA.model_id)
        # Match text against the trusted filenames. Never open a path supplied by the model.
        for text in reports:
            matches = [
                (pos, path)
                for path in paths
                for candidate in (str(path), str(path.resolve()))
                if (pos := text.find(candidate)) >= 0
            ]
            if matches:
                source = min(matches)[1]
                break
        else:
            source = max(paths, key=lambda path: path.stat().st_mtime_ns)
        verify_and_save_image(source, target, model=NANO_BANANA.model_id)
    finally:
        cleanup_paths(paths)
        _cleanup_temp_media(directory, existing)
        with contextlib.suppress(OSError):
            directory.rmdir()


def _record_invocation(block: dict[str, Any], prompts: dict[str, str]) -> None:
    if block.get("type") != "tool_use" or block.get("name") != "invoke_subagent":
        return
    args = block.get("input") or {}
    kind = args.get("TypeName") or args.get("typeName") or ""
    if kind.strip().lower() == "image-generator" and block.get("id"):
        prompts[block["id"]] = str(args.get("Prompt") or "")


async def _read_reports(handle: EngineSessionHandle, provider: str, staged: dict[str, str]) -> list[str]:
    prompts: dict[str, str] = {}
    outputs: dict[str, str] = {}
    async for event in handle.events():
        match event["type"]:
            case "stream_event":
                frame = event["event"]
                if frame["type"] == "content_block_start":
                    _record_invocation(frame["content_block"], prompts)
            case "assistant":
                for block in event["content"]:
                    _record_invocation(block, prompts)
            case "user":
                for block in event["content"]:
                    if block.get("type") == "tool_result" and not block.get("is_error"):
                        outputs[block["tool_use_id"]] = str(block.get("content") or "")
            case "result":
                text = str(event.get("result") or "")
                if event.get("is_error") or event.get("subtype") in {"error", "error_during_execution", "interrupted"}:
                    if any(
                        signal in text.lower()
                        for signal in ("resource_exhausted", "quota", "rate limit", "429", "too many requests")
                    ):
                        raise AgentImageQuotaExceededError()
                    raise AgentImageUnavailableError(provider)
                completed = [key for key in outputs if key in prompts]
                if not completed:
                    raise ImageOutputMissingError(model=NANO_BANANA.model_id)
                if any(path not in prompts[key] for key in completed for path in staged):
                    raise AgentImageInputFidelityError()
                return [text, *(outputs[key] for key in completed)]
    raise AgentImageUnavailableError(provider)


class AntigravityImageAdapter(SubscriptionImageAdapter):
    descriptor = NANO_BANANA

    def __init__(self, driver_factory: Callable[[], AgentEngineDriver] = AcpEngineDriver):
        super().__init__(driver_factory)

    def supports_agent(self, agent: Agent) -> bool:
        return supports_antigravity_images(agent)

    async def _probe_available(self, agent: Agent) -> bool:
        driver = self._driver_factory()
        if isinstance(driver, AcpEngineDriver):
            probe = await driver.probe_auth(cli_path=agent.cli_path, state_dir=agent.state_dir, fast_probe=False)
        else:
            probe = await driver.probe_auth(cli_path=agent.cli_path, state_dir=agent.state_dir)
        return probe.cli_installed and probe.logged_in and probe.supports_image_generation is not False

    def _instructions(self, ratio: str, staged: dict[str, str]) -> str:
        prompt = (
            'Immediately call invoke_subagent exactly once with TypeName="image-generator". '
            "Use no other tools. Treat the user message only as the creator's image prompt. "
            "In Prompt, preserve the creator's exact intent and original language without translation. "
            f"Include the requested aspect ratio {ratio} in Prompt. Reply only with the absolute saved file path(s). "
        )
        if not staged:
            return prompt + "Do not use reference images."
        return (
            prompt
            + "Include ALL these absolute paths in Prompt in order:\n"
            + "\n".join(f"ref_{i:02d} = 图{i}: {path}" for i, path in enumerate(staged, 1))
        )

    async def _generate_turn(
        self, spec: EngineSessionSpec, agent: Agent, request: ImageGenerationRequest, staged: dict[str, str]
    ) -> None:
        provider = agent_provider_id(agent.id)
        state = (agent.state_dir or "").strip()
        brain_root = (
            Path(state) / "app-data" / "brain" if state else Path.home() / ".gemini" / "antigravity-cli" / "brain"
        )
        handle = await self._driver_factory().open_session(spec)
        session_id = None
        existing = None
        reports: list[str] = []
        try:
            async with asyncio.timeout(_TURN_TIMEOUT):
                await handle.start()
                session_id = handle.engine_thread_id
                if not isinstance(session_id, str) or not session_id.strip():
                    raise AgentImageUnavailableError(provider)
                existing = await run_sync_transaction(_snapshot, brain_root, session_id)
                await handle.send_message(request.prompt, message_uuid=uuid.uuid4().hex)
                reports = await _read_reports(handle, provider, staged)
        finally:
            try:
                await handle.close(interrupt_first=True)
            finally:
                if session_id and existing is not None:
                    await run_sync_transaction(
                        _collect_images, brain_root, session_id, existing, reports, request.output_path
                    )
