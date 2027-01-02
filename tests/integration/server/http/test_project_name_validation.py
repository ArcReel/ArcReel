"""按项目名寻址的路由统一校验项目名：非法名一律 400，合法但不存在的项目维持 404。

路由从应用路由表枚举，新增的项目路由自动纳入断言。
"""

import re

import httpx2
import pytest
from fastapi.routing import iter_route_contexts

from lib.i18n.zh import errors as zh_errors
from server.app import app
from server.http.auth import CurrentUserInfo, get_current_user

_INVALID_NAME = "bad_name"
_PATH_PARAM = re.compile(r"\{[^}]+\}")


def _addresses_a_project(path: str) -> bool:
    return "{project_name}" in path or "/projects/{name}/" in f"{path}/"


def _project_routes() -> list[tuple[str, str]]:
    routes = []
    for route in iter_route_contexts(app.routes):
        path = route.path
        if not path or not route.methods or not _addresses_a_project(path):
            continue
        routes.extend((method, path) for method in sorted(route.methods))
    return routes


@pytest.fixture
async def app_client(tmp_path, monkeypatch, bound_db_factory):
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(tmp_path))
    monkeypatch.setitem(
        app.dependency_overrides, get_current_user, lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    )
    transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx2.AsyncClient(transport=transport, base_url="http://test", follow_redirects=True) as client:
        yield client


async def test_invalid_project_name_is_rejected_with_400(app_client):
    # 这些请求应全部在进入处理函数前被拒绝。串行遍历，避免重复建库和启动客户端线程。
    routes = _project_routes()
    assert len(routes) > 20, "项目路由枚举异常"
    assert any("{project_name}" in path for _, path in routes)
    assert any("/projects/{name}" in path for _, path in routes)
    expected = zh_errors.MESSAGES["invalid_project_name"].format(name=_INVALID_NAME)
    failures = []
    for method, path in routes:
        project_param = "{project_name}" if "{project_name}" in path else "{name}"
        url = _PATH_PARAM.sub("x1", path.replace(project_param, _INVALID_NAME))
        response = await app_client.request(method, url, json={})
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code != 400 or not isinstance(payload, dict) or payload.get("detail") != expected:
            failures.append(f"{method} {path} -> {response.status_code} {response.text[:200]}")
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("method", ["GET", "DELETE"])
async def test_missing_project_with_valid_name_stays_404(app_client, method):
    response = await app_client.request(method, "/api/v1/projects/missing-project")
    assert response.status_code == 404
    assert response.json()["detail"] == zh_errors.MESSAGES["project_not_found"].format(name="missing-project")
