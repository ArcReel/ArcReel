import asyncio
import base64
import json
import math
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal

import httpx2

from arcreel_catalog_core import DecisionFacts
from lib.backends.artifact_download_guard import artifact_http_client
from lib.backends.http_status_errors import InvalidProviderResponseError, raise_for_status_redacted
from lib.backends.providers import CallPurpose
from lib.backends.transport_layer import TransportLayer
from lib.billing.metering import Usage
from lib.db.base import DEFAULT_USER_ID

if TYPE_CHECKING:
    from lib.billing.ledger import Ledger


@dataclass(frozen=True)
class DecisionMediaSlot:
    slot_id: str
    kind: Literal["image", "video", "audio", "document"]
    data: bytes | Path
    mime_type: str

    def encoded(self) -> str:
        data = self.data.read_bytes() if isinstance(self.data, Path) else self.data
        return base64.b64encode(data).decode("ascii")


@dataclass(frozen=True)
class BinaryQuestion:
    instructions: str
    media_ids: tuple[str, ...] | None = None
    kind: ClassVar[str] = "binary"


@dataclass(frozen=True)
class ChoiceQuestion:
    instructions: str
    choices: Mapping[str, str]
    media_ids: tuple[str, ...] | None = None
    kind: ClassVar[str] = "choice"


@dataclass(frozen=True)
class ScoreQuestion:
    instructions: str
    levels: tuple[str, ...]
    media_ids: tuple[str, ...] | None = None
    kind: ClassVar[str] = "score"


Question = BinaryQuestion | ChoiceQuestion | ScoreQuestion


@dataclass(frozen=True)
class DecisionRequest:
    """media_ids 为 None 时引用全部槽位，空元组表示该题只用文本。"""

    media_slots: tuple[DecisionMediaSlot, ...]
    shared_text: str
    questions: Mapping[str, Question]
    resolution: str | None = None


@dataclass(frozen=True)
class BinaryAnswer:
    probability: float

    @property
    def confidence(self) -> float:
        return max(self.probability, 1 - self.probability)


@dataclass(frozen=True)
class ChoiceAnswer:
    choice: str
    confidence: float | None = None
    probabilities: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class ScoreAnswer:
    score: float
    confidence: float | None = None
    probabilities: Mapping[str, float] = field(default_factory=dict)


Answer = BinaryAnswer | ChoiceAnswer | ScoreAnswer


@dataclass(frozen=True)
class DecisionUsage:
    input_tokens: int = 0
    cache_read_tokens: int = 0
    requests: tuple[Usage, ...] = ()
    output_tokens: Literal[0] = field(default=0, init=False)


@dataclass(frozen=True)
class DecisionResponse:
    answers: Mapping[str, Answer]
    usage: DecisionUsage
    blocked_reason: str | None = None


def _is_probability(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def parse_answer(question: Question, raw: dict[str, Any]) -> Answer:
    if isinstance(question, BinaryQuestion):
        probability = raw["probability"] if "probability" in raw else raw["noul"]
        if not _is_probability(probability):
            raise ValueError("invalid probability")
        return BinaryAnswer(float(probability))
    probabilities = raw.get("probabilities", {})
    if isinstance(probabilities, list):
        probabilities = {str(p["value"]): p["probability"] for p in probabilities}
    confidence = raw.get("confidence")
    if not isinstance(probabilities, dict) or any(not _is_probability(p) for p in probabilities.values()):
        raise ValueError("invalid probabilities")
    if confidence is not None and not _is_probability(confidence):
        raise ValueError("invalid confidence")
    if isinstance(question, ChoiceQuestion):
        if raw["choice"] not in question.choices:
            raise ValueError("unknown choice")
        return ChoiceAnswer(raw["choice"], confidence, probabilities)
    if type(raw["score"]) not in (int, float) or not math.isfinite(raw["score"]):
        raise ValueError("invalid score")
    return ScoreAnswer(float(raw["score"]), confidence, probabilities)


def _optional_object(value: object) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def _token_count(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ValueError("invalid input tokens")
    return value


def _parse_usage(body: dict[str, Any], request: DecisionRequest, blocked: str | None) -> DecisionUsage:
    usage = _optional_object(body.get("usage"))
    tokens = _token_count(usage.get("total_input_tokens"))
    if tokens is None:
        tokens = _token_count(usage.get("input_tokens"))
    if tokens is None and not blocked:
        raise ValueError("missing input tokens")
    details = _optional_object(usage.get("input_tokens_details"))
    cached = _token_count(details.get("cached_tokens")) or 0
    if cached > (tokens or 0):
        raise ValueError("invalid input tokens")
    quantities: dict[str, float] = {
        "requests": 1,
        "input_images": sum(s.kind == "image" for s in request.media_slots),
    }
    if tokens is not None:
        quantities.update(uncached_input_tokens=tokens - cached, cache_read_tokens=cached)
    dimensions = {"resolution": request.resolution} if request.resolution else {}
    return DecisionUsage(tokens or 0, cached, (Usage(quantities, dimensions),))


def _parse_answers(body: dict[str, Any], request: DecisionRequest, metered: DecisionUsage) -> DecisionResponse:
    answers = body["answers"]
    if isinstance(answers, list):
        if any(item["type"] == "refusal" for item in answers):
            return DecisionResponse({}, metered, "refusal")
        answers = {item["name"]: item for item in answers}
    return DecisionResponse({key: parse_answer(q, answers[key]) for key, q in request.questions.items()}, metered)


def keyed_questions(request: DecisionRequest, *, assets: bool) -> dict[str, Any]:
    questions = {}
    for key, question in request.questions.items():
        instructions = question.instructions
        item: dict[str, Any] = {"type": "noul" if isinstance(question, BinaryQuestion) else question.kind}
        if question.media_ids:
            if assets:
                item["instructions"] = [instructions, *question.media_ids]
            else:
                item["instructions"] = f"Media: {', '.join(question.media_ids)}\n{instructions}"
        else:
            item["instructions"] = instructions
        if isinstance(question, ChoiceQuestion):
            item["criteria"] = dict(question.choices)
        elif isinstance(question, ScoreQuestion):
            item["criteria"] = question.levels
        questions[key] = item
    return questions


DECISION_INPUT_KEYS: Mapping[str, str] = {
    "image": "image_input",
    "video": "video_input",
    "audio": "audio_input",
    "document": "document_input",
}


class DecisionBackend(ABC):
    default_facts: ClassVar[DecisionFacts]
    default_provider: ClassVar[str]
    path: ClassVar[str]
    supported_inputs: ClassVar[frozenset[str]] = frozenset(DECISION_INPUT_KEYS)

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str | None = None,
        provider_id: str | None = None,
        facts: DecisionFacts | None = None,
        transport_layer: TransportLayer | None = None,
    ) -> None:
        self.model = model
        self.provider_id = provider_id or self.default_provider
        self.base_url = (base_url or "").rstrip("/")
        self._api_key = api_key
        self.facts = facts or self.default_facts
        self.transport_layer = transport_layer

    @abstractmethod
    async def destination(self) -> tuple[str, dict[str, str]]: ...

    @abstractmethod
    def payload(self, request: DecisionRequest) -> dict[str, Any]: ...

    def blocked_reason(self, response: httpx2.Response) -> str | None:
        return None

    async def decide(
        self,
        request: DecisionRequest,
        *,
        ledger: Ledger,
        project_name: str | None = None,
        user_id: str = DEFAULT_USER_ID,
        segment_id: str | None = None,
        evaluation_task_id: str | None = None,
        purpose: CallPurpose = CallPurpose.MEDIA_EVALUATION,
    ) -> DecisionResponse:
        from .chunking import merge_responses, split_request

        batches = split_request(request, self.facts)
        scope = "project" if project_name else "global"
        if purpose == CallPurpose.ENDPOINT_TRIAL:
            scope = "endpoint_trial"
        async with ledger.record(
            project_name=project_name,
            scope_kind=scope,
            user_id=user_id,
            segment_id=segment_id,
            call_type="decision",
            provider=self.provider_id,
            model=self.model,
            resolution=request.resolution,
            purpose=purpose,
            inputs={"evaluation_task_id": evaluation_task_id} if evaluation_task_id else None,
        ) as call:
            url, headers = await self.destination()
            async with artifact_http_client(transport_layer=self.transport_layer, timeout=60) as client:

                async def send(batch: DecisionRequest) -> DecisionResponse:
                    content = await asyncio.to_thread(lambda: json.dumps(self.payload(batch)).encode())
                    response = await client.post(
                        url, headers={**headers, "Content-Type": "application/json"}, content=content
                    )
                    try:
                        blocked = self.blocked_reason(response)
                        if not blocked:
                            raise_for_status_redacted(response)
                        body = response.json()
                        usage = _parse_usage(body, batch, blocked)
                        call.record_decision_request(usage)
                        if blocked:
                            return DecisionResponse({}, usage, blocked)
                        return _parse_answers(body, batch, usage)
                    except (KeyError, ValueError, TypeError, AttributeError) as exc:
                        raise InvalidProviderResponseError("Invalid decision response") from exc

                tasks = [asyncio.create_task(send(batch)) for batch in batches]
                try:
                    responses = await asyncio.gather(*tasks)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
            result = merge_responses(batches, responses)
            call.success(result)
            return result
