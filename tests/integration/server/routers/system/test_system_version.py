"""Version checks use the release tag even when the title is descriptive."""

import httpx2

from server.routers.system import system_config
from tests.http_capture import capture_http


async def test_version_check_uses_release_tag_for_descriptive_title(monkeypatch):
    monkeypatch.setattr(system_config, "_latest_release_cache", {})
    async with httpx2.AsyncClient() as client:
        monkeypatch.setattr(system_config, "get_http_client", lambda: client)
        with capture_http(assert_all_called=True) as http:
            http.get("https://api.github.com/repos/ArcReel/ArcReel/releases/latest").respond(
                json={"name": "ArcReel 2.0", "tag_name": "v2.0.0"}
            )
            result = await system_config.get_system_version(lambda key: key, lambda: "1.0.0")
    assert result["has_update"] is True
    assert result["latest"]["version"] == "2.0.0"
    assert result["latest"]["name"] == "ArcReel 2.0"
