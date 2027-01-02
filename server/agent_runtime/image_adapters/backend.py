import asyncio
from weakref import WeakValueDictionary

from lib.backends.image_backends.base import (
    BOTH_IMAGE_CAPABILITIES,
    ImageCapability,
    ImageGenerationRequest,
    ImageGenerationResult,
    StaticImageBackend,
)
from lib.backends.providers import agent_provider_id
from lib.db.models.agent import Agent

from .base import AgentImageAdapter, AgentImageModelDescriptor

# Backends can be rebuilt while an earlier call with the same account is running.
_account_slots: WeakValueDictionary[str, asyncio.Semaphore] = WeakValueDictionary()


class AgentImageBackend(StaticImageBackend):
    CHANNEL_CAPABILITIES = BOTH_IMAGE_CAPABILITIES
    CHANNEL_REFERENCE_LIMIT = 5
    CHANNEL_REFERENCE_LIMIT_HARD = True
    URL_IMAGE_SLOTS = frozenset()

    def __init__(self, agent: Agent, adapter: AgentImageAdapter, descriptor: AgentImageModelDescriptor):
        self.agent = agent
        self.adapter = adapter
        self.descriptor = descriptor
        self.name = agent_provider_id(agent.id)
        self.model = descriptor.model_id

    @property
    def capabilities(self) -> set[ImageCapability]:
        return set(self.descriptor.capabilities)

    async def reference_image_limit(self) -> int:
        return self.descriptor.max_reference_images

    async def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        key = self.agent.account_ref or self.name
        async with _account_slots.setdefault(key, asyncio.Semaphore(1)):
            return await self.adapter.generate(self.agent, self.model, request)
