"""认证覆盖测试。

从 ``app.openapi()`` 枚举全部 API 操作，逐个发未认证请求实证 401——认证要求声明在
``server/app.py`` 的 router 注册区块，漏挂一行整个 router 就会裸奔，这里是发现它的地方。

豁免清单里的端点会跳过上述遍历，所以每一条都另有正面断言证明它并非不设防：
公开端点断言匿名可达，自带认证端点断言匿名请求仍被拒。
"""

import os
import re
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import server.http.auth as auth_module

pytestmark = pytest.mark.usefixtures("bound_db_factory")

PUBLIC_OPERATIONS = frozenset(
    {
        "GET /health",
        "GET /api/v1/auth/status",
        "POST /api/v1/auth/token",
        "GET /api/v1/files/{project_name}/{path}",
        "GET /api/v1/global-assets/{asset_type}/{filename}",
        "GET /api/v1/global-materials/{media_subdir}/{filename}",
    }
)

SELF_AUTH_OPERATIONS = frozenset(
    {
        "GET /api/v1/projects/{name}/export",
        "GET /api/v1/projects/{project_name}/edit-timelines/{timeline_id}/final-cut/download",
        "GET /api/v1/projects/{project_name}/edit-timelines/{timeline_id}/jianying-draft/download",
        "GET /api/v1/projects/{project_name}/edit-timelines/{timeline_id}/storyboards/{kind}/download",
    }
)

EXEMPT_OPERATIONS = PUBLIC_OPERATIONS | SELF_AUTH_OPERATIONS

SSE_PATHS = (
    "/api/v1/projects/demo/assistant/sessions/s1/entries/stream",
    "/api/v1/projects/demo/assistant/sessions/s1/stream",
    "/api/v1/projects/demo/events/stream",
    "/api/v1/events/stream",
)

# 验证「放行」的探针端点：受保护，且处理函数只读进程内常量。换端点时要保持这个性质——
# 依赖数据库等 lifespan 建立的状态，会让这两个用例在干净环境里以 500 失败，掩盖认证结论。
_PROBE_ENDPOINT = "/api/v1/custom-providers/endpoints"

_HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
_PARAM_RE = re.compile(r"\{([^}]+)\}")
_PARAM_PLACEHOLDERS = {"path": "x/y.png"}


# module 级：整个文件共用一套认证环境；私有缓存在进出时清空，不污染其它测试模块。
@pytest.fixture(scope="module", autouse=True)
def auth_env():
    with (
        auth_module.bind_auth_runtime(),
        patch.dict(
            os.environ,
            {
                "AUTH_ENABLED": "true",
                "AUTH_USERNAME": "testuser",
                "AUTH_PASSWORD": "testpass",
                "AUTH_TOKEN_SECRET": "test-auth-coverage-secret-key-at-least-32-bytes",
            },
        ),
    ):
        yield


@pytest.fixture(scope="module")
def auth_coverage_client():
    from server.app import app

    # 不进 lifespan（不用 with）：认证依赖只读环境变量与 JWT，路由和 openapi 在 import 时即就绪。
    # 跑 lifespan 会把 DB 迁移、worker 启动、沙箱探测一并拖进来，与本文件要验证的东西无关，
    # 还会让测试结果取决于 host 能否创建非特权 user namespace。
    return TestClient(app, raise_server_exceptions=False)


def _fill(path: str) -> str:
    return _PARAM_RE.sub(lambda m: _PARAM_PLACEHOLDERS.get(m.group(1), "1"), path)


def _all_operations() -> list[str]:
    """全部 API 操作，形如 ``"GET /api/v1/providers"``。

    走公开的 ``app.openapi()`` 而非路由对象——``include_router`` 挂的是惰性包装，
    展开它要碰 FastAPI 内部表示。代价是 ``include_in_schema=False`` 的端点不在覆盖内。
    """
    from server.app import app

    spec = app.openapi()
    return [f"{m.upper()} {path}" for path, ops in spec["paths"].items() for m in ops if m in _HTTP_METHODS]


def test_every_protected_endpoint_rejects_anonymous(auth_coverage_client):
    """豁免清单之外的操作，无 token 请求一律 401。"""
    operations = _all_operations()
    assert len(operations) > 100, "枚举结果异常，覆盖断言会变成空跑"

    unprotected = []
    for op in operations:
        if op in EXEMPT_OPERATIONS:
            continue
        method, path = op.split(" ", 1)
        resp = auth_coverage_client.request(method, _fill(path), json={})
        if resp.status_code != 401:
            unprotected.append(f"{op} -> {resp.status_code}")

    assert not unprotected, "以下端点未被认证保护：\n" + "\n".join(sorted(unprotected))


def test_exempt_operations_are_registered():
    """豁免清单不含已改名或删除的端点——过期条目会让人误以为某处仍有意开放。"""
    stale = EXEMPT_OPERATIONS - set(_all_operations())
    assert not stale, f"豁免清单引用了不存在的操作：{sorted(stale)}"


def test_public_endpoints_stay_reachable(auth_coverage_client):
    """公开端点不被 router 级依赖误伤。"""
    assert auth_coverage_client.get("/health").status_code == 200
    assert auth_coverage_client.get("/api/v1/auth/status").status_code == 200
    assert (
        auth_coverage_client.post(
            "/api/v1/auth/token",
            data={"username": "testuser", "password": "testpass"},
        ).status_code
        == 200
    )
    assert auth_coverage_client.get("/api/v1/files/demo/x.png").status_code != 401
    assert auth_coverage_client.get("/api/v1/global-assets/characters/x.png").status_code != 401
    assert auth_coverage_client.get("/api/v1/global-materials/images/x.png").status_code != 401


def _login_token(client: TestClient) -> str:
    return client.post(
        "/api/v1/auth/token",
        data={"username": "testuser", "password": "testpass"},
    ).json()["access_token"]


@pytest.mark.parametrize("path", SSE_PATHS)
def test_sse_endpoints_reject_query_token(auth_coverage_client, path):
    """长效会话 JWT 不得经 ?token= 订阅事件流：即便 JWT 有效也须 401。"""
    token = _login_token(auth_coverage_client)
    response = auth_coverage_client.get(path, params={"token": token})
    assert response.status_code == 401


@pytest.mark.parametrize("path", SSE_PATHS)
def test_sse_endpoints_accept_bearer_token(auth_coverage_client, path):
    """带 Bearer JWT 时 router 级依赖放行。

    放行后的状态由端点自身决定（会话不存在、接口已下线，或项目事件服务未随 lifespan
    建立），这里只断言认证层没有拒绝。
    """
    token = _login_token(auth_coverage_client)
    with auth_coverage_client.stream("GET", path, headers={"Authorization": f"Bearer {token}"}) as response:
        assert response.status_code != 401


@pytest.mark.parametrize("path", SSE_PATHS)
def test_sse_endpoints_accept_api_key(auth_coverage_client, path):
    """带 ``arc-`` API Key 时 router 级依赖放行。"""
    key = "arc-auth-coverage-key"
    key_hash = auth_module.hash_api_key(key)
    auth_module._set_api_key_cache(key_hash, {"sub": "apikey:coverage", "via": "apikey"})
    try:
        with auth_coverage_client.stream("GET", path, headers={"Authorization": f"Bearer {key}"}) as response:
            assert response.status_code != 401
    finally:
        auth_module.invalidate_api_key_cache(key_hash)


@pytest.mark.parametrize("path", SSE_PATHS)
def test_sse_endpoints_allow_anonymous_when_auth_disabled(auth_coverage_client, path):
    """AUTH_ENABLED=false 时 SSE 与其它受保护端点一致，匿名请求也放行。"""
    with patch.dict(os.environ, {"AUTH_ENABLED": "false"}), auth_coverage_client.stream("GET", path) as response:
        assert response.status_code != 401


def test_trial_artifact_rejects_query_token(auth_coverage_client):
    """试跑产物不应让可复用的会话凭据出现在 URL 里。"""
    token = auth_coverage_client.post(
        "/api/v1/auth/token",
        data={"username": "testuser", "password": "testpass"},
    ).json()["access_token"]
    response = auth_coverage_client.get(
        "/api/v1/custom-endpoints/trial-runs/missing/artifact",
        params={"token": token},
    )
    assert response.status_code == 401


def test_trial_artifact_accepts_bearer_token(auth_coverage_client):
    token = auth_coverage_client.post(
        "/api/v1/auth/token",
        data={"username": "testuser", "password": "testpass"},
    ).json()["access_token"]
    response = auth_coverage_client.get(
        "/api/v1/custom-endpoints/trial-runs/missing/artifact",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/projects/demo/export?download_token=not-a-valid-token",
        "/api/v1/projects/demo/edit-timelines/tl-00000000/storyboards/pdf/download?download_token=invalid&version=1",
        "/api/v1/projects/demo/edit-timelines/tl-00000000/final-cut/download"
        "?download_token=invalid&version=1&narration=without_narration&subtitles=no_subtitles",
        "/api/v1/projects/demo/edit-timelines/tl-00000000/jianying-draft/download"
        "?download_token=not-a-valid-token&draft_path=/tmp/d",
    ],
)
def test_export_endpoints_reject_forged_token(auth_coverage_client, path):
    """导出走短时效下载 token，伪造的必须被 verify_download_token 拒绝。"""
    assert auth_coverage_client.get(path).status_code in (401, 403)


def test_authenticated_request_passes(auth_coverage_client):
    """带合法 token 时 router 级依赖放行。"""
    token = auth_coverage_client.post(
        "/api/v1/auth/token",
        data={"username": "testuser", "password": "testpass"},
    ).json()["access_token"]
    assert auth_coverage_client.get(_PROBE_ENDPOINT, headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_auth_disabled_bypasses_enforcement(auth_coverage_client):
    """AUTH_ENABLED=false 时不拦截，保持本地无认证部署可用。"""
    with patch.dict(os.environ, {"AUTH_ENABLED": "false"}):
        assert auth_coverage_client.get(_PROBE_ENDPOINT).status_code == 200


def test_download_token_rejected_as_bearer(auth_coverage_client):
    """带 purpose 声明的下载 token 不作为会话凭据：受保护端点以 Bearer 携带时 401。"""
    token = auth_module.create_download_token("testuser", "demo")
    response = auth_coverage_client.get(_PROBE_ENDPOINT, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_export_endpoint_accepts_download_token(auth_coverage_client):
    """下载端点自带校验仍接受同一 token：认证层放行，后续状态由端点自身决定。"""
    token = auth_module.create_download_token("testuser", "demo")
    response = auth_coverage_client.get("/api/v1/projects/demo/export", params={"download_token": token})
    assert response.status_code not in (401, 403)


def test_versioned_downloads_require_file_authorization(auth_coverage_client):
    base = "/api/v1/projects/demo/edit-timelines/tl-00000000"
    token = auth_module.create_download_token("testuser", "demo")
    for path, options in (
        ("storyboards/images", {"revision": 1}),
        ("final-cut", {"narration": "without_narration", "subtitles": "no_subtitles"}),
        ("jianying-draft", {"narration": "without_narration", "draft_path": "/Drafts"}),
    ):
        response = auth_coverage_client.get(
            f"{base}/{path}/download", params={"download_token": token, "version": 1, **options}
        )
        assert response.status_code in (401, 403), path


def test_render_grant_is_only_for_the_selected_file(auth_coverage_client):
    client = auth_coverage_client
    base = "/api/v1/projects/demo/edit-timelines/tl-00000000"
    options = {"version": 1, "narration": "without_narration", "subtitles": "no_subtitles"}
    grant = client.post(
        f"{base}/download/token",
        headers={"Authorization": f"Bearer {_login_token(client)}"},
        json={"kind": "final_cut", **options},
    )
    assert grant.status_code == 200
    token = grant.json()["download_token"]
    assert client.get(_PROBE_ENDPOINT, headers={"Authorization": f"Bearer {token}"}).status_code == 401
    for path, query in (
        ("/api/v1/projects/demo/export", {"scope": "full"}),
        (f"{base}/jianying-draft/download", {"draft_path": "/Drafts"}),
        (f"{base}/storyboards/pdf/download", {"version": 1}),
        (f"{base}/final-cut/download", {**options, "version": 2}),
        (f"{base}/final-cut/download", {**options, "subtitles": "burned_subtitles"}),
        (f"{base}/final-cut/download", {**options, "narration": "with_narration"}),
        (f"{base.replace('demo', 'other')}/final-cut/download", options),
        (f"{base.replace('00000000', '00000001')}/final-cut/download", options),
    ):
        result = client.get(path, params={"download_token": token, **query})
        assert result.status_code == 403, path
