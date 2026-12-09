"""Tests for projects_agent_profile."""

import pytest

from lib.i18n.zh import errors as zh_errors
from lib.project.project_manager import ProjectManager
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestProjectsRouter:
    def test_agent_profile_status_and_explicit_reset(self, tmp_path, monkeypatch):
        pm = ProjectManager(tmp_path)
        project_dir = create_real_project(pm, "ready")
        claude_md = project_dir / "CLAUDE.md"
        original_text = claude_md.read_text(encoding="utf-8")
        claude_md.write_text(original_text + "\n<!-- user customization -->\n", encoding="utf-8")

        client = build_projects_client(monkeypatch, pm)
        with client:
            status = client.get("/api/v1/projects/ready/agent-profile")
            assert status.status_code == 200
            body = status.json()
            assert body["customized"] is True
            assert "CLAUDE.md" in body["customized_files"]

            reset = client.post("/api/v1/projects/ready/agent-profile/reset")
            assert reset.status_code == 200
            assert reset.json() == {"customized": False, "customized_files": []}
            assert claude_md.read_text(encoding="utf-8") == original_text

    def test_agent_profile_endpoints_reject_invalid_project_name(self, tmp_path, monkeypatch):
        client = build_projects_client(monkeypatch, ProjectManager(tmp_path))
        with client:
            status = client.get("/api/v1/projects/bad_name/agent-profile")
            reset = client.post("/api/v1/projects/bad_name/agent-profile/reset")

        assert status.status_code == 400
        assert status.json()["detail"] == zh_errors.MESSAGES["invalid_project_name"].format(name="bad_name")
        assert reset.status_code == 400
        assert reset.json()["detail"] == zh_errors.MESSAGES["invalid_project_name"].format(name="bad_name")
