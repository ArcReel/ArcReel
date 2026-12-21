"""projects 路由的领域错误映射与非 500 响应脱敏契约。"""

import pytest

from lib.project.project_manager import ProjectManager
from server.routers.projects import projects
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    override,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _raising_service(sentinel: str):
    class _Raising:
        def __getattr__(self, _name):
            def _call(*_a, **_k):
                raise RuntimeError(sentinel)

            return _call

    return _Raising()


class TestProjectDomainErrorMapping:
    def test_import_project_archive_unexpected_error_maps_to_500(self, tmp_path, monkeypatch):
        sentinel = "LEAKED_SECRET_import_archive"
        client = build_projects_client(monkeypatch, ProjectManager(tmp_path))
        override(client, projects.get_archive_service, lambda: _raising_service(sentinel))
        with client:
            resp = client.post(
                "/api/v1/projects/import",
                files={"file": ("demo.zip", b"PK\x03\x04not-a-real-zip", "application/zip")},
            )
            assert resp.status_code == 500
            assert sentinel not in resp.text
