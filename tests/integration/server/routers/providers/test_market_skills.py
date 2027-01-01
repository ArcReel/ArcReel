import base64
import io
import json
import zipfile

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from arcreel_market_core.market.skill import build_skill_entry
from lib.agent.skill_files import MAX_BYTES, read_folder
from lib.db.models.market_source import MarketSource
from lib.market.entries import MarketEntryService, get_market_entry_service
from lib.market.official_service import OfficialServiceGateway, get_official_service_gateway
from lib.market.sources import seed_official_source
from lib.project.project_manager import ProjectManager
from server.http.error_handlers import register_error_handlers
from server.routers.agent import skills
from server.routers.providers import _market_installations, market, market_submissions
from server.routers.system.system_config import get_app_version_reader
from server.services.project.project_archive import ProjectArchiveService
from tests.http_capture import capture_http, only_request, request_json

SOURCE = "https://market.test/"
OFFICIAL = "https://official.test/api/v1/market/"
ENTRY = "/market/sources/1/entries/dialogue"
SHARE = "/market/submissions/skills"
TEXT = "---\nname: dialogue\ndescription: Dialogue coach\nicon: mic\nversion: 1.0.0\n---\nWrite dialogue."
SCRIPT = b"print(42)"


@pytest.fixture
async def published(bound_db_factory):
    async with bound_db_factory() as session:
        await seed_official_source(session, address=SOURCE + "arcreel-market.json")

    async def publish(text):
        entry = build_skill_entry("dialogue", {"SKILL.md": text.encode(), "scripts/check.py": SCRIPT})
        async with bound_db_factory() as session:
            source = await session.get(MarketSource, 1)
            assert source
            source.cached_index = {"schema_version": "1.1.0", "name": "Market", "entries": [entry]}
            await session.commit()

    await publish(TEXT)
    return publish


@pytest.fixture
def instance(tmp_path, monkeypatch, bound_db_factory, published):
    monkeypatch.setenv("ARCREEL_TELEMETRY_FORCE", "1")
    monkeypatch.delenv("ARCREEL_PROFILE_DIR")
    pm = ProjectManager(tmp_path)
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "", "narration")
    monkeypatch.setattr(skills, "get_project_manager", lambda: pm)
    monkeypatch.setattr(_market_installations, "get_project_manager", lambda: pm)
    app = FastAPI()
    for router in (
        market.router,
        market_submissions.router,
        skills.router,
        skills.project_router,
    ):
        app.include_router(router)
    register_error_handlers(app)
    network = httpx2.AsyncClient()
    gateway = OfficialServiceGateway(bound_db_factory, base_url="https://official.test", http_client=lambda: network)
    app.dependency_overrides[get_market_entry_service] = lambda: MarketEntryService(
        bound_db_factory, http_client=lambda: network
    )
    app.dependency_overrides[get_official_service_gateway] = lambda: gateway
    app.dependency_overrides[get_app_version_reader] = lambda: lambda: "1.0.0"
    with TestClient(app) as client:
        assert client.portal
        try:
            yield client, pm, client.portal.call
        finally:
            client.portal.call(network.aclose)


def test_verified_upgrade_project_round_trip_and_telemetry(instance, published, tmp_path, monkeypatch):
    client, pm, call = instance

    def status(project="demo"):
        [entry] = client.get("/market/entries", params={"type": "skill", "project": project}).json()["entries"]
        return entry["installation"]

    with capture_http(assert_all_called=True) as remote:
        markdown = remote.get(SOURCE + "skills/dialogue/SKILL.md").respond(text=TEXT)
        script = remote.get(SOURCE + "skills/dialogue/scripts/check.py").respond(content=b"changed")
        assert client.get(ENTRY + "/skill").status_code == 502
        script.respond(content=SCRIPT)
        preview = client.get(ENTRY + "/skill").json()
        assert preview["icon"] == "mic"
        assert preview["content"] == TEXT
        assert preview["has_scripts"]
        assert preview["files"][1]["content"] == SCRIPT.decode()
        assert not preview["installed_anywhere"]
        assert status() is None
        report = remote.post(OFFICIAL + "installs").respond(204)
        body = {"digest": preview["digest"], "project": "demo"}
        assert client.post(ENTRY + "/skill", json={**body, "digest": "0" * 64}).status_code == 409
        assert client.post(ENTRY + "/skill", json=body).is_success
        assert request_json(only_request(report)) == {
            "source": "url:" + SOURCE + "arcreel-market.json",
            "type": "skill",
            "slug": "dialogue",
            "version": "1.0.0",
            "app_version": "1.0.0",
        }
        assert status() == {"installed_version": "1.0.0", "state": "current", "modified": False}
        detail = client.get(ENTRY).json()["entry"]
        assert detail["installation"] is None
        assert detail["installed_project"]
        assert detail["installed_anywhere"]
        assert not detail["installed_global"]
        assert detail["user_invocable"]
        assert detail["icon_name"] == "mic"
        assert detail["has_scripts"]
        project = pm.get_project_path("demo")
        root = project / ".arcreel/skills"
        record = json.loads((root / "skills-lock.json").read_bytes())["skills"]["dialogue"]
        assert record["sourceType"] == "market"
        assert record["slug"] == "dialogue"
        assert record["source"] == "url:" + SOURCE + "arcreel-market.json"
        assert record["skillVersion"] == "1.0.0"
        assert record["ownHash"] == record["computedHash"] == preview["digest"]
        local = root / "dialogue/SKILL.md"
        local.write_text(TEXT + " edited")
        assert status()["modified"]
        updated = TEXT.replace("1.0.0", "1.1.0")
        call(published, updated)
        markdown.respond(text=updated)
        assert status() == {"state": "update_available", "modified": True, "installed_version": "1.0.0"}
        archive = ProjectArchiveService(pm)
        path, _ = archive.export_project("demo")
        other = ProjectManager(tmp_path / "destination" / "projects")
        imported = ProjectArchiveService(other).import_project_archive(path, uploaded_filename="demo.zip")
        expected = status()
        with monkeypatch.context() as destination:
            destination.setattr(_market_installations, "get_project_manager", lambda: other)
            assert status(imported.project_name) == expected
        assert client.post(ENTRY + "/skill", json=body).status_code == 409
        body["digest"] = client.get(ENTRY + "/skill").json()["digest"]
        assert client.post(ENTRY + "/skill", json=body).status_code == 409
        assert local.read_text() == TEXT + " edited"
        assert client.post(ENTRY + "/skill", json={**body, "confirm_overwrite": True}).is_success
        assert local.read_text() == updated
        assert any(file.read_text() == TEXT + " edited" for file in (project / ".arcreel/trash").rglob("SKILL.md"))
        assert status() == {"state": "current", "modified": False, "installed_version": "1.1.0"}
        assert report.call_count == 1
        pm.create_project("second")
        pm.create_project_metadata("second", "Second", "", "narration")
        assert client.post(ENTRY + "/skill", json={**body, "project": "second"}).is_success
        assert report.call_count == 1
        assert client.post(ENTRY + "/skill", json={"digest": body["digest"]}).is_success
        assert report.call_count == 1
        assert client.patch("/market/sources/1", json={"is_enabled": False}).is_success
        managed = client.get("/agent/skills").json()["skills"]
        assert next(s for s in managed if s["name"] == "dialogue")["market_state"] == "unavailable"


@pytest.mark.parametrize("missing_manifest", [False, True])
def test_market_installation_requires_safe_skill_manifest(instance, missing_manifest):
    client, pm, _ = instance
    root = pm.get_project_path("demo") / ".arcreel/skills"
    root.mkdir(parents=True, exist_ok=True)
    (root / "dialogue").mkdir()
    (root / "dialogue/script.py").write_bytes(SCRIPT)
    if not missing_manifest:
        (root / "dialogue/SKILL.md").write_text(TEXT)
        (root / "broken").symlink_to(root / "dialogue", target_is_directory=True)
    records = {
        slug: {"source": "url:" + SOURCE + "arcreel-market.json", "sourceType": "market", "slug": slug}
        for slug in (["dialogue"] if missing_manifest else ["broken", "dialogue"])
    }
    (root / "skills-lock.json").write_text(json.dumps({"version": 2, "skills": records}))

    assert client.get(ENTRY).json()["entry"]["installed_anywhere"] is not missing_manifest
    [item] = client.get("/market/entries?type=skill&project=demo").json()["entries"]
    assert (item["installation"] is None) is missing_manifest


def test_ratings_follow_official_service_instance(instance):
    client, _, _ = instance
    with capture_http(assert_all_called=True) as remote:
        remote.get(SOURCE + "skills/dialogue/SKILL.md").respond(text=TEXT)
        remote.get(SOURCE + "skills/dialogue/scripts/check.py").respond(content=SCRIPT)
        report = remote.post(OFFICIAL + "installs").respond(204)
        preview = client.get(ENTRY + "/skill").json()
        assert client.post(ENTRY + "/skill", json={"digest": preview["digest"], "project": "demo"}).is_success
        rating = remote.put(OFFICIAL + "ratings").respond(204)
        assert client.put(ENTRY + "/rating", json={"stars": 5}).is_success
        assert request_json(only_request(rating))["type"] == "skill"
        assert client.put(ENTRY + "/rating", json={"stars": 4, "project": "demo"}).is_success
        aggregates = remote.post(OFFICIAL + "aggregates").respond(
            json={
                "items": [
                    {
                        "source": "url:" + SOURCE + "arcreel-market.json",
                        "type": "skill",
                        "slug": "dialogue",
                        "installs": 10,
                        "rating_count": 1,
                        "rating_average": None,
                    }
                ]
            }
        )
        [stats] = client.get("/market/entries/aggregates?type=skill").json()["items"]
        assert stats["my_rating"] == 4
        assert "X-ArcReel-Instance" not in only_request(aggregates).headers
        assert stats["rating_count"] == 1

        assert report.call_count == 1

        rating.mock(
            side_effect=[
                httpx2.Response(409, json={"code": "not_installed", "params": {}}),
                httpx2.Response(204),
            ]
        )
        assert client.put(ENTRY + "/rating", json={"stars": 3}).status_code == 204
        first, install, retry = [call.request for call in remote.calls[-3:]]
        assert [request.method for request in (first, install, retry)] == ["PUT", "POST", "PUT"]
        assert report.call_count == 2
        instance_id = install.headers["X-ArcReel-Instance"]
        assert instance_id == report.calls[0].request.headers["X-ArcReel-Instance"]
        assert first.headers["X-ArcReel-Instance"] == retry.headers["X-ArcReel-Instance"] == instance_id
        assert request_json(first) == request_json(retry)
        assert request_json(install) == request_json(report.calls[0].request)

        [stats] = client.get("/market/entries/aggregates?type=skill").json()["items"]
        assert stats["my_rating"] == 3

        error = {"code": "unknown_refusal", "params": {"key": "x", "status_code": 500, "self": "y"}}
        rating.respond(429, json=error)
        response = client.put(ENTRY + "/rating", json={"stars": 2})
        assert response.status_code == 429
        assert response.json()["diagnostic"]["official_service"] == error


@pytest.mark.parametrize("project", [None, "demo"])
@pytest.mark.parametrize("metadata", ["", "metadata: null\n"])
def test_local_preflight_export_and_submission(instance, project, metadata):
    client, pm, _ = instance
    path = "/projects/demo/agent-skills" if project else "/agent/skills"
    root = pm.get_project_path("demo") / ".arcreel/skills" if project else pm.layout.global_skills_dir
    draft = {"name": "dialogue", "project": project, "title": "Writer", "description": "Coach", "author": "Alex"}
    content = TEXT.replace("version: 1.0.0\n", metadata) + "\nUse basic storytelling exercises.\napi_key = ${API_KEY}"
    assert client.post(
        path, json={"action": "install", "content": content, "scope": "project" if project else "global"}
    ).is_success
    file = root / "dialogue/SKILL.md"
    check = client.post(SHARE + "/check", json=draft).json()
    assert check["diagnostics"] == []
    checked = {**draft, "digest": check["digest"]}
    response = client.post(SHARE + "/export", json=checked)
    normalized = zipfile.ZipFile(io.BytesIO(response.content)).read("skills/dialogue/SKILL.md")
    assert all(
        field in normalized for field in (b"title: Writer", b"description: Coach", b"version: 1.0.0", b"author: Alex")
    )
    assert file.read_text() == content
    with capture_http(assert_all_called=True) as remote:
        submission = remote.post(OFFICIAL + "submissions").respond(
            json={
                "type": "skill",
                "slug": "dialogue",
                "token": "token",
                "status": "open",
                "pr_url": "https://example.org/pr",
            }
        )
        assert client.post(SHARE, json=checked).json()["pr_url"] == "https://example.org/pr"
        payload = request_json(only_request(submission))
        assert payload["type"] == "skill"
        assert base64.b64decode(payload["files"]["SKILL.md"]) == normalized
        remote.get(OFFICIAL + "submissions/token").respond(
            json={
                "type": "skill",
                "slug": "dialogue",
                "token": "token",
                "status": "merged",
                "pr_url": "https://example.org/pr",
            }
        )
        [row] = client.get("/market/submissions").json()["submissions"]
        assert row["entry_type"] == "skill"
        assert row["title"] == "Writer"
        assert row["project_name"] == project
        assert row["status"] == "merged"
        file.write_text(TEXT + " changed")
        assert client.post(SHARE, json=checked).status_code == 409
        for text, code in (
            ("invalid", "skill_frontmatter"),
            (TEXT + "\nAPI_KEY=sk-proj-literalvalue123456", "skill_secret"),
            (TEXT + "\nhttps://user:literal-value@example.org", "skill_secret"),
            (TEXT + "\nAuthorization: Basic dXNlcjpwYXNzd29yZA==", "skill_secret"),
            (TEXT + "\nAuthorization: Bearer eyJhbGciOi...", "skill_secret"),
        ):
            file.write_text(text)
            [issue] = client.post(SHARE + "/check", json=draft).json()["diagnostics"]
            assert issue["code"] == "val_market_" + code
            assert "literalvalue123456" not in issue["message"]
            assert "literal-value" not in str(issue)
            for action in ("", "/export"):
                assert client.post(SHARE + action, json=checked).status_code == 422
        assert submission.call_count == 1


def test_forked_builtin_endpoint_skill_exports(instance):
    client, _, _ = instance
    assert client.post(
        "/agent/skills",
        json={
            "action": "fork",
            "scope": "builtin",
            "name": "adapt-custom-endpoint",
            "new_name": "custom-endpoint-remix",
        },
    ).is_success
    check = client.post(
        SHARE + "/check",
        json={"name": "custom-endpoint-remix", "description": "Endpoint helper", "author": "Alex"},
    ).json()
    assert check["diagnostics"] == []
    assert client.get("/agent/skills/global/custom-endpoint-remix/export").is_success


@pytest.mark.parametrize("invalid_entry", ["symlink", "oversized"])
def test_invalid_installed_skill_does_not_break_browse(instance, invalid_entry):
    client, pm, _ = instance
    with capture_http(assert_all_called=True) as remote:
        remote.get(SOURCE + "skills/dialogue/SKILL.md").respond(text=TEXT)
        remote.get(SOURCE + "skills/dialogue/scripts/check.py").respond(content=SCRIPT)
        remote.post(OFFICIAL + "installs").respond(204)
        preview = client.get(ENTRY + "/skill").json()
        assert client.post(ENTRY + "/skill", json={"digest": preview["digest"]}).is_success
    folder = pm.layout.global_skills_dir / "dialogue"
    if invalid_entry == "symlink":
        (folder / "bad-link").symlink_to(pm.layout.global_skills_dir)
    else:
        with (folder / "large.bin").open("wb") as stream:
            stream.truncate(MAX_BYTES + 1)
    reason = "Skill links are not allowed" if invalid_entry == "symlink" else "Invalid skill size"
    with pytest.raises(ValueError, match=reason):
        read_folder(folder)
    entries = client.get("/market/entries?type=skill")
    assert entries.is_success
    [item] = entries.json()["entries"]
    assert item["installation"]["modified"] is True


def test_submission_capabilities_respect_switch_and_local_maxima(instance, bound_db_factory):
    client, *_ = instance
    path = "/market/submissions/capabilities"
    with capture_http(assert_all_called=True) as remote:
        probe = remote.get(OFFICIAL + "submissions/capabilities").respond(
            json={"supported_types": ["skill"], "limits": {"skill": {"max_files": 12, "max_total_bytes": 9999999}}}
        )
        assert client.get(path).json() == {
            "supported_types": ["skill"],
            "limits": {"skill": {"max_files": 12, "max_total_bytes": 3145728}},
        }
        for limits in ({}, {"skill": {"max_files": True, "max_total_bytes": -1}}):
            probe.respond(json={"supported_types": ["skill"], "limits": limits})
            assert client.get(path).json()["limits"]["skill"] == {"max_files": 64, "max_total_bytes": 3145728}
        probe.respond(404)
        assert client.get(path).json() == {"supported_types": ["endpoint"], "limits": {}}
        assert isinstance(client.app, FastAPI)
        client.app.dependency_overrides[get_official_service_gateway] = lambda: OfficialServiceGateway(
            bound_db_factory, base_url=""
        )
        assert client.get(path).json() == {"supported_types": [], "limits": {}}
        assert probe.call_count == 4


@pytest.mark.parametrize("many_files", [True, False])
def test_direct_skill_limits_do_not_restrict_zip(instance, many_files):
    client, pm, *_ = instance
    assert client.post("/agent/skills", json={"action": "install", "content": TEXT, "scope": "global"}).is_success
    root = pm.layout.global_skills_dir / "dialogue"
    if many_files:
        for i in range(64):
            (root / f"{i}.txt").write_bytes(b"x")
        expected = "提交的文件过多（最多 64 个）"
    else:
        (root / "example.bin").write_bytes(bytes(3 * 1024 * 1024))
        expected = "提交的文件总大小超出上限（3145728 字节）"
    draft = {"name": "dialogue", "description": "Coach", "author": "Alex"}
    with capture_http() as remote:
        check = client.post(SHARE + "/check", json=draft).json()
        checked = {**draft, "digest": check["digest"]}
        response = client.post(SHARE, json=checked)
        assert response.status_code == 422
        assert response.json()["detail"] == expected
        exported = client.post(SHARE + "/export", json=checked)
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            assert check["total_bytes"] == sum(item.file_size for item in archive.infolist())
        assert not remote.calls
