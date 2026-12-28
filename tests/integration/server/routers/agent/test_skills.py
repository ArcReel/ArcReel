import io
import json
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.agent.skill_files import own_hash
from lib.agent.skill_manager import SkillManager
from lib.project.project_manager import ProjectManager
from lib.project.reference_index import FileRole, ReferenceIndex
from server.http.error_handlers import register_error_handlers
from server.routers.agent import skills
from server.services.project.project_archive import ProjectArchiveService

BASE = "/projects/demo/agent-skills"
CONTENT = "---\nname: dialogue\ndescription: Dialogue coach\nicon: mic\n---\nUse short sentences."


@pytest.fixture
def instance(tmp_path, monkeypatch, bound_db_factory):
    monkeypatch.delenv("ARCREEL_PROFILE_DIR")
    pm = ProjectManager(tmp_path)
    project = pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "", "narration")
    app = FastAPI()
    app.include_router(skills.router)
    app.include_router(skills.project_router)
    register_error_handlers(app)
    monkeypatch.setattr(skills, "get_project_manager", lambda: pm)
    with TestClient(app) as client:
        yield client, pm, project


def test_local_adoption_and_modified_builtin_protection(instance):
    client, pm, project = instance
    manual = project / ".agents/skills/dialogue/SKILL.md"
    manual.parent.mkdir()
    manual.write_text(CONTENT)
    edited = project / ".agents/skills/edit-video/SKILL.md"
    interpreter = edited.parent / ".venv/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.symlink_to(edited)
    assert not next(row for row in client.get(BASE).json()["skills"] if row["name"] == "edit-video")["modified"]
    edited.write_text(edited.read_text() + "\nLocal edit")
    entries = {s["name"]: s for s in SkillManager(pm, "demo").list(effective_only=True)}
    assert entries["dialogue"]["icon"] == "mic"
    assert entries["edit-video"]["icon"] == "scissors"
    assert entries["dialogue"]["scope"] == "project"
    assert entries["edit-video"]["modified"]
    body = {"action": "reset", "scope": "builtin", "name": "edit-video"}
    assert client.post(BASE, json=body).status_code == 409
    assert edited.read_text().endswith("Local edit")
    assert client.post(BASE, json={**body, "confirm_overwrite": True}).is_success
    assert not edited.read_text().endswith("Local edit")
    assert any(f.read_text().endswith("Local edit") for f in (project / ".arcreel/trash").rglob("SKILL.md"))
    assert not list((project / ".arcreel/trash").rglob(".venv"))
    assert not interpreter.is_symlink()
    pm.force_resync_profile(project)
    assert manual.read_text() == CONTENT


def test_fork_preserves_modified_builtin_package(instance):
    client, _, project = instance
    runtime = project / ".agents/skills/edit-video"
    markdown = runtime / "SKILL.md"
    markdown.write_text(markdown.read_text() + "\nLocal edit")
    (runtime / "notes.md").write_text("Local notes")
    original = next(row for row in client.get(BASE).json()["skills"] if row["name"] == "edit-video")
    assert original["projection_modified"]
    assert client.get(BASE + "/builtin/edit-video").json()["content"].endswith("Local edit")
    body = {"action": "fork", "scope": "builtin", "name": "edit-video", "new_name": "remix"}
    assert client.post(BASE, json=body).is_success
    copy = client.get(BASE + "/project/remix").json()
    assert copy["source_type"] == "local"
    assert copy["content"].endswith("Local edit")
    assert next(file for file in copy["files"] if file["path"] == "notes.md")["content"] == "Local notes"


def test_author_edit_package_and_project_archive_round_trip(instance):
    client, pm, project = instance
    body = {"action": "install", "scope": "project", "content": CONTENT}
    for text in ("invalid", CONTENT.replace("dialogue", "../bad"), CONTENT.replace("description", "missing")):
        assert client.post(BASE, json={**body, "content": text}).status_code == 400
    assert client.post(BASE, json=body).is_success
    assert client.post(BASE, json={**body, "name": "dialogue", "action": "edit", "content": CONTENT + "!"}).is_success
    package = client.get(BASE + "/project/dialogue/export").content
    assert zipfile.ZipFile(io.BytesIO(package)).read("dialogue/SKILL.md") == (CONTENT + "!").encode()
    files = {"file": ("skill.zip", package)}
    [preview] = client.post("/agent/skills/preview", files=files).json()["skills"]
    assert preview["icon"] == "mic"
    stale = {"selection": json.dumps({"dialogue": "different"})}
    assert client.post("/agent/skills/install", files=files, data=stale).status_code == 400
    assert not (pm.layout.global_skills_dir / "dialogue").exists()
    assert client.post(
        "/agent/skills/install", files=files, data={"selection": json.dumps({"dialogue": preview["computed_hash"]})}
    ).is_success
    assert next(s for s in client.get(BASE).json()["skills"] if s["scope"] == "global")["source_type"] == "zip"
    rel = ".arcreel/skills/dialogue/SKILL.md"
    index = ReferenceIndex.build(project)
    assert index.role_of(rel) == FileRole.AGENT_CONFIG
    assert index.role_of("skills-lock.json") == FileRole.AGENT_CONFIG
    service = ProjectArchiveService(pm)
    path, _ = service.export_project("demo")
    with zipfile.ZipFile(path) as archive:
        assert "demo/" + rel in archive.namelist()
        assert not any("/.agents/" in name or "/.arcreel/trash/" in name for name in archive.namelist())
    result = service.import_project_archive(path, uploaded_filename="demo.zip", conflict_policy="rename")
    new = pm.get_project_path(result.project_name)
    assert (new / rel).read_text() == CONTENT + "!"
    assert (new / ".arcreel/skills/skills-lock.json").read_bytes() == (
        project / ".arcreel/skills/skills-lock.json"
    ).read_bytes()
    assert (new / ".agents/skills/dialogue/SKILL.md").read_text() == CONTENT + "!"


def test_modified_source_and_runtime_are_both_saved_before_replacement(instance):
    client, _, project = instance
    body = {"action": "install", "scope": "project", "content": CONTENT}
    assert client.post(BASE, json=body).is_success
    source = project / ".arcreel/skills/dialogue/SKILL.md"
    runtime = project / ".agents/skills/dialogue/SKILL.md"
    for skill in (source, runtime):
        link = skill.parent / "node_modules/bin"
        link.parent.mkdir()
        link.symlink_to(skill)
    source.write_text(CONTENT + " source edit")
    runtime.write_text(CONTENT + " runtime edit")
    details = client.get(BASE).json()["skills"]
    assert next(row for row in details if row["name"] == "dialogue")["projection_modified"]
    assert client.post(BASE, json=body).status_code == 409
    assert source.read_text().endswith("source edit")
    assert runtime.read_text().endswith("runtime edit")
    assert client.post(BASE, json={**body, "confirm_overwrite": True}).is_success
    assert source.read_text() == runtime.read_text() == CONTENT
    assert {path.read_text() for path in (project / ".arcreel/trash").rglob("SKILL.md")} == {
        CONTENT + " source edit",
        CONTENT + " runtime edit",
    }


def test_archive_adopts_cli_skill_before_first_web_read(instance):
    client, pm, project = instance
    skill = project / ".agents/skills/dialogue"
    skill.mkdir()
    (skill / "SKILL.md").write_bytes(CONTENT.encode())
    entry = {"source": "org/repo", "sourceType": "github", "computedHash": own_hash({"SKILL.md": CONTENT.encode()})}
    lock = {"version": 2, "skills": {"dialogue": entry}}
    (project / "skills-lock.json").write_text(json.dumps(lock))
    service = ProjectArchiveService(pm)
    path, _ = service.export_project("demo")
    with zipfile.ZipFile(path) as archive:
        assert archive.read("demo/.arcreel/skills/dialogue/SKILL.md") == CONTENT.encode()
        assert "demo/skills-lock.json" not in archive.namelist()
        assert not any("/.agents/" in name for name in archive.namelist())
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("demo/skills-lock.json", "invalid runtime lock")
    result = service.import_project_archive(path, uploaded_filename="demo.zip", conflict_policy="rename")
    new = pm.get_project_path(result.project_name)
    assert json.loads((new / "skills-lock.json").read_text()) == lock
    assert (new / ".agents/skills/dialogue/SKILL.md").read_text() == CONTENT
    row = next(row for row in client.get(BASE).json()["skills"] if row["name"] == "dialogue")
    assert row["scope"] == "project"
    assert row["effective"]
    assert not row["modified"]


def test_skill_archive_preview_fork_promotion_and_safe_export(instance):
    client, pm, _ = instance
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("SKILL.md", CONTENT.replace("name:", "metadata: null\nname:"))
        archive.writestr("scripts/check.py", "print(42)")
        archive.writestr("assets/raw.bin", b"\0\xff")
    files = {"file": ("dialogue.skill", data.getvalue())}
    preview = "/agent/skills/preview"
    assert client.post(preview, files={"file": ("dialogue.exe", data.getvalue())}).status_code == 400
    [item] = client.post(preview, files=files).json()["skills"]
    assert item["files"][1]["content"] is None
    assert item["files"][2]["content"] == "print(42)"
    selection = json.dumps({"dialogue": item["computed_hash"]})
    assert client.post(BASE + "/install", files=files, data={"selection": selection}).is_success
    assert client.get(BASE + "/project/dialogue").json()["files"] == item["files"]
    command = {"scope": "project", "name": "dialogue", "action": "promote"}
    assert client.post(BASE, json=command).is_success
    assert client.post(BASE, json=command).status_code == 409
    assert client.post(BASE, json={**command, "confirm_overwrite": True}).is_success
    assert client.get("/agent/skills/global/dialogue").json()["files"] == item["files"]
    fork = {**command, "action": "fork", "new_name": "remix", "title": "New dialogue"}
    assert client.post(BASE, json={**fork, "new_name": "../bad"}).status_code == 400
    assert client.post(BASE, json=fork).is_success
    copy = client.get(BASE + "/project/remix").json()
    assert copy["source_type"] == "local"
    assert copy["title"] == "New dialogue"
    assert copy["files"][1:] == item["files"][1:]
    assert "forked_from:" in copy["content"]
    script = pm.layout.global_skills_dir / "dialogue/scripts/fetch.py"
    script.write_text("token = get_access_token()")
    assert client.get("/agent/skills/global/dialogue/export").status_code == 200
    script.write_text('token = "sk-proj-secretvalue123456"')
    blocked = client.get("/agent/skills/global/dialogue/export")
    assert blocked.status_code == 422
    assert "scripts/fetch.py" in blocked.json()["detail"]
    assert "sk-proj-secretvalue123456" not in blocked.text
