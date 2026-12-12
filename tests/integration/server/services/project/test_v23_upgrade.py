"""A single real v0.40 export per case, replayed through all three project entry points."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from httpx2 import ASGITransport, AsyncClient

from lib.artifacts.artifact_activation import stage_preserved_artifact_claims
from lib.artifacts.artifact_manifest import ProjectArtifactManifestAdapter, decode_artifact_manifest_payload
from lib.project import deleted_projects
from lib.project.project_manager import ProjectManager
from lib.project.project_migration_report import load_migration_report
from lib.project.project_migrations.runner import run_project_migrations
from server.services.project.project_archive import ARCHIVE_MANIFEST_NAME
from tests.integration.server.routers.projects_router_support import build_projects_client

pytestmark = pytest.mark.released_archive
_RELEASE = Path(__file__).resolve().parents[4] / "fixtures/released_archives/v0.40.0"


@pytest.fixture(params=["startup", "zip", "restore"])
async def upgraded_v22(request, tmp_path, monkeypatch, session_factory):
    manager = ProjectManager(tmp_path)
    app = build_projects_client(monkeypatch, manager, session_factory=session_factory).app

    async def upgrade(filename: str, digest: str, *, confirm: bool = False) -> Path:
        archive = _RELEASE / filename
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
        with ZipFile(archive) as zf:
            name = zf.namelist()[0].split("/")[0]
            assert json.loads(zf.read(f"{name}/project.json"))["schema_version"] == 22
        root = manager.projects_dir / name
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/v1/") as client:
            if request.param == "zip":
                files = {"file": (filename, archive.read_bytes())}
                response = await client.post("projects/import", files=files)
                if confirm:
                    assert response.status_code == 409, response.text
                    assert response.json()["migration_report"]["complete"]
                    assert not root.exists()
                    response = await client.post("projects/import", files=files, data={"confirm_report": "true"})
                assert response.status_code == 200, response.text
            else:
                with ZipFile(archive) as zf:
                    zf.extractall(manager.projects_dir)
                envelope = root / ARCHIVE_MANIFEST_NAME
                manifest = json.loads(envelope.read_bytes())["artifact_manifest"]
                envelope.unlink()
                stage_preserved_artifact_claims(root, decode_artifact_manifest_payload(manifest))
                if request.param == "restore":
                    deleted_projects.move_in(manager.layout, root, f"{name}#deleted-20261201T120000Z")
                    response = await client.post(f"deleted-projects/{name}%23deleted-20261201T120000Z/restore")
                    assert response.status_code == 200, response.text
                else:
                    assert run_project_migrations(manager.projects_dir).migrated == [name]
            response = await client.get(f"projects/{name}")
            assert response.status_code == 200, response.text
            assert response.json()["project"]["schema_version"] == 23
        before = {p: p.read_bytes() for p in root.rglob("*.json")}
        assert run_project_migrations(manager.projects_dir).skipped == [name]
        assert {p: p.read_bytes() for p in root.rglob("*.json")} == before
        return root

    return upgrade


async def test_planning_upgrade(upgraded_v22):
    root = await upgraded_v22(
        "planning-v22.zip", "94ac61aaaa946bf9491a3e6ef3459845cc504d12d63d272e4603a0bf12778ae1", confirm=True
    )
    project = json.loads((root / "project.json").read_bytes())
    assert [ep["item_id_high_water"] for ep in project["episodes"]] == [7, 4, 4]
    assert all("script_plan_review" not in ep for ep in project["episodes"])
    assert not list((root / "drafts").rglob("script_plan*.json"))
    assert all(
        key.kind.value != "episode-script-plan" for key in ProjectArtifactManifestAdapter(root).snapshot_entries()
    )
    assert not (root / "scripts/episode_2.json").exists()
    with ZipFile(_RELEASE / "planning-v22.zip") as archive:
        for path in archive.namelist():
            if path.startswith(
                ("planning/source/", "planning/scripts/", "planning/edit_timelines/")
            ) and not path.endswith("/"):
                assert (root.parent / path).read_bytes() == archive.read(path)
        assert project["metadata"] == json.loads(archive.read("planning/project.json"))["metadata"]
    report = load_migration_report(root)
    assert report
    assert report.complete
    assert (report.from_schema_version, report.to_schema_version) == (22, 23)
    assert [(a.code, a.episode) for a in report.adjusted] == [
        ("script_plan_discarded", 1),
        ("script_plan_discarded", 2),
    ]
