"""文本生成服务层公共 API。"""

from lib.backends.text_backends.base import (
    TEXT_TASK_TIERS,
    VISION_REQUIRED_TASKS,
    ImageInput,
    TextBackend,
    TextCapability,
    TextGenerationRequest,
    TextGenerationResult,
    TextTaskTier,
    TextTaskType,
)
from lib.backends.text_backends.reasoning import UnsupportedReasoningEffortError
from lib.backends.text_backends.registry import create_backend, get_registered_backends, register_backend

__all__ = [
    "TEXT_TASK_TIERS",
    "VISION_REQUIRED_TASKS",
    "ImageInput",
    "TextBackend",
    "TextCapability",
    "TextGenerationRequest",
    "TextGenerationResult",
    "TextTaskTier",
    "TextTaskType",
    "UnsupportedReasoningEffortError",
    "create_backend",
    "get_registered_backends",
    "register_backend",
]

from lib.backends.providers import PROVIDER_GEMINI
from lib.backends.text_backends.gemini import GeminiTextBackend

register_backend(PROVIDER_GEMINI, GeminiTextBackend)

from lib.backends.providers import PROVIDER_GROK
from lib.backends.text_backends.grok import GrokTextBackend

register_backend(PROVIDER_GROK, GrokTextBackend)

from lib.backends.providers import PROVIDER_OPENAI
from lib.backends.text_backends.openai import OpenAITextBackend

register_backend(PROVIDER_OPENAI, OpenAITextBackend)

from lib.backends.text_backends.openai_responses import OpenAIResponsesTextBackend

register_backend("openai-responses", OpenAIResponsesTextBackend)

from lib.backends.providers import PROVIDER_ANTHROPIC
from lib.backends.text_backends.anthropic import AnthropicTextBackend

register_backend(PROVIDER_ANTHROPIC, AnthropicTextBackend)
