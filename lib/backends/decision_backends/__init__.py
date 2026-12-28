from typing import Any

from .base import (
    BinaryAnswer,
    BinaryQuestion,
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionBackend,
    DecisionMediaSlot,
    DecisionRequest,
    DecisionResponse,
    DecisionUsage,
    ScoreAnswer,
    ScoreQuestion,
)
from .gemini_decisions import GeminiDecisionBackend, VertexDecisionBackend
from .openai_decisions import OpenAIDecisionBackend
from .systemone import SystemOneBackend

__all__ = [
    "BinaryAnswer",
    "BinaryQuestion",
    "ChoiceAnswer",
    "ChoiceQuestion",
    "DecisionBackend",
    "DecisionMediaSlot",
    "DecisionRequest",
    "DecisionResponse",
    "DecisionUsage",
    "GeminiDecisionBackend",
    "OpenAIDecisionBackend",
    "ScoreAnswer",
    "ScoreQuestion",
    "SystemOneBackend",
    "VertexDecisionBackend",
    "create_backend",
]

_BACKENDS: dict[str, type[DecisionBackend]] = {
    "gemini-decisions": GeminiDecisionBackend,
    "gemini-vertex-decisions": VertexDecisionBackend,
    "openai-decisions": OpenAIDecisionBackend,
    "systemone": SystemOneBackend,
}


def create_backend(name: str, **kwargs: Any) -> DecisionBackend:
    if name not in _BACKENDS:
        raise ValueError(f"Unknown decision backend: {name}")
    return _BACKENDS[name](**kwargs)
