"""REST projection for presentation preview and editable download."""

import json
import zipfile
from collections import deque
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.i18n.en import errors as en_errors
from lib.telemetry.client import telemetry
from server.http.error_handlers import register_error_handlers
from server.routers.projects import presentations
from server.services.presentation.presentation_read_model import PresentationUnavailableError

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class _Result:
    def to_dict(self):
        return {
            "schema_version": 1,
            "unit_id": "E1S01",
            "variant": "post_production",
            "selection": "current",
            "currency": "stale",
        }


class _ReadModel:
    def __init__(self, error: Exception | None = None):
        self.error = error
        self.calls = []

    async def materialize_unit(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return _Result()


class _Bundle:
    def __init__(self, path: Path):
        self.path = path
        self.calls = []

    async def export_unit(self, **kwargs):
        self.calls.append(kwargs)
        return self.path


def _client(*, reader=None, bundle=None) -> TestClient:
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(presentations.router, prefix="/api/v1")
    if reader is not None:
        app.dependency_overrides[presentations.get_presentation_read_model] = lambda: reader
    if bundle is not None:
        app.dependency_overrides[presentations.get_presentation_bundle_service] = lambda: bundle
    return TestClient(app, raise_server_exceptions=False)


def test_preview_returns_shared_model_and_forwards_version_selection() -> None:
    reader = _ReadModel()
    client = _client(reader=reader)

    response = client.get(
        "/api/v1/projects/demo/presentations/videos/E1S01",
        params={"variant": "post_production", "video_version": 3},
    )

    assert response.status_code == 200
    assert response.json()["currency"] == "stale"
    assert reader.calls == [
        {
            "project_name": "demo",
            "resource_type": "videos",
            "resource_id": "E1S01",
            "variant": "post_production",
            "video_version": 3,
            "audio_version": None,
        }
    ]


def test_preview_maps_unavailable_selection_to_localized_422() -> None:
    reader = _ReadModel(PresentationUnavailableError("secret/internal/path"))
    client = _client(reader=reader)

    response = client.get("/api/v1/projects/demo/presentations/videos/E1S01", headers={"Accept-Language": "en"})

    assert response.status_code == 422
    assert response.json()["detail"] == en_errors.MESSAGES["presentation_unavailable"]
    assert "secret/internal/path" not in response.text


def test_bundle_returns_zip_and_forwards_same_selection(tmp_path: Path, telemetry_events) -> None:
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    path = bundle_dir / "presentation.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("presentation.json", json.dumps({"unit_id": "E1S01"}))
    expected = path.read_bytes()
    bundle = _Bundle(path)
    client = _client(bundle=bundle)

    response = client.get(
        "/api/v1/projects/demo/presentations/reference_videos/E1U01/bundle",
        params={"variant": "use_tts", "video_version": 2, "audio_version": 4},
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.content == expected
    [delivery] = telemetry_events("delivery_completed")
    assert (delivery["source"], delivery["step"]) == ("webui", "downloaded")
    assert bundle.calls == [
        {
            "project_name": "demo",
            "resource_type": "reference_videos",
            "resource_id": "E1U01",
            "variant": "use_tts",
            "video_version": 2,
            "audio_version": 4,
        }
    ]


def test_bundle_preflight_records_only_the_code_and_preserves_errors(monkeypatch):
    class Unavailable:
        async def export_unit(self, **kwargs):
            raise PresentationUnavailableError("private_path")

    client = _client(bundle=Unavailable())
    path = "/api/v1/projects/demo/presentations/videos/E1S01/bundle"
    monkeypatch.setattr(telemetry, "_enabled", True)
    monkeypatch.setattr(telemetry, "_queue", deque())
    assert client.get(path).status_code == 422
    [event] = telemetry._queue
    assert event["event"] == "delivery_blocked"
    assert event["properties"] == {
        "kind": "presentation_bundle",
        "failure_code": "presentation_unavailable",
        "source": "webui",
        "project_hash": telemetry.anon_ref("demo"),
        "is_sample": False,
    }

    def fail(*args):
        raise RuntimeError

    monkeypatch.setattr(telemetry, "record", fail)
    assert client.get(path).status_code == 422
