"""Subscription image models exposed by a local agent engine."""

from dataclasses import dataclass
from typing import Protocol

from lib.backends.image_backends.base import ImageCapability, ImageGenerationRequest, ImageGenerationResult
from lib.backends.image_capabilities import resolve_image_model
from lib.backends.image_errors import AgentImageUnavailableError as AgentImageUnavailableError
from lib.backends.image_errors import ImageCapabilityError
from lib.capabilities.kernel import CapabilitySnapshot, Endpoint
from lib.db.models.agent import Agent
from lib.video_runtime.image_resolution import ImageGenerationType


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
    def supports_agent(self, agent: Agent) -> bool: ...
    def models_for_agent(self, agent: Agent) -> tuple[AgentImageModelDescriptor, ...]: ...
    async def check_available(self, agent: Agent) -> bool: ...
    async def generate(self, agent: Agent, model_id: str, request: ImageGenerationRequest) -> ImageGenerationResult: ...
