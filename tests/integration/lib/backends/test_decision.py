import asyncio
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from arcreel_catalog_core import parse_entry
from lib.backends.decision_backends import (
    BinaryAnswer,
    BinaryQuestion,
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionMediaSlot,
    DecisionRequest,
    DecisionResponse,
    DecisionUsage,
    GeminiDecisionBackend,
    OpenAIDecisionBackend,
    ScoreAnswer,
    ScoreQuestion,
    SystemOneBackend,
    VertexDecisionBackend,
)
from lib.backends.decision_backends.chunking import merge_responses, split_request
from lib.backends.http_status_errors import InvalidProviderResponseError
from lib.billing.ledger import Ledger
from lib.db.models.api_call import ApiCall
from tests.catalog_support import catalog_of, install_catalog
from tests.http_capture import capture_http

BASE = "http://127.0.0.1"
SLOTS = tuple(DecisionMediaSlot(f"img_{i}", "image", bytes([i]), "image/png") for i in range(6))
REQUEST = DecisionRequest((), "Inspect", {"q": BinaryQuestion("Is it sharp?")})


async def _only_call(db_factory: async_sessionmaker) -> ApiCall:
    async with db_factory() as session:
        return (await session.scalars(select(ApiCall))).one()


@pytest.mark.parametrize("vertex", [True, False])
async def test_decision_safety(vertex: bool, db_factory: async_sessionmaker, monkeypatch: pytest.MonkeyPatch):
    if vertex:
        credentials = SimpleNamespace(token="token", refresh=lambda _: None)
        monkeypatch.setattr(
            "lib.backends.decision_backends.gemini_decisions.load_vertex_credentials", lambda _: ("demo", credentials)
        )
        backend = VertexDecisionBackend(model="judge", base_url=BASE)
        path = "/v1beta1/projects/demo/locations/global/decisions"
        reply = httpx2.Response(200, json={"answers": {}, "usage": None, "prompt_feedback": {"block_reason": "SAFETY"}})
    else:
        backend = GeminiDecisionBackend(model="judge", api_key="key", base_url=BASE)
        path = "/v1beta/decisions"
        reply = httpx2.Response(400, json={"error": {"code": "safety"}})
    with capture_http() as router:
        router.post(BASE + path).mock(return_value=reply)
        result = await backend.decide(REQUEST, ledger=Ledger(session_factory=db_factory))
    assert result.blocked_reason == "safety"
    assert not result.answers


async def test_gemini_multimodal_decision(db_factory: async_sessionmaker, tmp_path: Path):
    path = tmp_path / "clip.mp4"
    await asyncio.to_thread(path.write_bytes, b"clip")
    slots = (
        DecisionMediaSlot("v", "video", path, "video/mp4"),
        DecisionMediaSlot("a", "audio", b"a", "audio/wav"),
        DecisionMediaSlot("d", "document", b"d", "application/pdf"),
    )
    with capture_http() as router:
        route = router.post(BASE + "/v1beta/decisions").respond(
            json={"answers": {"q": {"noul": 0.1}}, "usage": {"total_input_tokens": 7}}
        )
        backend = GeminiDecisionBackend(model="judge", api_key="key", base_url=BASE)
        result = await backend.decide(
            replace(REQUEST, media_slots=slots, resolution="low"), ledger=Ledger(session_factory=db_factory)
        )
    assert result.answers == {"q": BinaryAnswer(0.1)}
    assert result.usage.input_tokens == 7
    assert route.calls.last.request.headers["x-goog-api-key"] == "key"
    media = [s for s in json.loads(route.calls.last.request.content)["input"] if s["type"] != "text"]
    assert media == [
        {"type": "video", "data": "Y2xpcA==", "mime_type": "video/mp4", "resolution": "low"},
        {"type": "audio", "data": "YQ==", "mime_type": "audio/wav"},
        {"type": "document", "data": "ZA==", "mime_type": "application/pdf", "resolution": "low"},
    ]


async def test_openai_decision_cache_and_ledger(db_factory: async_sessionmaker):
    req = DecisionRequest(
        SLOTS,
        "clip",
        {
            "a": BinaryQuestion("Sharp?", ("img_0",)),
            "b": ChoiceQuestion("Color?", {"red": "Red", "blue": "Blue"}, ()),
            "c": ScoreQuestion("Quality?", ("bad", "good"), ("img_1",)),
        },
    )
    with capture_http() as router:
        route = router.post(BASE + "/v1/decisions").respond(
            json={
                "answers": [
                    {
                        "name": "b",
                        "type": "choice",
                        "choice": "red",
                        "confidence": 0.8,
                        "probabilities": [{"value": "red", "probability": 0.8}, {"value": "blue", "probability": 0.2}],
                    },
                    {"name": "a", "type": "predicate", "probability": 0.9},
                    {"name": "c", "type": "score", "score": 0.6},
                ],
                "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 40}},
            }
        )
        result = await OpenAIDecisionBackend(model="judge", api_key="key", base_url=BASE + "/v1").decide(
            req, ledger=Ledger(session_factory=db_factory), project_name="demo"
        )
    assert result.answers == {
        "a": BinaryAnswer(0.9),
        "b": ChoiceAnswer("red", 0.8, {"red": 0.8, "blue": 0.2}),
        "c": ScoreAnswer(0.6),
    }
    assert result.usage.requests[0].quantities == {
        "uncached_input_tokens": 60,
        "cache_read_tokens": 40,
        "input_images": 2,
        "requests": 1,
    }
    questions = json.loads(route.calls.last.request.content)["questions"]
    assert questions[0]["instructions"][1]["image_url"] == "data:image/png;base64,AA=="
    assert questions[1]["instructions"] == "Color?"
    row = await _only_call(db_factory)
    assert (row.call_type, row.purpose, row.status) == ("decision", "media_evaluation", "success")
    assert (row.input_tokens, row.cache_read_tokens, row.output_tokens) == (100, 40, 0)


@pytest.mark.parametrize("limit", ["questions", "images", "per_question"])
async def test_systemone_decision_chunks(limit: str, db_factory: async_sessionmaker):
    facts = SystemOneBackend.default_facts
    if limit == "questions":
        questions = {f"q{i}": BinaryQuestion("Sharp?", (f"img_{i % 6}",)) for i in range(20)}
        sizes = [4, 16]
    elif limit == "images":
        facts = replace(facts, max_images_per_request=3)
        questions = {
            "a": BinaryQuestion("A", ("img_0", "img_1", "img_1")),
            "b": BinaryQuestion("B", ("img_1", "img_2", "img_3")),
        }
        sizes = [1, 1]
    else:
        questions = {"q": BinaryQuestion("All")}
        sizes = [1, 1]
    calls = []
    ready = asyncio.Event()

    async def handle(request: httpx2.Request):
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), timeout=3)
        value = 0.75 if "img_0" in body["assets"] else 0.0
        return httpx2.Response(
            200, json={"answers": {key: {"noul": value} for key in body["questions"]}, "usage": {"input_tokens": 11}}
        )

    with capture_http() as router:
        router.post(BASE + "/compatible-mode/v1/systemone").mock(side_effect=handle)
        result = await SystemOneBackend(model="judge", api_key="key", base_url=BASE, facts=facts).decide(
            DecisionRequest(SLOTS, "state", questions), ledger=Ledger(session_factory=db_factory)
        )
    assert sorted(len(c["questions"]) for c in calls) == sizes
    for body in calls:
        refs = [q["instructions"][1:] for q in body["questions"].values()]
        assert all(len(ids) == len(set(ids)) <= 4 for ids in refs)
        assert set(body["assets"]) == set().union(*refs)
        assert len(body["assets"]) <= (facts.max_images_per_request or 16)
    assert set(result.answers) == set(questions)
    if limit == "per_question":
        assert result.answers == {"q": BinaryAnswer(0.5)}
        assert set().union(*(c["assets"] for c in calls)) == {s.slot_id for s in SLOTS}
    assert result.usage.input_tokens == 22
    row = await _only_call(db_factory)
    assert (row.input_tokens, row.output_tokens) == (22, 0)


@pytest.mark.parametrize("status", [400, 200])
async def test_decision_malformed_is_not_a_safety_block(status: int, db_factory: async_sessionmaker):
    with capture_http() as router:
        router.route().respond(status, json={"error": {"code": "invalid_argument"}})
        backend = GeminiDecisionBackend(model="judge", api_key="key", base_url=BASE)
        with pytest.raises(httpx2.HTTPStatusError if status == 400 else InvalidProviderResponseError):
            await backend.decide(REQUEST, ledger=Ledger(session_factory=db_factory))
    row = await _only_call(db_factory)
    assert row.status == "failed"


@pytest.fixture
def priced_systemone(monkeypatch: pytest.MonkeyPatch) -> SystemOneBackend:
    entry = parse_entry(
        {
            "maker": "alibaba",
            "name": "judge",
            "display_name": "Judge",
            "media_type": "decision",
            "facts": {},
            "price": {
                "currency": "USD",
                "meters": [
                    {"meter": "uncached_input_tokens", "rows": [{"price": 1.0}]},
                    {"meter": "requests", "rows": [{"price": 0.01}]},
                ],
            },
        }
    )
    install_catalog(monkeypatch, catalog_of((entry,), {"dashscope": (entry.key.ref,)}))
    return SystemOneBackend(model="judge", api_key="key", base_url=BASE)


async def test_decision_bills_invalid_answer(db_factory: async_sessionmaker, priced_systemone: SystemOneBackend):
    with capture_http() as router:
        router.route().respond(200, json={"usage": {"input_tokens": 120}, "answers": {}})
        with pytest.raises(InvalidProviderResponseError):
            await priced_systemone.decide(REQUEST, ledger=Ledger(session_factory=db_factory))
    row = await _only_call(db_factory)
    assert row.status == "failed"
    assert row.input_tokens == 120
    assert row.cost_amount == pytest.approx(0.010120)


@pytest.mark.parametrize("failure", ["failed", "cancelled", None])
async def test_systemone_decision_bills_completed_batches(
    failure: str | None, db_factory: async_sessionmaker, priced_systemone: SystemOneBackend
):
    first = asyncio.Event()

    async def handle(request: httpx2.Request):
        if "img_0" in json.loads(request.content)["assets"]:
            first.set()
            tokens = 11
        else:
            await asyncio.wait_for(first.wait(), timeout=3)
            if failure == "cancelled":
                raise asyncio.CancelledError
            if failure:
                return httpx2.Response(500)
            tokens = 17
        return httpx2.Response(200, json={"answers": {"q": {"noul": 0.5}}, "usage": {"input_tokens": tokens}})

    with capture_http() as router:
        router.post(BASE + "/compatible-mode/v1/systemone").mock(side_effect=handle)
        decision = priced_systemone.decide(
            replace(REQUEST, media_slots=SLOTS),
            ledger=Ledger(session_factory=db_factory),
            evaluation_task_id="saved-id",
        )
        if failure:
            with pytest.raises(asyncio.CancelledError if failure == "cancelled" else httpx2.HTTPStatusError):
                await decision
        else:
            await decision
    row = await _only_call(db_factory)
    assert row.status == (failure or "success")
    assert row.task_id is None
    assert row.inputs == {"evaluation_task_id": "saved-id"}
    assert row.input_tokens == (11 if failure else 28)
    assert row.cost_amount == pytest.approx(0.010011 if failure else 0.020028)


@pytest.mark.parametrize("complete", [True, False])
def test_decision_choice_confidence_requires_all_distributions(complete: bool):
    request = DecisionRequest(SLOTS, "state", {"q": ChoiceQuestion("Color?", {"red": "Red", "blue": "Blue"})})
    batches = split_request(request, SystemOneBackend.default_facts)
    red = ChoiceAnswer("red", 0.9, {"red": 0.9, "blue": 0.1} if complete else {})
    blue = ChoiceAnswer("blue", 0.8, {"red": 0.2, "blue": 0.8})
    result = merge_responses(batches, [DecisionResponse({"q": a}, DecisionUsage()) for a in (red, blue)])
    answer = result.answers["q"]
    assert isinstance(answer, ChoiceAnswer)
    assert answer.choice == "red"
    if complete:
        assert answer.probabilities == pytest.approx({"red": 2 / 3, "blue": 1 / 3})
        assert answer.confidence == pytest.approx(2 / 3)
    else:
        assert answer.probabilities == {}
        assert answer.confidence is None


@pytest.mark.parametrize("probabilities", [{"blue": 0.7}, {"blue": 1.0}, {"red": 0.1, "blue": 0.7}])
def test_decision_choice_incomplete_distribution(probabilities: dict[str, float]):
    request = DecisionRequest(SLOTS, "state", {"q": ChoiceQuestion("Color?", {"red": "Red", "blue": "Blue"})})
    batches = split_request(request, SystemOneBackend.default_facts)
    red = ChoiceAnswer("red", 0.6, {"red": 0.6, "blue": 0.4})
    blue = ChoiceAnswer("blue", 0.7, probabilities)
    result = merge_responses(batches, [DecisionResponse({"q": a}, DecisionUsage()) for a in (red, blue)])
    answer = result.answers["q"]
    assert isinstance(answer, ChoiceAnswer)
    assert answer.choice == "red"
    assert answer.probabilities == {}
    assert answer.confidence is None


@pytest.mark.parametrize(
    "usage",
    [
        {"total_input_tokens": None, "input_tokens": 7},
        {"input_tokens": 7, "input_tokens_details": None},
        {"input_tokens": 7, "input_tokens_details": {"cached_tokens": None}},
    ],
)
async def test_nullable_decision_usage_preserves_metering(db_factory, priced_systemone, usage):
    with capture_http() as router:
        router.route().respond(200, json={"usage": usage, "answers": {"q": {"noul": 0.5}}})
        result = await priced_systemone.decide(REQUEST, ledger=Ledger(session_factory=db_factory))
    assert (result.usage.input_tokens, result.usage.cache_read_tokens) == (7, 0)
    assert (await _only_call(db_factory)).input_tokens == 7


@pytest.mark.parametrize(
    "usage",
    [
        None,
        [],
        False,
        {"input_tokens": True},
        {"input_tokens": "7"},
        {"input_tokens": 7, "input_tokens_details": []},
        {"input_tokens": 7, "input_tokens_details": {"cached_tokens": False}},
        {"input_tokens": 7, "input_tokens_details": {"cached_tokens": 8}},
    ],
)
async def test_invalid_decision_usage_is_rejected(db_factory, priced_systemone, usage):
    with capture_http() as router:
        router.route().respond(200, json={"usage": usage, "answers": {"q": {"noul": 0.5}}})
        with pytest.raises(InvalidProviderResponseError):
            await priced_systemone.decide(REQUEST, ledger=Ledger(session_factory=db_factory))
