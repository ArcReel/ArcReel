from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from itertools import batched

from arcreel_catalog_core import DecisionFacts

from .base import (
    Answer,
    BinaryAnswer,
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionRequest,
    DecisionResponse,
    DecisionUsage,
    Question,
    ScoreAnswer,
)


def split_request(request: DecisionRequest, facts: DecisionFacts) -> list[DecisionRequest]:
    slots = {s.slot_id: s for s in request.media_slots}
    if len(slots) != len(request.media_slots) or "" in slots or not request.questions:
        raise ValueError("Expected unique media IDs and at least one question")
    if request.resolution and facts.resolutions and request.resolution not in facts.resolutions:
        raise ValueError("Unsupported decision resolution")
    batches: list[DecisionRequest] = []
    questions: dict[str, Question] = {}
    used: set[str] = set()
    images: set[str] = set()
    image_limit = facts.max_images_per_request or len(slots) or 1
    per_question = min(image_limit, facts.max_images_per_question or image_limit)

    def flush() -> None:
        media = tuple(slot for key, slot in slots.items() if key in used)
        batches.append(replace(request, questions=questions.copy(), media_slots=media))
        questions.clear()
        used.clear()
        images.clear()

    for key, question in request.questions.items():
        if not key or question.kind not in facts.question_kinds:
            raise ValueError("Invalid decision question")
        ids = tuple(slots) if question.media_ids is None else tuple(dict.fromkeys(question.media_ids))
        for ref in ids:
            if ref not in slots or not getattr(facts, f"{slots[ref].kind}_input"):
                raise ValueError(f"Unknown or unsupported media slot: {ref}")
        refs = [ref for ref in ids if slots[ref].kind == "image"]
        for part in batched(refs, per_question, strict=False) if refs else [()]:
            if (
                key in questions
                or len(questions) == facts.max_questions_per_request
                or len(images.union(part)) > image_limit
            ):
                flush()
            selected = tuple(ref for ref in ids if slots[ref].kind != "image" or ref in part)
            questions[key] = replace(question, media_ids=selected)
            used.update(selected)
            images.update(part)
    flush()
    return batches


def _combine(question: Question, parts: list[tuple[Answer, int]]) -> Answer:
    """同一题分图请求时按图片数加权。分批评分没有联合置信度。"""
    first = parts[0][0]
    if len(parts) == 1:
        return first
    total = sum(weight for _, weight in parts)
    if isinstance(first, BinaryAnswer):
        return BinaryAnswer(sum(a.probability * w for a, w in parts if isinstance(a, BinaryAnswer)) / total)
    weights: dict[str, float] = defaultdict(float)
    if isinstance(question, ChoiceQuestion):
        choices = [(a, w) for a, w in parts if isinstance(a, ChoiceAnswer)]
        options = set(question.choices)
        if not all(
            set(a.probabilities) == options and abs(sum(a.probabilities.values()) - 1.0) <= 0.05 for a, _ in choices
        ):
            for answer, weight in choices:
                weights[answer.choice] += weight
            return ChoiceAnswer(max(weights, key=weights.__getitem__))
    for answer, weight in parts:
        if isinstance(answer, ChoiceAnswer | ScoreAnswer):
            for name, probability in answer.probabilities.items():
                weights[name] += probability * weight / total
    if isinstance(first, ChoiceAnswer):
        winner = max(weights, key=weights.__getitem__)
        return ChoiceAnswer(winner, weights[winner], dict(weights))
    return ScoreAnswer(
        sum(a.score * w for a, w in parts if isinstance(a, ScoreAnswer)) / total, probabilities=dict(weights)
    )


def merge_responses(batches: Sequence[DecisionRequest], responses: Sequence[DecisionResponse]) -> DecisionResponse:
    usage = DecisionUsage(
        sum(r.usage.input_tokens for r in responses),
        sum(r.usage.cache_read_tokens for r in responses),
        tuple(u for r in responses for u in r.usage.requests),
    )
    questions: dict[str, Question] = {}
    parts: dict[str, list[tuple[Answer, int]]] = defaultdict(list)
    for batch, response in zip(batches, responses, strict=True):
        if response.blocked_reason:
            return DecisionResponse({}, usage, response.blocked_reason)
        images = {slot.slot_id for slot in batch.media_slots if slot.kind == "image"}
        for key, answer in response.answers.items():
            questions[key] = batch.questions[key]
            weight = len(images.intersection(questions[key].media_ids or ()))
            parts[key].append((answer, weight))
    return DecisionResponse({key: _combine(questions[key], group) for key, group in parts.items()}, usage)
