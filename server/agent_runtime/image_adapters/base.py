"""Subscription image models exposed by a local agent engine."""

import asyncio
import logging
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import anyio

from lib.backends.image_backends.base import (
    ImageCapability,
    ImageGenerationRequest,
    ImageGenerationResult,
    per_image_usage,
)
from lib.backends.image_capabilities import resolve_image_model
from lib.backends.image_errors import AgentImageUnavailableError as AgentImageUnavailableError
from lib.backends.image_errors import ImageCapabilityError
from lib.backends.providers import agent_provider_id
from lib.capabilities.kernel import CapabilitySnapshot, Endpoint
from lib.db.models.agent import Agent
from lib.infra.async_thread import run_sync_transaction
from lib.infra.data_root_layout import DataRootLayout
from lib.video_runtime.image_resolution import ImageGenerationType
from server.agent_runtime.driver import AgentEngineDriver, EngineError, EngineSessionSpec

from .files import stage_references

logger = logging.getLogger(__name__)


class AgentImageQuotaExceededError(ImageCapabilityError):
    status_code = 429

    def __init__(self):
        super().__init__("agent_image_quota_exceeded")


class AgentImageInputFidelityError(ImageCapabilityError):
    def __init__(self):
        super().__init__("agent_image_input_mismatch")


@dataclass(frozen=True)
class AgentImageModelDescriptor:
    model_id: str
    display_name: str
    max_reference_images: int
    supported_buckets: frozenset[ImageGenerationType]
    capabilities: frozenset[ImageCapability]

    def capability_snapshot(self, provider_id: str) -> CapabilitySnapshot:
        endpoint = Endpoint(
            "image",
            frozenset(c.value for c in self.capabilities),
            limits={"max_reference_images": self.max_reference_images},
        )
        return resolve_image_model(endpoint, None, provider_id=provider_id, model_id=self.model_id)


class AgentImageAdapter(Protocol):
    def invalidate(self) -> None: ...
    def supports_agent(self, agent: Agent) -> bool: ...
    def models_for_agent(self, agent: Agent) -> tuple[AgentImageModelDescriptor, ...]: ...
    async def check_available(self, agent: Agent) -> bool: ...
    async def generate(self, agent: Agent, model_id: str, request: ImageGenerationRequest) -> ImageGenerationResult: ...


class SubscriptionImageAdapter(ABC):
    """One model and one isolated CLI session per request."""

    descriptor: AgentImageModelDescriptor

    def __init__(self, driver_factory: Callable[[], AgentEngineDriver]):
        self._driver_factory = driver_factory
        self._availability: dict[tuple[str | None, str | None], tuple[float, bool]] = {}
        self._locks: dict[tuple[str | None, str | None], asyncio.Lock] = {}

    def invalidate(self) -> None:
        self._availability = {}
        self._locks.clear()

    @abstractmethod
    def supports_agent(self, agent: Agent) -> bool: ...

    @abstractmethod
    async def _probe_available(self, agent: Agent) -> bool: ...

    @abstractmethod
    def _instructions(self, ratio: str, staged: dict[str, str]) -> str: ...

    @abstractmethod
    async def _generate_turn(
        self, spec: EngineSessionSpec, agent: Agent, request: ImageGenerationRequest, staged: dict[str, str]
    ) -> None: ...

    def models_for_agent(self, agent: Agent) -> tuple[AgentImageModelDescriptor, ...]:
        return (self.descriptor,) if self.supports_agent(agent) else ()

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
                available = await self._probe_available(agent)
            except RuntimeError, OSError, ValueError:
                logger.debug("Image capability probe failed for %s", agent.engine_kind, exc_info=True)
                available = False
            cache[key] = (time.monotonic() + 60, available)
            return available

    async def generate(self, agent: Agent, model_id: str, request: ImageGenerationRequest) -> ImageGenerationResult:
        count = len(request.reference_images)
        if count > self.descriptor.max_reference_images:
            raise ImageCapabilityError(
                "image_reference_images_exceeded",
                model=model_id,
                count=count,
                limit=self.descriptor.max_reference_images,
                names=", ".join(
                    Path(r.path).name for r in request.reference_images[self.descriptor.max_reference_images :]
                ),
            )
        provider = agent_provider_id(agent.id)
        if model_id != self.descriptor.model_id or not self.supports_agent(agent):
            raise AgentImageUnavailableError(provider)
        async with anyio.TemporaryDirectory(prefix=f"arcreel-{agent.engine_kind}-img-") as temp:
            workdir = await asyncio.to_thread(Path(temp).resolve)
            staged = await run_sync_transaction(stage_references, request, workdir, model=model_id)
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
                append_system_prompt=self._instructions(request.aspect_ratio, staged),
            )
            try:
                await self._generate_turn(spec, agent, request, staged)
            except EngineError as exc:
                raise AgentImageUnavailableError(provider) from exc
        return ImageGenerationResult(
            image_path=request.output_path,
            provider=provider,
            model=model_id,
            usage=per_image_usage(
                output_images=1, input_images=count, dimensions={"aspect_ratio": request.aspect_ratio}
            ),
        )
