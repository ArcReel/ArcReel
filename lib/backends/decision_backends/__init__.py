from dataclasses import replace
from typing import Any

from arcreel_catalog_core import DecisionFacts

from .base import (
    DECISION_INPUT_KEYS,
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
    "DECISION_INPUT_KEYS",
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
    "clamp_decision_facts",
    "create_backend",
    "supported_decision_inputs",
    "unsupported_decision_input_keys",
]

_BACKENDS: dict[str, type[DecisionBackend]] = {
    "gemini-decisions": GeminiDecisionBackend,
    "gemini-vertex-decisions": VertexDecisionBackend,
    "openai-decisions": OpenAIDecisionBackend,
    "systemone": SystemOneBackend,
}


def supported_decision_inputs(endpoint: str) -> frozenset[str]:
    backend = _BACKENDS.get(endpoint)
    if backend is None:
        raise ValueError(f"Unknown decision backend: {endpoint}")
    return backend.supported_inputs


def unsupported_decision_input_keys(endpoint: str) -> frozenset[str]:
    supported = supported_decision_inputs(endpoint)
    return frozenset(key for kind, key in DECISION_INPUT_KEYS.items() if kind not in supported)


def clamp_decision_facts(facts: DecisionFacts, endpoint: str) -> DecisionFacts:
    unsupported = unsupported_decision_input_keys(endpoint)
    changes = {key: False for key in unsupported if getattr(facts, key)}
    return replace(facts, **changes) if changes else facts


def create_backend(name: str, **kwargs: Any) -> DecisionBackend:
    if name not in _BACKENDS:
        raise ValueError(f"Unknown decision backend: {name}")
    return _BACKENDS[name](**kwargs)
