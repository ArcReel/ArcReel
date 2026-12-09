"""Focused unit tests for SSE disconnect handling in project_events router."""

import contextlib
from types import SimpleNamespace

import pytest

from server.routers.projects import project_events as project_events_router


class _StubRequest:
    def __init__(self, app, *, disconnect_after: int | None = None):
        self.app = app
        self._disconnect_after = disconnect_after
        self._calls = 0

    async def is_disconnected(self):
        self._calls += 1
        return self._disconnect_after is not None and self._calls > self._disconnect_after


async def test_stream_breaks_on_disconnect_during_continuous_events():
    class _BusyService:
        unsubscribed = False

        @contextlib.asynccontextmanager
        async def stream_events(self, project_name: str, *, idle_timeout: float = 1.0, episode: int | None = None):
            async def _iter():
                yield ("snapshot", {"project_name": project_name, "fingerprint": "fp-0"})
                i = 0
                while True:
                    i += 1
                    yield ("changes", {"batch_id": f"b{i}", "fingerprint": f"fp-{i}"})

            try:
                yield _iter()
            finally:
                self.unsubscribed = True

    service = _BusyService()
    request = _StubRequest(SimpleNamespace(state=SimpleNamespace(project_event_service=service)), disconnect_after=1)
    stream = project_events_router.stream_project_events("demo", request, service=service)
    assert (await anext(stream)).event == "snapshot"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert service.unsubscribed is True


async def test_stream_ends_naturally_after_project_deleted_event():
    class _DeletedService:
        unsubscribed = False

        @contextlib.asynccontextmanager
        async def stream_events(self, project_name: str, *, idle_timeout: float = 1.0, episode: int | None = None):
            async def _iter():
                yield ("snapshot", {"project_name": project_name, "fingerprint": "fp-0"})
                yield ("project_deleted", {"project_name": project_name})

            try:
                yield _iter()
            finally:
                self.unsubscribed = True

    service = _DeletedService()
    request = _StubRequest(SimpleNamespace(state=SimpleNamespace(project_event_service=service)))
    stream = project_events_router.stream_project_events("demo", request, service=service)
    assert (await anext(stream)).event == "snapshot"
    deleted_event = await anext(stream)
    assert deleted_event.event == "project_deleted"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert service.unsubscribed is True
