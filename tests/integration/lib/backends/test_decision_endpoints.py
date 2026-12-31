import json

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from arcreel_catalog_core import DecisionFacts
from lib.backends.backend_assembly.specs import get_provider_spec
from lib.backends.decision_backends import BinaryQuestion, DecisionBackend, DecisionRequest, create_backend
from lib.backends.endpoint_prefill import infer_builtin_endpoint
from lib.billing.ledger import Ledger
from lib.catalog import query
from lib.catalog.user_entries import edited_entry, new_entry
from lib.custom_provider.capability_view import OverrideRejected, check_user_added_overrides, custom_capability_view
from lib.custom_provider.discovery import match_discovered_model
from lib.custom_provider.endpoints import ProviderConnectionSnapshot, get_endpoint_spec
from lib.custom_provider.model_facts import decision_model_facts
from lib.db.models import ApiCall
from tests.catalog_support import catalog_of, install_catalog, with_min_app_version
from tests.http_capture import capture_http


@pytest.mark.parametrize(
    ("name", "endpoint"),
    [
        ("google/gemini-decision-2", "gemini-decisions"),
        ("gpt-6-luna", "openai-decisions"),
        ("decision-model", "systemone"),
        ("agnes-sys1-1.0", "systemone"),
        ("clef-omni", "systemone"),
    ],
)
def test_decision_discovery_without_official_catalog(name: str, endpoint: str, monkeypatch: pytest.MonkeyPatch):
    install_catalog(monkeypatch, catalog_of((), {}))
    assert match_discovered_model(name, "openai")[1] == endpoint
    assert get_endpoint_spec(endpoint).media_type == "decision"
    assert infer_builtin_endpoint("gemini-vertex", "decision", name) == "gemini-vertex-decisions"


def test_decision_discovery_respects_explicit_media_type_for_shared_model_name():
    assert match_discovered_model("gpt-6-luna", "openai", "decision") == (None, "openai-decisions")
    assert match_discovered_model("gpt-6-luna", "openai")[1] == "openai-chat"


def test_decision_facts_from_user_entry_and_overrides():
    entry = new_entry(
        maker="sample",
        name="inspector",
        media_type="decision",
        facts={"image_input": True, "max_images_per_question": 3},
    )
    entry = edited_entry(entry, facts={"document_input": True})
    overrides = {"max_images_per_question": 1, "question_kinds": ["choice"], "audio_input": True}
    with query.bind_catalog_runtime():
        query.install_user_entries([entry], [entry.key])
        binding = "sample/inspector"
        facts = decision_model_facts("alias", overrides, endpoint="systemone", entry_binding=binding)
        assert facts == DecisionFacts(
            image_input=True,
            document_input=True,
            audio_input=True,
            max_images_per_question=1,
            question_kinds=("choice",),
        )
        view = custom_capability_view(
            model_id="alias",
            endpoint="systemone",
            spec=get_endpoint_spec("systemone"),
            raw_overrides=overrides,
            applied_overrides=None,
            entry_binding=binding,
        )
        assert view.base["max_images_per_question"] == 3
        assert view.effective["max_images_per_question"] == 1
        assert "question_kinds" in view.editable
        query.install_user_added_models(
            [
                query.UserAddedModel(
                    "dashscope", "alias", "decision", entry_binding=binding, capability_overrides=overrides
                )
            ]
        )
        builtin = query.provider_model_view("dashscope", "alias", "decision")
        assert builtin is not None
        assert builtin.model.decision == facts
        with pytest.raises(OverrideRejected):
            check_user_added_overrides("dashscope", "alias", builtin, {"max_images_per_question": False})


def test_openai_decision_facts_clamp_entry_and_legacy_overrides():
    entry = new_entry(
        maker="sample",
        name="omni-judge",
        media_type="decision",
        facts={"image_input": True, "video_input": True, "audio_input": True, "document_input": True},
    )
    with query.bind_catalog_runtime():
        query.install_user_entries([entry], [entry.key])
        facts = decision_model_facts(
            "alias",
            {"video_input": True, "audio_input": True, "document_input": True, "max_questions_per_request": 9},
            endpoint="openai-decisions",
            entry_binding="sample/omni-judge",
        )
        assert facts.image_input is True
        assert facts.video_input is False
        assert facts.audio_input is False
        assert facts.document_input is False
        assert facts.max_questions_per_request == 9
        view = custom_capability_view(
            model_id="alias",
            endpoint="openai-decisions",
            spec=get_endpoint_spec("openai-decisions"),
            raw_overrides={"video_input": True, "max_questions_per_request": 9},
            applied_overrides=None,
            entry_binding="sample/omni-judge",
        )
        assert {"video_input", "audio_input", "document_input"}.isdisjoint(view.editable)
        assert view.overrides == {"max_questions_per_request": 9}
        assert view.effective["video_input"] is False


def test_decision_catalog_version_gate(monkeypatch: pytest.MonkeyPatch):
    entry = new_entry(maker="sample", name="inspector", media_type="decision")
    data = with_min_app_version(catalog_of((entry,), {"openai": ("sample/inspector",)}), "openai", "inspector", "1.1.0")
    install_catalog(monkeypatch, data, app_version="1.0.9")
    assert query.provider_model_view("openai", "inspector", "decision") is None
    install_catalog(monkeypatch, data, app_version="1.1.0")
    view = query.provider_model_view("openai", "inspector", "decision")
    assert view is not None
    assert view.model.decision == DecisionFacts()


@pytest.mark.parametrize("endpoint", ["systemone", "openai-decisions", "gemini-decisions"])
async def test_custom_decision_paths(endpoint: str, db_factory: async_sessionmaker):
    base = "https://gateway.example/proxy/v1.5" if endpoint == "gemini-decisions" else "http://127.0.0.1/proxy/v1"
    provider = ProviderConnectionSnapshot(
        9, "custom-9", base, "key", capability_overrides={"max_questions_per_request": 7}
    )
    spec = get_endpoint_spec(endpoint)
    backend = spec.build_backend(provider, "judge", {"generate": "/run/{{ model }}"})
    assert isinstance(backend, DecisionBackend)
    assert backend.facts.max_questions_per_request == 7
    with capture_http() as router:
        route = router.post(provider.base_url + "/run/judge").respond(
            json={"answers": {"ok": {"noul": 1}}, "usage": {"input_tokens": 15}}
        )
        await backend.decide(
            DecisionRequest((), "test", {"ok": BinaryQuestion("ok?")}), ledger=Ledger(session_factory=db_factory)
        )
    assert json.loads(route.calls.last.request.content)["model"] == "judge"
    async with db_factory() as session:
        row = (await session.scalars(select(ApiCall))).one()
    assert row.provider == "custom-9"


async def test_agnes_decision_uses_its_own_default_host(db_factory: async_sessionmaker):
    spec = get_provider_spec("agnes", "decision")
    backend = create_backend(spec.registry_backend, provider_id=spec.provider_id, model="agnes-sys1-1.0", api_key="key")
    with capture_http() as router:
        route = router.post("https://apihub.agnes-ai.com/v1/systemone").respond(
            json={"answers": {"ok": {"noul": 1}}, "usage": {"input_tokens": 15}}
        )
        await backend.decide(
            DecisionRequest((), "test", {"ok": BinaryQuestion("ok?")}), ledger=Ledger(session_factory=db_factory)
        )
    assert route.call_count == 1
