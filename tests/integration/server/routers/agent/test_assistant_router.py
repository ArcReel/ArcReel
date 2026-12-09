import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.agent.permissions import PermissionModeUnsupportedError
from lib.agent.session_config import (
    InvalidAgentReasoningEffortError,
    MissingAgentConnectionError,
    UnsupportedAgentReasoningEffortError,
)
from server.agent_runtime.driver import CapabilityUnsupportedError, EngineAccountMismatchError
from server.agent_runtime.service import SessionSupersededError
from server.agent_runtime.session_manager import (
    SessionArchivedError,
    SessionBusyError,
    SessionCapacityError,
    SessionConfigSwitchError,
    SessionTranscriptTransferError,
    UnrecordedMessageError,
)
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.http.i18n import get_translator
from server.routers.agent import assistant
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import make_session_meta, make_translator

pytestmark = pytest.mark.usefixtures("bound_db_factory")

PROJECT = "demo"
PREFIX = f"/api/v1/projects/{PROJECT}/assistant"


class _FakeService:
    def __init__(self):
        self.config_fields = None
        self.sessions = {
            "session-1": make_session_meta(id="session-1", project_name=PROJECT),
            "bad": make_session_meta(id="bad", project_name=PROJECT),
        }

    async def send_or_create(
        self,
        project_name,
        content,
        session_id=None,
        images=None,
        locale=None,
        client_key=None,
        source_kind_provided=False,
        source_kind=None,
        connection_id_provided=False,
        provider_id_provided=False,
        provider_id=None,
        wire_protocol_provided=False,
        wire_protocol=None,
        engine_kind_provided=False,
        engine_kind=None,
        model_provided=False,
        reasoning_effort_provided=False,
        permission_mode_provided=False,
        connection_id=None,
        model=None,
        reasoning_effort=None,
        permission_mode=None,
    ):
        self.config_fields = (
            (connection_id_provided, connection_id),
            (model_provided, model),
            (reasoning_effort_provided, reasoning_effort),
            (permission_mode_provided, permission_mode),
        )
        if project_name == "missing":
            raise FileNotFoundError(project_name)
        if project_name == "at-capacity":
            raise SessionCapacityError()
        if session_id == "superseded":
            raise SessionSupersededError(session_id)
        if session_id == "archived":
            raise SessionArchivedError(session_id)
        if session_id == "unrecorded":
            raise UnrecordedMessageError(session_id)
        if session_id == "missing-cred":
            raise MissingAgentConnectionError(99)
        if not content.strip() and not images:
            raise ValueError("空消息")
        returned_id = session_id or "sdk-new-session"
        return {"status": "accepted", "session_id": returned_id}

    async def update_session_config(
        self,
        project_name,
        session_id,
        *,
        source_kind_provided=False,
        source_kind=None,
        connection_id_provided=False,
        connection_id=None,
        provider_id_provided=False,
        provider_id=None,
        wire_protocol_provided=False,
        wire_protocol=None,
        engine_kind_provided=False,
        engine_kind=None,
        model_provided=False,
        model=None,
        reasoning_effort_provided=False,
        reasoning_effort=None,
        permission_mode_provided=False,
        permission_mode=None,
        locale=None,
    ):
        self.config_fields = (
            (connection_id_provided, connection_id),
            (model_provided, model),
            (reasoning_effort_provided, reasoning_effort),
            (permission_mode_provided, permission_mode),
        )
        if project_name != PROJECT or session_id not in self.sessions:
            raise FileNotFoundError(session_id)
        if session_id == "busy":
            raise SessionBusyError(session_id)
        if connection_id == 999:
            raise MissingAgentConnectionError(999)
        if reasoning_effort == "ultra":
            raise InvalidAgentReasoningEffortError("ultra")
        if reasoning_effort == "max":
            raise UnsupportedAgentReasoningEffortError(effort="max", model="known-model", allowed=("low", "medium"))
        if permission_mode == "approval-required":
            raise PermissionModeUnsupportedError(
                requested="approval-required", engine_kind="claude_code", reason="not supported"
            )
        if model in ("account-other", "account-unverified"):
            raise EngineAccountMismatchError(
                expected_account_ref="claude:org:a",
                actual_account_ref="claude:org:b" if model == "account-other" else None,
            )
        if model == "history-locked":
            raise SessionTranscriptTransferError("The original Claude transcript is unavailable")
        if model and model.startswith("unsupported:"):
            raise CapabilityUnsupportedError(model.split(":", 1)[1], engine_kind="codex")
        if model == "boom":
            raise SessionConfigSwitchError("switch failed: api_key=secret-value")
        return {
            "session": make_session_meta(
                id=session_id,
                project_name=PROJECT,
                connection_id=connection_id or 1,
                model=model or "claude-sonnet-4-6",
                reasoning_effort=reasoning_effort,
                permission_mode=permission_mode or "full-access",
            ),
            "switch_mode": "hot",
            "reasoning_effort_reset": False,
            "previous_reasoning_effort": None,
        }

    async def respond_approval(self, session_id, approval_id, resolution, **_kwargs):
        if session_id == "missing":
            raise FileNotFoundError(session_id)
        if approval_id == "bad":
            raise ValueError("unknown approval")
        return {
            "status": "accepted",
            "session_id": session_id,
            "approval_id": approval_id,
            "decision": resolution.decision,
        }

    async def list_sessions(self, **kwargs):
        return [make_session_meta(id="session-1", project_name=kwargs.get("project_name") or "demo")]

    async def get_session(self, session_id):
        if session_id == "error":
            raise RuntimeError("boom")
        return self.sessions.get(session_id)

    async def delete_session(self, session_id):
        return session_id in self.sessions

    async def interrupt_session(self, session_id, **kwargs):
        if session_id == "missing":
            raise FileNotFoundError(session_id)
        if session_id == "bad":
            raise ValueError("bad")
        return {"status": "accepted", "session_id": session_id, "session_status": "interrupted"}

    async def answer_user_question(self, session_id, question_id, answers, **kwargs):
        if session_id == "missing":
            raise FileNotFoundError(session_id)
        if question_id == "bad":
            raise ValueError("bad question")
        return {"status": "accepted", "session_id": session_id, "question_id": question_id, "answers": answers}

    def list_available_skills(self, project_name=None):
        if project_name == "missing":
            raise FileNotFoundError(project_name)
        return [{"name": "skill-a"}]


_FAKE_USER = CurrentUserInfo(id="default", sub="testuser", role="admin")


def _client(monkeypatch):
    fake = _FakeService()
    monkeypatch.setattr(assistant, "get_assistant_service", lambda: fake)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: _FAKE_USER
    app.dependency_overrides[get_translator] = lambda: make_translator()
    app.include_router(
        assistant.router, prefix="/api/v1/projects/{project_name}/assistant", dependencies=AUTH_DEPENDENCIES
    )
    register_error_handlers(app)
    return TestClient(app)


class TestAssistantRouter:
    def test_full_endpoints_and_errors(self, monkeypatch):
        with _client(monkeypatch) as client:
            send_new = client.post(f"{PREFIX}/sessions/send", json={"content": "hello"})
            assert send_new.status_code == 200
            assert send_new.json()["session_id"] == "sdk-new-session"

            send_existing = client.post(
                f"{PREFIX}/sessions/send",
                json={"content": "hello", "session_id": "session-1"},
            )
            assert send_existing.status_code == 200
            assert send_existing.json()["session_id"] == "session-1"

            send_missing_project = client.post(
                "/api/v1/projects/missing/assistant/sessions/send",
                json={"content": "hello"},
            )
            assert send_missing_project.status_code == 404

            send_empty = client.post(f"{PREFIX}/sessions/send", json={"content": "   "})
            assert send_empty.status_code == 400

            send_at_capacity = client.post(
                "/api/v1/projects/at-capacity/assistant/sessions/send",
                json={"content": "hello"},
            )
            assert send_at_capacity.status_code == 503

            send_superseded = client.post(
                f"{PREFIX}/sessions/send",
                json={"content": "hello", "session_id": "superseded"},
            )
            assert send_superseded.status_code == 409

            send_unrecorded = client.post(
                f"{PREFIX}/sessions/send",
                json={"content": "hello", "session_id": "unrecorded", "client_key": "ck-1"},
            )
            assert send_unrecorded.status_code == 409

            listed = client.get(f"{PREFIX}/sessions")
            assert listed.status_code == 200
            assert listed.json()["sessions"][0]["id"] == "session-1"

            get_ok = client.get(f"{PREFIX}/sessions/session-1")
            assert get_ok.status_code == 200

            get_missing = client.get(f"{PREFIX}/sessions/missing")
            assert get_missing.status_code == 404

            delete_ok = client.delete(f"{PREFIX}/sessions/session-1")
            assert delete_ok.status_code == 200

            delete_missing = client.delete(f"{PREFIX}/sessions/no")
            assert delete_missing.status_code == 404

            messages = client.get(f"{PREFIX}/sessions/session-1/messages")
            assert messages.status_code == 410

            snapshot_gone = client.get(f"{PREFIX}/sessions/session-1/snapshot")
            assert snapshot_gone.status_code == 410

            interrupt_ok = client.post(f"{PREFIX}/sessions/session-1/interrupt")
            assert interrupt_ok.status_code == 200

            interrupt_missing = client.post(f"{PREFIX}/sessions/missing/interrupt")
            assert interrupt_missing.status_code == 404

            interrupt_bad = client.post(f"{PREFIX}/sessions/bad/interrupt")
            assert interrupt_bad.status_code == 400

            answer_empty = client.post(
                f"{PREFIX}/sessions/session-1/questions/q1/answer",
                json={"answers": {}},
            )
            assert answer_empty.status_code == 400

            answer_ok = client.post(
                f"{PREFIX}/sessions/session-1/questions/q1/answer",
                json={"answers": {"Q": "A"}},
            )
            assert answer_ok.status_code == 200

            answer_missing = client.post(
                f"{PREFIX}/sessions/missing/questions/q1/answer",
                json={"answers": {"Q": "A"}},
            )
            assert answer_missing.status_code == 404

            answer_bad = client.post(
                f"{PREFIX}/sessions/session-1/questions/bad/answer",
                json={"answers": {"Q": "A"}},
            )
            assert answer_bad.status_code == 400

            stream_gone = client.get(f"{PREFIX}/sessions/session-1/stream")
            assert stream_gone.status_code == 410

            skills_ok = client.get(f"{PREFIX}/skills")
            assert skills_ok.status_code == 200
            assert skills_ok.json()["skills"][0]["name"] == "skill-a"

            skills_missing = client.get("/api/v1/projects/missing/assistant/skills")
            assert skills_missing.status_code == 404

    def test_send_with_timeout_error(self, monkeypatch):
        """TimeoutError 应返回 504。"""
        fake = _FakeService()

        async def _timeout_send_or_create(
            project_name, content, session_id=None, images=None, locale=None, client_key=None, **_kwargs
        ):
            raise TimeoutError("timeout")

        fake.send_or_create = _timeout_send_or_create
        monkeypatch.setattr(assistant, "get_assistant_service", lambda: fake)
        app = FastAPI()
        app.dependency_overrides[get_current_user] = lambda: _FAKE_USER
        app.dependency_overrides[get_translator] = lambda: make_translator()
        app.include_router(
            assistant.router, prefix="/api/v1/projects/{project_name}/assistant", dependencies=AUTH_DEPENDENCIES
        )
        with TestClient(app) as client:
            resp = client.post(f"{PREFIX}/sessions/send", json={"content": "hello"})
            assert resp.status_code == 504

    def test_ownership_validation_wrong_project(self, monkeypatch):
        """Accessing a session through the wrong project should return 404."""
        with _client(monkeypatch) as client:
            get_wrong = client.get("/api/v1/projects/other/assistant/sessions/session-1")
            assert get_wrong.status_code == 404

            delete_wrong = client.delete("/api/v1/projects/other/assistant/sessions/session-1")
            assert delete_wrong.status_code == 404

            interrupt_wrong = client.post("/api/v1/projects/other/assistant/sessions/session-1/interrupt")
            assert interrupt_wrong.status_code == 404

            answer_wrong = client.post(
                "/api/v1/projects/other/assistant/sessions/session-1/questions/q1/answer",
                json={"answers": {"Q": "A"}},
            )
            assert answer_wrong.status_code == 404

            patch_wrong = client.patch(
                "/api/v1/projects/other/assistant/sessions/session-1/config",
                json={"model": "m1"},
            )
            assert patch_wrong.status_code == 404

    def test_config_fields_preserve_omission_null_and_values(self, monkeypatch):
        with _client(monkeypatch) as client:
            fake = _FakeService()
            monkeypatch.setattr(assistant, "get_assistant_service", lambda: fake)
            cases: list[dict] = [
                {},
                dict.fromkeys(("connection_id", "model", "reasoning_effort", "permission_mode")),
                {
                    "connection_id": 2,
                    "model": "m",
                    "reasoning_effort": "high",
                    "permission_mode": "auto-accept-edits",
                },
            ]
            for fields in cases:
                expected = tuple(
                    (key in fields, fields.get(key))
                    for key in ("connection_id", "model", "reasoning_effort", "permission_mode")
                )
                assert client.post(f"{PREFIX}/sessions/send", json={"content": "hi", **fields}).status_code == 200
                assert fake.config_fields == expected
                fake.config_fields = None
                assert client.patch(f"{PREFIX}/sessions/session-1/config", json=fields).status_code == 200
                assert fake.config_fields == expected

    def test_patch_session_config_and_error_mapping(self, monkeypatch):
        with _client(monkeypatch) as client:
            ok = client.patch(
                f"{PREFIX}/sessions/session-1/config",
                json={"connection_id": 2, "model": "claude-opus-4-6", "reasoning_effort": "high"},
            )
            assert ok.status_code == 200
            body = ok.json()
            assert body["switch_mode"] == "hot"
            assert body["session"]["model"] == "claude-opus-4-6"
            assert body["session"]["reasoning_effort"] == "high"

            busy_fake = _FakeService()
            busy_fake.sessions["busy"] = make_session_meta(id="busy", project_name=PROJECT)
            monkeypatch.setattr(assistant, "get_assistant_service", lambda: busy_fake)

            assert client.patch(f"{PREFIX}/sessions/busy/config", json={"model": "m1"}).status_code == 409
            assert client.patch(f"{PREFIX}/sessions/session-1/config", json={"connection_id": 999}).status_code == 404
            assert (
                client.patch(f"{PREFIX}/sessions/session-1/config", json={"reasoning_effort": "ultra"}).status_code
                == 422
            )
            assert (
                client.patch(f"{PREFIX}/sessions/session-1/config", json={"reasoning_effort": "max"}).status_code == 422
            )
            assert (
                client.patch(
                    f"{PREFIX}/sessions/session-1/config", json={"permission_mode": "approval-required"}
                ).status_code
                == 422
            )
            other = client.patch(f"{PREFIX}/sessions/session-1/config", json={"model": "account-other"})
            assert other.status_code == 409
            assert "已变更" in str(other.json()["detail"])
            unverified = client.patch(f"{PREFIX}/sessions/session-1/config", json={"model": "account-unverified"})
            assert unverified.status_code == 409
            assert "暂时无法核验" in str(unverified.json()["detail"])
            locked = client.patch(f"{PREFIX}/sessions/session-1/config", json={"model": "history-locked"})
            assert locked.status_code == 409
            assert "新建会话" in str(locked.json()["detail"])
            failed = client.patch(f"{PREFIX}/sessions/session-1/config", json={"model": "boom"})
            assert failed.status_code == 502
            detail = failed.json()["detail"]
            assert detail["code"] == "agent_session_config_switch_failed"
            assert detail["message"]
            assert "switch failed" not in detail["message"]
            assert "switch failed" in detail["raw_detail"]
            assert "secret-value" not in detail["raw_detail"]
            assert (
                client.post(f"{PREFIX}/sessions/send", json={"content": "hi", "session_id": "missing-cred"}).status_code
                == 409
            )
            assert (
                client.post(f"{PREFIX}/sessions/send", json={"content": "hi", "session_id": "archived"}).status_code
                == 409
            )
            approval_ok = client.post(
                f"{PREFIX}/sessions/session-1/approvals/appr-1/respond",
                json={"decision": "allow_once"},
            )
            assert approval_ok.status_code == 200
            assert approval_ok.json()["decision"] == "allow_once"


@pytest.mark.parametrize("locale", ["zh", "en", "vi", "ru"])
def test_capability_errors_render_product_wording_not_internal_identifiers(monkeypatch, locale: str) -> None:
    fake = _FakeService()
    monkeypatch.setattr(assistant, "get_assistant_service", lambda: fake)
    app = FastAPI()
    app.dependency_overrides[get_current_user] = lambda: _FAKE_USER
    app.include_router(
        assistant.router, prefix="/api/v1/projects/{project_name}/assistant", dependencies=AUTH_DEPENDENCIES
    )
    register_error_handlers(app)
    with TestClient(app) as client:
        for capability in ("cold_resume", "native_fork", "queue_withdrawal", "interrupt", "some_future_capability"):
            resp = client.patch(
                f"{PREFIX}/sessions/session-1/config",
                json={"model": f"unsupported:{capability}"},
                headers={"Accept-Language": locale},
            )
            assert resp.status_code == 422, resp.text
            rendered = resp.json()["detail"]
            assert "codex" in rendered
            assert "_" not in rendered
            assert "{" not in rendered
