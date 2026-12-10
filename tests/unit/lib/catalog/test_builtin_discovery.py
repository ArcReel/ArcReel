"""内置供应商获取模型：按供应商取模型列表接口的地址与形态，只取模型 ID，按清单中的 API 模型名精确匹配。"""

import threading
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, wait
from contextlib import contextmanager
from types import SimpleNamespace

import httpx2
import pytest

from lib.backends.artifact_download_guard import ArtifactDestinationRejectedError
from lib.catalog import builtin_discovery
from tests.http_capture import capture_http, only_request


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
