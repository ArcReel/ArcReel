"""公开契约行为测试：Agent 安装指引、OpenAPI 可写字段与枚举语义。"""

import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

from lib import PROJECT_ROOT
from lib.agent.profile_manifest import ContentMode
from lib.episode.source_kinds import SourceKind


class TestAgentInstallationGuide:
    """验证公开指引只承载外部 Agent 的安装与接线步骤。"""

    @pytest.fixture(autouse=True)
    def _load_template(self):
        path = PROJECT_ROOT / "public" / "agent-installation-guide.md"
        self.guide = path.read_text(encoding="utf-8")

    def test_covers_installation_and_connection(self):
        assert "arc-" in self.guide
        assert "npx skills add ArcReel/skills" in self.guide
        assert "setup-arcreel-skills" in self.guide
        assert "video-workflow" in self.guide
        assert "{{BASE_URL}}/mcp" in self.guide
        assert "工作区的本地配置惯例" in self.guide

    def test_excludes_rest_workflow_reference(self):
        assert "/api/v1/" not in self.guide
        assert "curl " not in self.guide
        assert "agent/chat" not in self.guide


def _installation_guide_app() -> FastAPI:
    """把真实的安装指引处理函数挂到 mini app 上，避免测试复制实现。"""
    from server.app import serve_agent_installation_guide

    app = FastAPI()
    app.add_api_route("/agent-installation-guide.md", serve_agent_installation_guide, methods=["GET"])
    return app


class TestAgentInstallationGuideEndpoint:
    """验证安装指引端点的响应语义。"""

    def test_returns_text_not_json(self):
        client = TestClient(_installation_guide_app())
        with client:
            resp = client.get("/agent-installation-guide.md")
        assert resp.status_code == 200
        ct = resp.headers["content-type"]
        assert "text/markdown" in ct
        assert "application/json" not in ct

    def test_base_url_substitution(self):
        client = TestClient(_installation_guide_app())
        with client:
            resp = client.get("/agent-installation-guide.md")
        body = resp.text
        assert "{{BASE_URL}}" not in body
        assert "http://testserver" in body

    def test_legacy_endpoints_are_not_registered(self):
        from server.app import app

        paths = {route.path for route in iter_route_contexts(app.routes)}
        assert "/api/v1/projects" in paths
        assert "/skill.md" not in paths
        assert "/api/v1/agent/chat" not in paths


class TestUpdateProjectWritableFields:
    """验证 UpdateProjectRequest 不暴露服务端必然拒绝的字段。"""

    def test_server_controlled_fields_excluded_from_update_model(self):
        from server.routers.projects.projects import UpdateProjectRequest

        assert {"content_mode", "source_kind", "image_backend"}.isdisjoint(UpdateProjectRequest.model_fields)


class TestEnumSemantics:
    """验证枚举类型的取值集合与 GLOSSARY.md 一致。"""

    def test_mode_and_source_kind_values(self):
        from typing import get_args

        assert set(get_args(ContentMode)) == {"drama", "narration", "ad"}
        assert set(get_args(SourceKind)) == {"novel", "screenplay"}

    @pytest.mark.parametrize(
        ("generation_mode", "valid"),
        [("storyboard", True), ("reference_video", True), ("grid", False)],
    )
    def test_generation_mode_create_validation(self, generation_mode: str, valid: bool):
        from pydantic import ValidationError

        from server.routers.projects.projects import CreateProjectRequest

        if valid:
            assert (
                CreateProjectRequest(name="x", title="X", generation_mode=generation_mode).generation_mode
                == generation_mode
            )
        else:
            with pytest.raises(ValidationError):
                CreateProjectRequest(name="x", title="X", generation_mode=generation_mode)
