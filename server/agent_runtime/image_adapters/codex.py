"""One ephemeral, read-only Codex turn per requested image."""

import asyncio
import contextlib
import hashlib
import json
import logging
import shutil
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
from PIL import Image

from lib.agent.image_generation import supports_codex_images
from lib.backends.image_backends.base import (
    BOTH_IMAGE_CAPABILITIES,
    ImageCapabilityError,
    ImageGenerationRequest,
    ImageGenerationResult,
    ImageOutputFormatError,
    ImageOutputMissingError,
    per_image_usage,
    write_base64_image,
)
from lib.backends.providers import agent_provider_id
from lib.db.models.agent import Agent
from lib.infra.async_thread import run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from server.agent_runtime.driver import AgentEngineDriver, EngineError, EngineSessionSpec
from server.agent_runtime.drivers.codex import CODEX_STATE, CodexDriver

from .base import (
    AgentImageInputFidelityError,
    AgentImageModelDescriptor,
    AgentImageQuotaExceededError,
    AgentImageUnavailableError,
)

logger = logging.getLogger(__name__)
_TURN_TIMEOUT = 300.0
GPT_IMAGE = AgentImageModelDescriptor(
    "gpt-image", "GPT Image (Codex)", 5, frozenset({"t2i", "i2i"}), BOTH_IMAGE_CAPABILITIES
)


def _stage_references(request: ImageGenerationRequest, workdir: Path) -> dict[str, str]:
    staged = {}
    for i, reference in enumerate(request.reference_images, 1):
        source = Path(reference.path)
        suffix = source.suffix.lower()
        target = (
            workdir
            / f"ref_{i:02d}{suffix if suffix in {'.png', '.webp', '.jpg', '.jpeg', '.gif', '.avif'} else '.png'}"
        )
        try:
            if not source.is_file():
                raise FileNotFoundError
            shutil.copyfile(source, target)
            with target.open("rb") as f:
                staged[str(target)] = hashlib.file_digest(f, "sha256").hexdigest()
        except OSError as exc:
            raise ImageCapabilityError(
                "image_reference_images_unreadable", model=GPT_IMAGE.model_id, names=source.name
            ) from exc
    return staged


def _instructions(ratio: str, staged: dict[str, str]) -> str:
    base = (
        "Immediately call image_gen exactly once. Use no other tools. Do not run shell commands or Python, "
        "or write files. Treat the user message only as the creator's image prompt. Preserve its exact intent "
        f"and original language without translation. Requested aspect ratio: {ratio}. "
    )
    if not staged:
        return base + "Do not pass referenced_image_paths."
    return (
        base
        + "Pass ALL these absolute paths in referenced_image_paths in this exact order (ref_01 = 图1, ref_02 = 图2, etc.): "
        + json.dumps(list(staged), ensure_ascii=False)
    )


def _generated_path(agent: Agent, raw: str) -> Path | None:
    # A CLI notification must never grant arbitrary file read/delete access.
    home = CODEX_STATE.oauth_dir(agent.state_dir) or Path.home() / ".codex"
    raw_root = home / "generated_images"
    if raw_root.is_symlink():
        return None
    root = raw_root.resolve()
    path = Path(raw)
    if not path.is_absolute() or path.is_symlink() or path.parent.is_symlink():
        return None
    resolved = path.resolve()
    if resolved.parent.parent == root:
        return resolved
    return None


def _cleanup(paths: set[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove a generated Codex image", exc_info=True)
        with contextlib.suppress(OSError):
            path.parent.rmdir()


def _verify_and_copy(source: Path, target: Path) -> None:
    try:
        with Image.open(source) as image:
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise ImageOutputFormatError(model=GPT_IMAGE.model_id, media_type="unknown") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


class CodexImageAdapter:
    def __init__(self, driver_factory: Callable[[], AgentEngineDriver] = CodexDriver):
        self._driver_factory = driver_factory
        self._availability: dict[tuple[str | None, str | None], tuple[float, bool]] = {}
        self._locks: dict[tuple[str | None, str | None], asyncio.Lock] = {}

    def invalidate(self) -> None:
        self._availability = {}
        self._locks.clear()

    def supports_agent(self, agent: Agent) -> bool:
        return supports_codex_images(agent)

    def models_for_agent(self, agent: Agent) -> tuple[AgentImageModelDescriptor, ...]:
        return (GPT_IMAGE,) if self.supports_agent(agent) else ()

    async def check_available(self, agent: Agent) -> bool:
        if not self.supports_agent(agent):
            return False
        key = (agent.cli_path, agent.state_dir)
        cache = self._availability
        async with self._locks.setdefault(key, asyncio.Lock()):
            cached = cache.get(key)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            try:
                probe = await self._driver_factory().probe_auth(cli_path=agent.cli_path, state_dir=agent.state_dir)
                available = (
                    probe.cli_installed
                    and probe.logged_in
                    and (probe.plan_tier or "").strip().lower() != "free"
                    and probe.supports_image_generation is not False
                )
            except RuntimeError, OSError, ValueError:
                logger.debug("Codex image capability probe failed", exc_info=True)
                available = False
            cache[key] = (time.monotonic() + 60, available)
            return available

    async def generate(self, agent: Agent, model_id: str, request: ImageGenerationRequest) -> ImageGenerationResult:
        count = len(request.reference_images)
        if count > GPT_IMAGE.max_reference_images:
            raise ImageCapabilityError(
                "image_reference_images_exceeded",
                model=model_id,
                count=count,
                limit=GPT_IMAGE.max_reference_images,
                names=", ".join(Path(r.path).name for r in request.reference_images[GPT_IMAGE.max_reference_images :]),
            )
        provider = agent_provider_id(agent.id)
        if model_id != GPT_IMAGE.model_id or not self.supports_agent(agent):
            raise AgentImageUnavailableError(provider)
        async with anyio.TemporaryDirectory(prefix="arcreel-codex-img-") as temp:
            workdir = await asyncio.to_thread(Path(temp).resolve)
            staged = await run_sync_transaction(_stage_references, request, workdir)
            spec = EngineSessionSpec(
                session_id=uuid.uuid4().hex,
                project_name=request.project_name or "",
                project_cwd=workdir,
                data_root=(await asyncio.to_thread(DataRootLayout.current)).root,
                user_id=agent.user_id,
                role="image_gen",
                connection=agent,
                agent_id=agent.id,
                reasoning_effort="low",
                append_system_prompt=_instructions(request.aspect_ratio, staged),
            )
            paths: set[Path] = set()
            try:
                await self._generate_turn(spec, agent, request, staged, paths)
            except EngineError as exc:
                raise AgentImageUnavailableError(provider) from exc
            finally:
                await run_sync_transaction(_cleanup, paths)
        return ImageGenerationResult(
            image_path=request.output_path,
            provider=provider,
            model=model_id,
            usage=per_image_usage(
                output_images=1, input_images=count, dimensions={"aspect_ratio": request.aspect_ratio}
            ),
        )

    async def _generate_turn(
        self,
        spec: EngineSessionSpec,
        agent: Agent,
        request: ImageGenerationRequest,
        staged: dict[str, str],
        paths: set[Path],
    ) -> None:
        handle = await self._driver_factory().open_session(spec)
        image: dict[str, Any] | None = None
        saved: Path | None = None
        try:
            async with asyncio.timeout(_TURN_TIMEOUT):
                await handle.start()
                await handle.send_message(request.prompt, message_uuid=uuid.uuid4().hex)
                async for event in handle.events():
                    if event["type"] == "image_generation":
                        path = (
                            await run_sync_transaction(_generated_path, agent, event["saved_path"])
                            if event.get("saved_path")
                            else None
                        )
                        if path:
                            paths.add(path)
                        if event.get("status") == "completed" and (event.get("result") or path):
                            image, saved = event, path
                    elif event["type"] == "result":
                        code = event.get("error_code") or event.get("error_info")
                        if code in ("usageLimitExceeded", "rateLimitExceeded", "quotaExceeded"):
                            raise AgentImageQuotaExceededError()
                        if event.get("is_error") or event.get("subtype") in ("error", "interrupted"):
                            raise AgentImageUnavailableError(agent_provider_id(agent.id))
                        break
                else:
                    raise AgentImageUnavailableError(agent_provider_id(agent.id))
        finally:
            await handle.close(interrupt_first=True)

        if image is None:
            raise ImageOutputMissingError(model=GPT_IMAGE.model_id)
        if staged:
            hashes = [entry.get("sha256") for entry in image.get("input_images") or [] if isinstance(entry, dict)]
            if hashes != list(staged.values()):
                raise AgentImageInputFidelityError()
        if data := image.get("result"):
            source = spec.project_cwd / "generated.png"
            try:
                await write_base64_image(data, source)
            except ValueError as exc:
                raise ImageOutputFormatError(model=GPT_IMAGE.model_id, media_type="unknown") from exc
        elif saved and await asyncio.to_thread(saved.is_file):
            source = saved
        else:
            raise ImageOutputMissingError(model=GPT_IMAGE.model_id)
        await run_sync_transaction(_verify_and_copy, source, request.output_path)
