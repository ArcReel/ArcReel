"""项目回收站：文件视图只能删除未引用文件，删除成为一条记录；恢复从不覆盖现有文件；过期记录被清除。"""

import hashlib
import json
import os
import secrets
import unicodedata
from datetime import timedelta

import pytest
import time_machine
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from lib.agent.agent_memory_store import AgentMemoryStore
from lib.agent.memory_facts import FactStore
from lib.artifacts.formal_write import project_metadata_lock
from lib.artifacts.version_manager import VersionManager
from lib.infra.data_root_layout import DataRootLayout
from lib.project import project_trash
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.http.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, get_current_user
from server.http.dependencies import require_project_migration_ok
from server.http.error_handlers import register_error_handlers
from server.routers.projects import file_view
from server.routers.projects import project_trash as trash_router
from tests.auth_deps import AUTH_DEPENDENCIES, override_auth
from tests.fakes import use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")

FILES = "/api/v1/projects/demo/file-view"
TRASH = "/api/v1/projects/demo/trash"


@pytest.fixture
def trash_project_dir(tmp_path):
    root = DataRootLayout(tmp_path / "data").projects_dir / "demo"
    (root / "storyboards").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "project.json").write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "title": "demo",
                "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
            }
        ),
        encoding="utf-8",
    )
    script = {
        "segments": [{"segment_id": "E1S01", "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"}}]
    }
    (root / "scripts/episode_1.json").write_text(json.dumps(script), encoding="utf-8")
    (root / "storyboards/scene_E1S01.png").write_bytes(b"in-use")
    (root / "storyboards/scene_E1S02.png").write_bytes(b"leftover")
    (root / "notes.txt").write_text("agent notes", encoding="utf-8")
    (root / "source").mkdir()
    (root / "source/extra.txt").write_text("not in the whole source", encoding="utf-8")
    return root


@pytest.fixture
def trash_client(trash_project_dir, monkeypatch):
    manager = ProjectManager(str(trash_project_dir.parents[1]))
    use_project_manager(monkeypatch, manager)
    app = FastAPI()
    for module in (file_view, trash_router):
        app.include_router(
            module.router, prefix="/api/v1", dependencies=[*AUTH_DEPENDENCIES, Depends(require_project_migration_ok)]
        )
    register_error_handlers(app)
    override_auth(app)
    with TestClient(app) as test_client:
        yield test_client


def _records(trash_client) -> list[dict]:
    response = trash_client.get(TRASH)
    assert response.status_code == 200, response.text
    return response.json()["records"]


@pytest.mark.parametrize("script_file", ["scripts/episode_1.json", "episode_1.json"])
def test_deleting_a_referenced_file_is_rejected(trash_client, trash_project_dir, script_file):
    metadata = trash_project_dir / "project.json"
    project = json.loads(metadata.read_bytes())
    project["episodes"][0]["script_file"] = script_file
    metadata.write_text(json.dumps(project), encoding="utf-8")
    for path in ("storyboards/scene_E1S01.png", "project.json", "scripts/episode_1.json", "source/extra.txt"):
        response = trash_client.delete(FILES, params={"path": path})
        assert response.status_code == 409, path

    assert (trash_project_dir / "storyboards/scene_E1S01.png").read_bytes() == b"in-use"
    assert _records(trash_client) == []


def test_a_product_brand_does_not_own_a_file_with_the_same_name(trash_client, trash_project_dir):
    metadata = trash_project_dir / "project.json"
    project = json.loads(metadata.read_bytes())
    project["products"] = {"bag": {"brand": "notes.txt", "reference_images": ["storyboards/scene_E1S02.png"]}}
    metadata.write_text(json.dumps(project), encoding="utf-8")
    assert trash_client.delete(FILES, params={"path": "storyboards/scene_E1S02.png"}).status_code == 409
    assert trash_client.delete(FILES, params={"path": "notes.txt"}).status_code == 200


def test_deleting_an_unreferenced_file_creates_one_record(trash_client, trash_project_dir):
    response = trash_client.delete(FILES, params={"path": "storyboards/scene_E1S02.png"})
    assert response.status_code == 200, response.text

    assert not (trash_project_dir / "storyboards/scene_E1S02.png").exists()
    [record] = _records(trash_client)
    assert record["object"] == {"kind": "file", "path": "storyboards/scene_E1S02.png"}
    assert record["files"] == ["storyboards/scene_E1S02.png"]
    assert record["origin"] == "user"
    assert record["size"] == len(b"leftover")
    assert trash_client.get(TRASH).json()["total_size"] == len(b"leftover")


@pytest.mark.parametrize("reference_alias", [False, True])
@pytest.mark.parametrize("alias_kind", ["unicode", "case"])
def test_file_alias_cannot_bypass_reference_guard(trash_client, trash_project_dir, reference_alias, alias_kind):
    canonical = "characters/Café.png"
    alias = unicodedata.normalize("NFD", canonical) if alias_kind == "unicode" else canonical.upper()
    target = trash_project_dir / canonical
    target.parent.mkdir()
    target.write_bytes(b"in-use")
    if not (trash_project_dir / alias).exists() or not target.samefile(trash_project_dir / alias):
        pytest.skip("filesystem distinguishes these file names")
    project = json.loads((trash_project_dir / "project.json").read_text(encoding="utf-8"))
    project["characters"] = {"Café": {"character_sheet": alias if reference_alias else canonical}}
    (trash_project_dir / "project.json").write_text(json.dumps(project), encoding="utf-8")

    listing = trash_client.get(FILES, params={"path": "characters"}).json()["entries"]
    assert listing[0]["role"] == "referenced"
    response = trash_client.delete(FILES, params={"path": listing[0]["path"] if reference_alias else alias})

    assert response.status_code == 409, response.text
    assert target.read_bytes() == b"in-use"
    assert _records(trash_client) == []


def test_distinct_case_sensitive_file_can_be_deleted(trash_client, trash_project_dir):
    canonical = trash_project_dir / "storyboards/scene_E1S01.png"
    distinct = trash_project_dir / "storyboards/SCENE_E1S01.PNG"
    if distinct.exists():
        pytest.skip("filesystem does not distinguish case")
    distinct.write_bytes(b"unused")

    response = trash_client.delete(FILES, params={"path": distinct.relative_to(trash_project_dir).as_posix()})

    assert response.status_code == 200, response.text
    assert canonical.read_bytes() == b"in-use"
    assert not distinct.exists()


@pytest.mark.parametrize(
    ("stored", "standard"),
    [
        ("claude.md", "CLAUDE.md"),
        ("SOURCE/extra.txt", "source/extra.txt"),
        ("EDIT_TIMELINES/EPISODE_1/TL-0123ABCD.JSON", "edit_timelines/episode_1/tl-0123abcd.json"),
    ],
)
def test_storage_roles_protect_case_aliases(trash_client, trash_project_dir, stored, standard):
    target = trash_project_dir / stored
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("protected", encoding="utf-8")
    expected = trash_project_dir / standard
    if not expected.exists() or not target.samefile(expected):
        pytest.skip("filesystem distinguishes case")

    response = trash_client.delete(FILES, params={"path": stored})

    assert response.status_code == 409, response.text
    assert target.read_text(encoding="utf-8") == "protected"
    assert _records(trash_client) == []


def test_separately_deleted_files_can_be_restored_independently(trash_client, trash_project_dir):
    paths = ("notes.txt", "storyboards/scene_E1S02.png")
    records = [trash_client.delete(FILES, params={"path": path}).json()["record"] for path in paths]
    assert len({record["id"] for record in records}) == 2
    assert [record["files"] for record in records] == [[path] for path in paths]

    response = trash_client.post(f"{TRASH}/{records[0]['id']}/restore")

    assert response.status_code == 200, response.text
    assert (trash_project_dir / paths[0]).read_text(encoding="utf-8") == "agent notes"
    assert not (trash_project_dir / paths[1]).exists()
    assert [record["id"] for record in _records(trash_client)] == [records[1]["id"]]


def test_restore_returns_to_original_path_when_free(trash_client, trash_project_dir):
    trash_client.delete(FILES, params={"path": "notes.txt"})
    [record] = _records(trash_client)

    response = trash_client.post(f"{TRASH}/{record['id']}/restore")

    assert response.status_code == 200, response.text
    assert response.json()["restored"] == [{"original": "notes.txt", "path": "notes.txt", "as_history": False}]
    assert (trash_project_dir / "notes.txt").read_text(encoding="utf-8") == "agent notes"
    assert _records(trash_client) == []


def test_restore_onto_an_occupied_resource_path_adds_a_history_version(trash_client, trash_project_dir):
    trash_client.delete(FILES, params={"path": "storyboards/scene_E1S02.png"})
    (trash_project_dir / "storyboards/scene_E1S02.png").write_bytes(b"regenerated")
    [record] = _records(trash_client)

    [restored] = trash_client.post(f"{TRASH}/{record['id']}/restore").json()["restored"]

    assert restored["as_history"] is True
    assert (trash_project_dir / "storyboards/scene_E1S02.png").read_bytes() == b"regenerated"
    assert (trash_project_dir / restored["path"]).read_bytes() == b"leftover"
    history = json.loads((trash_project_dir / "versions/versions.json").read_text(encoding="utf-8"))["storyboards"][
        "E1S02"
    ]
    current = next(v for v in history["versions"] if v["version"] == history["current_version"])
    assert (trash_project_dir / current["file"]).read_bytes() == b"regenerated"


def test_restore_onto_an_occupied_plain_path_takes_a_new_name(trash_client, trash_project_dir):
    trash_client.delete(FILES, params={"path": "notes.txt"})
    (trash_project_dir / "notes.txt").write_text("newer", encoding="utf-8")
    [record] = _records(trash_client)

    [restored] = trash_client.post(f"{TRASH}/{record['id']}/restore").json()["restored"]

    assert restored["path"] == "notes (1).txt"
    assert (trash_project_dir / "notes.txt").read_text(encoding="utf-8") == "newer"
    assert (trash_project_dir / "notes (1).txt").read_text(encoding="utf-8") == "agent notes"


def test_a_multi_file_record_is_restored_whole_or_not_at_all(trash_client, trash_project_dir, tmp_path):
    (trash_project_dir / "extras").mkdir()
    (trash_project_dir / "extras/b.txt").write_text("b", encoding="utf-8")
    with project_metadata_lock(trash_project_dir):
        record = project_trash.record_deletion(trash_project_dir, {"kind": "bundle"}, ["notes.txt", "extras/b.txt"])
    (tmp_path / "outside").mkdir()
    (trash_project_dir / "extras").rmdir()
    (trash_project_dir / "extras").symlink_to(tmp_path / "outside")

    blocked = trash_client.post(f"{TRASH}/{record.id}/restore")

    assert blocked.status_code == 409
    assert not (trash_project_dir / "notes.txt").exists()
    assert [item["id"] for item in _records(trash_client)] == [record.id]

    (trash_project_dir / "extras").unlink()
    restored = trash_client.post(f"{TRASH}/{record.id}/restore")

    assert restored.status_code == 200, restored.text
    assert (trash_project_dir / "notes.txt").read_text(encoding="utf-8") == "agent notes"
    assert (trash_project_dir / "extras/b.txt").read_text(encoding="utf-8") == "b"
    assert _records(trash_client) == []


@pytest.mark.parametrize("tracked", [False, True])
def test_failed_multi_file_restore_rolls_back_history_and_current_registration(trash_project_dir, monkeypatch, tracked):
    target = trash_project_dir / "storyboards/scene_E1S02.png"
    manager = VersionManager(trash_project_dir)
    if tracked:
        manager.add_version("storyboards", "E1S02", "existing", source_file=target)
    with project_metadata_lock(trash_project_dir):
        record = project_trash.record_deletion(
            trash_project_dir, {"kind": "bundle"}, ["storyboards/scene_E1S02.png", "notes.txt"]
        )
    target.write_bytes(b"new current")
    versions = trash_project_dir / "versions/versions.json"
    before = versions.read_bytes() if versions.exists() else None
    snapshots = {path for path in (trash_project_dir / "versions").rglob("*") if path.is_file()}
    replace = project_trash.os.replace
    stored_notes = project_trash.trash_dir(trash_project_dir) / record.id / "files/notes.txt"

    def fail_second_file(source, destination):
        if source == stored_notes:
            raise OSError("disk full")
        return replace(source, destination)

    monkeypatch.setattr(project_trash.os, "replace", fail_second_file)
    with pytest.raises(OSError, match="disk full"):
        project_trash.restore(trash_project_dir, record.id)

    assert (versions.read_bytes() if versions.exists() else None) == before
    assert {path for path in (trash_project_dir / "versions").rglob("*") if path.is_file()} == snapshots
    assert target.read_bytes() == b"new current"
    assert project_trash.require_record(trash_project_dir, record.id).files == record.files
    monkeypatch.setattr(project_trash.os, "replace", replace)
    assert len(project_trash.restore(trash_project_dir, record.id).restored) == 2


@time_machine.travel("2026-10-15T12:00:00Z", tick=False)
def test_record_id_collision_preserves_both_files(trash_project_dir, monkeypatch):
    monkeypatch.setattr(secrets, "token_hex", lambda size: "abcd1234")
    with project_metadata_lock(trash_project_dir):
        first = project_trash.record_deletion(trash_project_dir, {"kind": "file"}, ["notes.txt"])
        with pytest.raises(FileExistsError):
            project_trash.record_deletion(trash_project_dir, {"kind": "file"}, ["storyboards/scene_E1S02.png"])
    assert project_trash.list_records(trash_project_dir) == [first]
    project_trash.restore(trash_project_dir, first.id)
    assert (trash_project_dir / "notes.txt").read_text() == "agent notes"
    assert (trash_project_dir / "storyboards/scene_E1S02.png").read_bytes() == b"leftover"


def test_empty_reports_a_failed_removal(trash_project_dir, monkeypatch):
    assert project_trash.empty(trash_project_dir) == 0
    with project_metadata_lock(trash_project_dir):
        record = project_trash.record_deletion(trash_project_dir, {"kind": "file"}, ["notes.txt"])

    unlink = os.unlink

    def deny(path, *args, **kwargs):
        if str(path).endswith("notes.txt"):
            raise PermissionError(path)
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", deny)
    with pytest.raises(PermissionError):
        project_trash.empty(trash_project_dir)
    assert (project_trash.trash_dir(trash_project_dir) / record.id / "files/notes.txt").is_file()


def test_records_without_timezone_do_not_block_listing_or_expiration(trash_project_dir):
    with project_metadata_lock(trash_project_dir):
        first = project_trash.record_deletion(trash_project_dir, {"kind": "file"}, ["notes.txt"])
        second = project_trash.record_deletion(trash_project_dir, {"kind": "file"}, ["storyboards/scene_E1S02.png"])
    path = project_trash.trash_dir(trash_project_dir) / first.id / "record.json"
    data = json.loads(path.read_bytes())
    data["deleted_at"] = "2020-01-01T00:00:00"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert project_trash.list_records(trash_project_dir) == [second]
    assert project_trash.purge_expired(trash_project_dir, now=second.deleted_at + project_trash.RETENTION) == 1
    assert path.is_file()


def test_purge_and_empty_remove_records(trash_client):
    trash_client.delete(FILES, params={"path": "notes.txt"})
    trash_client.delete(FILES, params={"path": "storyboards/scene_E1S02.png"})
    first, second = _records(trash_client)

    assert trash_client.delete(f"{TRASH}/{first['id']}").status_code == 200
    assert [r["id"] for r in _records(trash_client)] == [second["id"]]
    assert trash_client.delete(TRASH).json() == {"purged": 1}
    assert _records(trash_client) == []
    assert trash_client.post(f"{TRASH}/{first['id']}/restore").status_code == 404


def test_embedded_agent_token_cannot_purge_or_empty(trash_client):
    """内嵌 Agent 持有本地服务的令牌：彻底删除与清空在服务端拒绝它，不只靠不提供 MCP 工具。"""
    trash_client.delete(FILES, params={"path": "notes.txt"})
    [record] = _records(trash_client)
    trash_client.app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(
        id="default", sub=EMBEDDED_AGENT_SUB, role="admin"
    )

    assert trash_client.delete(f"{TRASH}/{record['id']}").status_code == 403
    assert trash_client.delete(TRASH).status_code == 403
    assert [r["id"] for r in _records(trash_client)] == [record["id"]]


def test_records_are_kept_until_the_retention_period_ends(trash_client, trash_project_dir):
    trash_client.delete(FILES, params={"path": "notes.txt"})
    [record] = project_trash.list_records(trash_project_dir)
    expires_at = record.deleted_at + project_trash.RETENTION

    assert project_trash.purge_expired(trash_project_dir, now=expires_at - timedelta(seconds=1)) == 0
    assert [r["id"] for r in _records(trash_client)] == [record.id]
    assert project_trash.purge_expired(trash_project_dir, now=expires_at) == 1
    assert _records(trash_client) == []


def test_trash_is_hidden_from_the_file_view(trash_client):
    trash_client.delete(FILES, params={"path": "notes.txt"})

    names = {entry["name"] for entry in trash_client.get(FILES, params={"path": ".arcreel"}).json()["entries"]}
    assert "trash" not in names
    assert trash_client.get(FILES, params={"path": ".arcreel/trash"}).status_code == 404


def _history(project_dir) -> dict:
    return json.loads((project_dir / "versions/versions.json").read_text(encoding="utf-8"))["storyboards"]["E1S01"]


def test_history_version_moves_to_trash_and_restores_into_version_history(trash_client, trash_project_dir):
    current = trash_project_dir / "storyboards/scene_E1S01.png"
    manager = VersionManager(trash_project_dir)
    manager.add_version("storyboards", "E1S01", "old prompt", source_file=current, aspect_ratio="9:16")
    current.write_bytes(b"in-use v2")
    manager.add_version("storyboards", "E1S01", "new prompt", source_file=current)
    old, latest = _history(trash_project_dir)["versions"]

    refused = trash_client.delete(FILES, params={"path": latest["file"]})
    assert refused.status_code == 409, refused.text
    response = trash_client.delete(FILES, params={"path": old["file"]})
    assert response.status_code == 200, response.text

    assert not (trash_project_dir / old["file"]).exists()
    assert [v["version"] for v in _history(trash_project_dir)["versions"]] == [latest["version"]]
    [record] = _records(trash_client)
    assert record["object"]["kind"] == "version"

    [restored] = trash_client.post(f"{TRASH}/{record['id']}/restore").json()["restored"]

    assert restored["as_history"] is True
    history = _history(trash_project_dir)
    assert history["current_version"] == latest["version"]
    back = next(v for v in history["versions"] if v["file"] == restored["path"])
    assert back["prompt"] == "old prompt"
    assert back["aspect_ratio"] == "9:16"
    assert back["created_at"] == old["created_at"]
    assert back["content_version_id"] == old["content_version_id"]
    assert back["content_digest"] == old["content_digest"]
    assert (trash_project_dir / back["file"]).read_bytes() == b"in-use"
    assert current.read_bytes() == b"in-use v2"


async def test_overwrite_holds_evicted_version_until_purge(
    trash_client, trash_project_dir, bound_db_factory, monkeypatch
):
    from lib.db.repositories.object_storage_repo import ObjectStorageConnectionRepository
    from lib.material import formal_objects
    from lib.material.storage import ObjectLocator
    from lib.project.script_entry_cleanup import archive_script_overwrite

    root = trash_project_dir
    rel = "scripts/episode_1.json"
    image = "storyboards/scene_E1S01.png"
    content = (root / image).read_bytes()
    versions = VersionManager(root)
    versions.add_version("storyboards", "E1S01", "old", source_file=root / image)
    history = versions.resource_records([("storyboards", "E1S01")])
    version = history["storyboards"]["E1S01"]["versions"][0]
    from tests.fakes import use_object_storage_sdk
    from tests.integration.server.routers.projects.test_remote_material_storage import CONNECTION
    from tests.integration.server.routers.remote_storage_support import MemoryBucket

    async with bound_db_factory() as session:
        connection = await ObjectStorageConnectionRepository(session).save(kind="s3", **CONNECTION)
        await session.commit()
    locator = ObjectLocator(connection_id=connection.id, bucket=connection.bucket, key="original")
    bucket = MemoryBucket()
    bucket.objects[(locator.bucket, locator.key)] = content
    use_object_storage_sdk(monkeypatch, lambda config: bucket)
    version.update(
        storage=locator.to_record(),
        content_version_id="test-version",
        content_digest=hashlib.sha256(content).hexdigest(),
    )
    versions.detach_resources([("storyboards", "E1S01")])
    versions.attach_resources(history)
    (root / image).unlink()
    (root / version["file"]).unlink()

    with project_metadata_lock(root):
        archive_script_overwrite(root, 1, "episode_1.json", ["E1S01"], {rel: (root / rel).read_bytes()}, None)
    [record] = _records(trash_client)
    endpoint = f"{TRASH}/{record['id']}"
    assert record["download_only"]
    assert trash_client.post(endpoint + "/restore").status_code == 409
    uses = {}
    formal_objects._trash_uses(root, uses)
    assert uses == {(locator.connection_id, locator.bucket, locator.key): {("test-version", "trashed")}}

    for path in (image, version["file"]):
        response = trash_client.get(endpoint + "/files", params={"path": path})
        assert response.status_code == 200
        assert response.content == content
    project_trash.purge(root, record["id"])
    uses = {}
    formal_objects._trash_uses(root, uses)
    assert not uses


def test_concurrent_project_removal_after_memory_restore(
    trash_client, trash_project_dir, retire_project_on_trash_change
):
    project = trash_project_dir
    store = AgentMemoryStore.for_project(project)
    store.directory.mkdir(parents=True, exist_ok=True)
    (store.directory / "page.md").write_bytes(b"note")
    FactStore(store.directory, project).clear()
    [record] = project_trash.list_records(project)
    retired = retire_project_on_trash_change(project)

    response = trash_client.post(f"{TRASH}/{record.id}/restore")
    assert response.status_code == 200, response.text
    assert response.json()["object"]["kind"] == "memory"
    assert (retired / record.files[0]).read_bytes() == b"note"
