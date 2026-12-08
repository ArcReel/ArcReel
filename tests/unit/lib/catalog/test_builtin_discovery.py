"""内置供应商获取模型：按供应商取模型列表接口的地址与形态，只取模型 ID，按清单中的 API 模型名精确匹配。"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, wait
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import httpx2
import pytest

from arcreel_catalog_core import BuiltinProviderListing, BuiltinProviderModel
from lib.backends.artifact_download_guard import ArtifactDestinationRejectedError
from lib.catalog import builtin_discovery
from lib.catalog import query as catalog
from tests.catalog_support import install_catalog
from tests.http_capture import capture_http, only_request


def _openai_list(*model_ids: str) -> dict:
    return {"object": "list", "data": [{"id": m, "object": "model", "created": 0, "owned_by": "x"} for m in model_ids]}


@pytest.mark.parametrize(
    ("provider_id", "base_url", "expected_url"),
    [
        ("openai", None, "https://api.openai.com/v1/models"),
        ("openai", "https://relay.example.com/v1", "https://relay.example.com/v1/models"),
        ("grok", None, "https://api.x.ai/v1/models"),
        ("dashscope", None, "https://dashscope.aliyuncs.com/compatible-mode/v1/models"),
        ("minimax", None, "https://api.minimaxi.com/v1/models"),
        ("agnes", None, "https://apihub.agnes-ai.com/v1/models"),
    ],
)
def test_openai_form_lists_ids_from_provider_base_url(provider_id: str, base_url: str | None, expected_url: str):
    config = {"api_key": "sk-test", **({"base_url": base_url} if base_url else {})}
    with capture_http() as http:
        route = http.get(expected_url).respond(json=_openai_list("b-model", "a-model"))
        ids = builtin_discovery.list_model_ids(provider_id, config)

    assert only_request(route).headers["authorization"] == "Bearer sk-test"
    assert sorted(ids) == ["a-model", "b-model"]


def test_anthropic_discovery_pages_preserve_order_and_stop_on_repeated_cursor():
    with capture_http() as http:
        route = http.get("http://127.0.0.1:8080/v1/models").mock(
            side_effect=[
                httpx2.Response(200, json={"data": [{"id": "z"}, {"id": "a"}], "has_more": True, "last_id": "a"}),
                httpx2.Response(200, json={"data": [{"id": "a"}, {"id": "b"}], "has_more": True, "last_id": "a"}),
            ]
        )
        ids = builtin_discovery.list_model_ids("anthropic", {"base_url": "http://127.0.0.1:8080", "api_key": "test"})
    assert ids == ["z", "a", "b"]
    assert [dict(call.request.url.params) for call in route.calls] == [{}, {"after_id": "a"}]


@pytest.mark.parametrize("redirect", [False, True])
def test_anthropic_models_reject_metadata_before_transport(redirect):
    gateway = "http://127.0.0.1:8080"
    metadata = "http://169.254.169.254"
    with capture_http() as http:
        source = http.get(f"{gateway}/v1/models").respond(307, headers={"location": f"{metadata}/v1/models"})
        target = http.get(f"{metadata}/v1/models")
        with pytest.raises(ArtifactDestinationRejectedError):
            builtin_discovery.list_model_ids(
                "anthropic", {"base_url": gateway if redirect else metadata, "api_key": "test"}
            )
    assert source.call_count == int(redirect)
    assert not target.called


def test_anthropic_discovery_spends_one_budget_across_pages(monkeypatch):
    now = 10.0
    monkeypatch.setattr(builtin_discovery, "time", SimpleNamespace(monotonic=lambda: now))

    def page(request):
        nonlocal now
        now += 3
        cursor = "b" if "after_id" in request.url.params else "a"
        return httpx2.Response(200, json={"data": [{"id": cursor}], "has_more": True, "last_id": cursor})

    with capture_http() as http:
        route = http.get("http://127.0.0.1:8080/v1/models").mock(side_effect=page)
        with pytest.raises(TimeoutError):
            builtin_discovery.list_model_ids(
                "anthropic", {"base_url": "http://127.0.0.1:8080", "api_key": "test"}, timeout=5
            )
    assert [call.request.extensions["timeout"]["read"] for call in route.calls] == [5, 2]


@pytest.mark.parametrize("bearer_retry", [False, True])
def test_anthropic_models_redirect_scopes_credentials_to_initial_origin(bearer_retry):
    with capture_http() as http:
        source = http.get("http://127.0.0.1:8080/v1/models")
        responses = [httpx2.Response(401)] if bearer_retry else []
        responses.append(httpx2.Response(302, headers={"Location": "http://127.0.0.1:8081/models"}))
        source.mock(side_effect=responses)
        target = http.get("http://127.0.0.1:8081/models").respond(json={"data": [{"id": "test-model"}]})
        ids = builtin_discovery.list_model_ids("anthropic", {"base_url": "http://127.0.0.1:8080", "api_key": "test"})

    assert ids == ["test-model"]
    assert source.calls[0].request.headers["x-api-key"] == "test"
    if bearer_retry:
        assert source.calls[1].request.headers["Authorization"] == "Bearer test"
    forwarded = only_request(target).headers
    assert "x-api-key" not in forwarded
    assert "Authorization" not in forwarded


def test_openai_without_configured_base_url_ignores_the_environment_base_url(monkeypatch: pytest.MonkeyPatch):
    """没配 base_url 时请求官方地址，不随 SDK 改读 OPENAI_BASE_URL，密钥不会发到环境变量指定的主机。"""
    monkeypatch.setenv("OPENAI_BASE_URL", "https://env-relay.example.com/v1")
    with capture_http() as http:
        route = http.get("https://api.openai.com/v1/models").respond(json=_openai_list("a-model"))
        ids = builtin_discovery.list_model_ids("openai", {"api_key": "sk-test"})

    assert only_request(route).headers["authorization"] == "Bearer sk-test"
    assert ids == ["a-model"]


def test_google_form_strips_path_prefix():
    with capture_http() as http:
        route = http.get(url__startswith="https://generativelanguage.googleapis.com/").respond(
            json={"models": [{"name": "models/gemini-3-flash-preview"}, {"name": "models/veo-3.1-generate-preview"}]}
        )
        ids = builtin_discovery.list_model_ids("gemini-aistudio", {"api_key": "g-key"})

    request = only_request(route)
    assert request.headers["x-goog-api-key"] == "g-key"
    assert request.extensions["timeout"]["read"] == 30
    assert ids == ["gemini-3-flash-preview", "veo-3.1-generate-preview"]


@pytest.mark.parametrize("credentials_path", ["", "missing.json"])
def test_vertex_without_a_credentials_file_is_a_config_error(tmp_path, credentials_path: str):
    path = str(tmp_path / credentials_path) if credentials_path else ""

    with pytest.raises(builtin_discovery.BuiltinDiscoveryConfigError) as exc_info:
        builtin_discovery.list_model_ids("gemini-vertex", {"credentials_path": path})

    assert exc_info.value.code == "file_not_found"
    assert exc_info.value.params == {"path": path}


def test_classify_lists_amphibious_listing_once_per_model_key_and_infers_unknown_media():
    rows = builtin_discovery.classify_model_ids("kling", ["kling-v3-omni", "acme-video-x"])

    assert [(r.model_id, r.recognized, r.model_key, r.media_type) for r in rows] == [
        ("acme-video-x", False, None, "video"),
        ("kling-v3-omni", True, "kling-v3-omni-image", "image"),
        ("kling-v3-omni", True, "kling-v3-omni", "video"),
    ]


def test_classify_carries_the_entry_an_unlisted_model_name_maps_to():
    rows = {
        r.model_id: r for r in builtin_discovery.classify_model_ids("dashscope", ["Qwen3-Max", "gpt-5.5", "acme-x"])
    }

    assert all(not r.recognized and r.model_key is None for r in rows.values())
    assert [rows[m].entry.name if rows[m].entry else None for m in ("Qwen3-Max", "gpt-5.5", "acme-x")] == [
        "qwen3-max",
        "gpt-5.5",
        None,
    ]
    assert rows["gpt-5.5"].media_type == "text"


def test_classify_unlisted_amphibious_name_maps_within_inferred_media_type(monkeypatch: pytest.MonkeyPatch):
    data = catalog.factory_snapshot()
    entries = tuple(
        replace(e, aliases=(*e.aliases, "relay-painter")) if e.name == "gpt-image-2" else e for e in data.entries
    )
    install_catalog(monkeypatch, replace(data, entries=entries))

    (row,) = builtin_discovery.classify_model_ids("dashscope", ["relay-painter"])

    assert (row.recognized, row.media_type, row.entry.name if row.entry else None) == (False, "image", "gpt-image-2")


def _fake_vertex_client_factory(
    monkeypatch: pytest.MonkeyPatch,
    location_handlers: dict[str, list[str] | BaseException | Callable[[], Iterable[SimpleNamespace]]],
    *,
    seen_calls: list[tuple[str, float]] | None = None,
) -> list[str]:
    """Stub Vertex credential loading and per-location probe client."""
    loaded_paths: list[str] = []

    def fake_load(credentials_path: str | None):
        loaded_paths.append(credentials_path or "")
        return "demo-project", object()

    @contextmanager
    def fake_open(*, project_id=None, credentials=None, location="global", timeout=30.0, **_kwargs):
        assert project_id == "demo-project"
        assert credentials is not None
        if seen_calls is not None:
            seen_calls.append((location, timeout))

        def _list():
            handler = location_handlers[location]
            if callable(handler):
                return handler()
            if isinstance(handler, BaseException):
                raise handler
            return [SimpleNamespace(name=n) for n in handler]

        yield SimpleNamespace(models=SimpleNamespace(list=_list))

    monkeypatch.setattr(builtin_discovery, "load_vertex_probe_credentials", fake_load)
    monkeypatch.setattr(builtin_discovery, "open_google_vertex_probe_client", fake_open)
    return loaded_paths


def test_vertex_discovery_merges_global_and_us_central1_and_dedups_before_classification(
    monkeypatch: pytest.MonkeyPatch,
):
    """Vertex 多区域发现合并 global 与 us-central1，分类前去重且保留单 API 名对应多官方模型条目。"""
    data = catalog.factory_snapshot()
    amphibious_api_name = "gemini-amphibious-test"
    text_entry = next(e for e in data.entries if e.media_type == "text")
    image_entry = next(e for e in data.entries if e.media_type == "image")
    existing_vertex = data.builtin_providers["gemini-vertex"]
    extra_models = (
        *existing_vertex.models,
        BuiltinProviderModel(
            api_model_name=amphibious_api_name,
            entry=f"{text_entry.maker}/{text_entry.name}",
            media_type="text",
        ),
        BuiltinProviderModel(
            api_model_name=amphibious_api_name,
            entry=f"{image_entry.maker}/{image_entry.name}",
            media_type="image",
        ),
    )
    monkeypatch.setitem(
        catalog._LEGACY_MODEL_KEYS,
        ("gemini-vertex", amphibious_api_name, "image"),
        f"{amphibious_api_name}-image",
    )
    install_catalog(
        monkeypatch,
        replace(
            data,
            builtin_providers={
                **data.builtin_providers,
                "gemini-vertex": BuiltinProviderListing(models=extra_models, defaults=existing_vertex.defaults),
            },
        ),
    )

    seen_calls: list[tuple[str, float]] = []
    loaded = _fake_vertex_client_factory(
        monkeypatch,
        {
            "global": [
                f"publishers/google/models/{amphibious_api_name}",
                "publishers/google/models/gemini-2.5-pro",
            ],
            "us-central1": [
                f"publishers/google/models/{amphibious_api_name}",
                "publishers/google/models/veo-3.1-generate-preview",
            ],
        },
        seen_calls=seen_calls,
    )

    result = builtin_discovery.discover_model_ids(
        "gemini-vertex",
        {"credentials_path": "/fake/vertex.json"},
        timeout=12.0,
    )

    assert loaded == ["/fake/vertex.json"]
    assert sorted(seen_calls) == [("global", 12.0), ("us-central1", 12.0)]
    assert result.region_failures == ()
    assert result.model_ids == [
        amphibious_api_name,
        "gemini-2.5-pro",
        "veo-3.1-generate-preview",
    ]

    classified = builtin_discovery.classify_model_ids("gemini-vertex", result.model_ids)
    amphibious_rows = [r for r in classified if r.model_id == amphibious_api_name]
    assert len(amphibious_rows) == 2
    assert {r.media_type for r in amphibious_rows} == {"text", "image"}
    assert all(r.recognized and r.model_key is not None for r in amphibious_rows)


def test_vertex_discovery_ignores_environment_base_url(monkeypatch: pytest.MonkeyPatch):
    from google.oauth2.credentials import Credentials

    monkeypatch.setenv("GOOGLE_VERTEX_BASE_URL", "https://override.invalid/")
    monkeypatch.setattr(
        builtin_discovery, "load_vertex_probe_credentials", lambda _: ("test-project", Credentials(token="test-token"))
    )
    with capture_http(assert_all_called=True) as router:
        for host in ("aiplatform.googleapis.com", "us-central1-aiplatform.googleapis.com"):
            router.get(host=host).respond(json={"models": [{"name": "publishers/google/models/example"}]})
        result = builtin_discovery.discover_model_ids("gemini-vertex", {"credentials_path": "ignored"})
    assert result.model_ids == ["example"]
    assert result.region_failures == ()


def test_vertex_discovery_returns_partial_results_when_one_region_fails(monkeypatch: pytest.MonkeyPatch):
    _fake_vertex_client_factory(
        monkeypatch,
        {
            "global": ["publishers/google/models/gemini-2.5-pro"],
            "us-central1": PermissionError("403 forbidden"),
        },
    )

    result = builtin_discovery.discover_model_ids("gemini-vertex", {"credentials_path": "/fake/vertex.json"})

    assert result.model_ids == ["gemini-2.5-pro"]
    assert len(result.region_failures) == 1
    assert result.region_failures[0].location == "us-central1"
    assert isinstance(result.region_failures[0].error, PermissionError)


def test_vertex_discovery_enforces_single_total_timeout_and_preserves_fast_region(monkeypatch: pytest.MonkeyPatch):
    release = threading.Event()

    entered = threading.Event()
    advanced = threading.Event()
    finished = threading.Event()

    def slow_region():
        try:
            entered.set()
            assert release.wait(timeout=10)
            yield SimpleNamespace(name="publishers/google/models/veo-slow")
            advanced.set()
        finally:
            finished.set()

    def expire_after_fast_region(futures, timeout):
        assert entered.wait(timeout=10)
        return wait(futures, timeout=timeout, return_when=FIRST_COMPLETED)

    _fake_vertex_client_factory(
        monkeypatch,
        {
            "global": ["publishers/google/models/gemini-2.5-pro"],
            "us-central1": slow_region,
        },
    )

    try:
        result = builtin_discovery.discover_model_ids(
            "gemini-vertex",
            {"credentials_path": "/fake/vertex.json"},
            wait_fn=expire_after_fast_region,
        )
    finally:
        release.set()

    assert finished.wait(timeout=10)
    assert not advanced.is_set()

    assert result.model_ids == ["gemini-2.5-pro"]
    assert len(result.region_failures) == 1
    assert result.region_failures[0].location == "us-central1"
    assert isinstance(result.region_failures[0].error, TimeoutError)


def test_vertex_discovery_raises_when_all_regions_fail(monkeypatch: pytest.MonkeyPatch):
    _fake_vertex_client_factory(
        monkeypatch,
        {
            "global": RuntimeError("global down"),
            "us-central1": RuntimeError("us-central1 down"),
        },
    )

    with pytest.raises(RuntimeError, match="global down"):
        builtin_discovery.discover_model_ids("gemini-vertex", {"credentials_path": "/fake/vertex.json"})
