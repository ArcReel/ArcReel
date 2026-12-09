"""/health 端点：返回镜像构建 commit，供部署实例确认运行版本。"""

import pytest
from fastapi.testclient import TestClient

from server.app import app


@pytest.mark.parametrize(
    ("env_val", "expected_commit"),
    [
        ("3f2c1a9e8b7d6c5f4e3d2c1b0a9f8e7d6c5b4a39", "3f2c1a9e8b7d6c5f4e3d2c1b0a9f8e7d6c5b4a39"),
        (None, None),
        ("", None),
    ],
)
def test_health_reports_build_commit(monkeypatch: pytest.MonkeyPatch, env_val: str | None, expected_commit: str | None):
    if env_val is None:
        monkeypatch.delenv("ARCREEL_BUILD_COMMIT", raising=False)
    else:
        monkeypatch.setenv("ARCREEL_BUILD_COMMIT", env_val)

    resp = TestClient(app).get("/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "message": "视频项目管理 WebUI 运行正常", "commit": expected_commit}
