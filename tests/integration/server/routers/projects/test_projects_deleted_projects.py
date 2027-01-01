"""删除的项目成为已删除项目：整体恢复时记录改回项目名，原名被占用时换名；彻底删除后不可恢复。"""

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.db.repositories.task_repo import TaskRepository
from lib.db.repositories.usage_repo import UsageFilters, UsageRepository
from lib.project import deleted_projects
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION, MIN_SUPPORTED_APP_VERSION
from server.http.auth import EMBEDDED_AGENT_SUB, CurrentUserInfo, get_current_user
from server.routers.projects import projects
from server.services.project import project_retirement
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    override,
    seed_project_records,
)

DELETED = "/api/v1/deleted-projects"


def _create(manager: ProjectManager, title: str) -> None:
    manager.create_project("demo")
    manager.create_project_metadata("demo", title, "Anime", "narration")


async def test_restored_project_takes_a_new_name_when_the_original_is_taken(tmp_path, monkeypatch, db_factory):
    manager = ProjectManager(tmp_path)
    _create(manager, "Old")
    (manager.get_project_path("demo") / "source" / "chapter.txt").write_text("old text", encoding="utf-8")
    old = await seed_project_records(db_factory)

    with build_projects_client(monkeypatch, manager, session_factory=db_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 200
        [entry] = client.get(DELETED).json()["projects"]
        assert entry["name"] == "demo"
        assert entry["title"] == "Old"

        _create(manager, "New")
        restored = client.post(f"{DELETED}/{quote(entry['id'], safe='')}/restore")
        assert restored.status_code == 200, restored.text
        assert restored.json()["name"] == "demo-2"

        assert client.get(DELETED).json()["projects"] == []
        names = sorted(p["name"] for p in client.get("/api/v1/projects").json()["projects"])
        assert names == ["demo", "demo-2"]

    assert manager.load_project("demo")["title"] == "New"
    assert manager.load_project("demo-2")["title"] == "Old"
    assert (manager.get_project_path("demo-2") / "source" / "chapter.txt").read_text(encoding="utf-8") == "old text"
    async with db_factory() as session:
        tasks = TaskRepository(session)
        assert (await tasks.get(old["queued"]) or {})["project_name"] == "demo-2"
        assert (await tasks.get(old["queued"]) or {})["status"] == "cancelled"
        assert (await tasks.list_tasks(project_name="demo"))["total"] == 0
        [row] = await UsageRepository(session).fetch_summary_rows(filters=UsageFilters(project_name="demo-2"))
        assert row.cost_amount == 1.5


async def test_restore_uses_a_suffix_when_create_claims_the_name_mid_restore(tmp_path, monkeypatch, file_db_factory):
    manager = ProjectManager(tmp_path)
    _create(manager, "Old")
    original_dir = manager.get_project_path("demo")
    (original_dir / "source" / "chapter.txt").write_text("old text", encoding="utf-8")
    old = await seed_project_records(file_db_factory)

    with build_projects_client(monkeypatch, manager, session_factory=file_db_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 200
        [entry] = client.get(DELETED).json()["projects"]
        restore_url = f"{DELETED}/{quote(entry['id'], safe='')}/restore"
        checked, claimed = threading.Event(), threading.Event()
        real_exists, real_mkdir = Path.exists, Path.mkdir

        def wait_for_create_after_free_name_check(path):
            exists = real_exists(path)
            if path == original_dir and not exists and not checked.is_set():
                checked.set()
                assert claimed.wait(10)
            return exists

        def observe_create_claim(path, *args, **kwargs):
            if path.parent == original_dir and not claimed.is_set():
                claimed.set()
            real_mkdir(path, *args, **kwargs)

        monkeypatch.setattr(Path, "exists", wait_for_create_after_free_name_check)
        monkeypatch.setattr(Path, "mkdir", observe_create_claim)
        with ThreadPoolExecutor(max_workers=2) as requests:
            restore = requests.submit(client.post, restore_url)
            assert checked.wait(10)
            create = requests.submit(
                client.post,
                "/api/v1/projects",
                json={"name": "demo", "title": "New", "generation_mode": "storyboard"},
            )
            assert claimed.wait(10)
            restored = restore.result(timeout=10)
            created = create.result(timeout=10)

        assert created.status_code == 200, created.text
        assert restored.status_code == 200, restored.text
        assert created.json()["name"] == "demo"
        assert restored.json() == {"name": "demo-2"}
        assert client.get(DELETED).json()["projects"] == []

    assert manager.load_project("demo")["title"] == "New"
    assert manager.load_project("demo-2")["title"] == "Old"
    assert not (original_dir / "source" / "chapter.txt").exists()
    assert (manager.get_project_path("demo-2") / "source" / "chapter.txt").read_text(encoding="utf-8") == "old text"
    async with file_db_factory() as session:
        tasks = TaskRepository(session)
        assert (await tasks.list_tasks(project_name="demo"))["total"] == 0
        assert (await tasks.get(old["queued"]) or {})["project_name"] == "demo-2"
        assert (await tasks.get(old["running"]) or {})["project_name"] == "demo-2"
        usage = UsageRepository(session)
        assert await usage.fetch_summary_rows(filters=UsageFilters(project_name="demo")) == []
        [row] = await usage.fetch_summary_rows(filters=UsageFilters(project_name="demo-2"))
        assert row.cost_amount == 1.5


async def test_create_reports_name_conflict_when_restore_claims_the_name_first(tmp_path, monkeypatch, file_db_factory):
    manager = ProjectManager(tmp_path)
    _create(manager, "Old")
    original_dir = manager.get_project_path("demo")
    (original_dir / "source" / "chapter.txt").write_text("old text", encoding="utf-8")
    old = await seed_project_records(file_db_factory)

    pause_session = threading.Event()
    restore_session_opening, finish_restore = threading.Event(), threading.Event()

    class PausedRestoreSession(AsyncSession):
        async def __aenter__(self):
            if pause_session.is_set() and not restore_session_opening.is_set():
                restore_session_opening.set()
                assert await asyncio.to_thread(finish_restore.wait, 10)
            return await super().__aenter__()

    session_factory = async_sessionmaker[AsyncSession](
        file_db_factory.kw["bind"], class_=PausedRestoreSession, expire_on_commit=False
    )
    with build_projects_client(monkeypatch, manager, session_factory=session_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 200
        [entry] = client.get(DELETED).json()["projects"]
        restore_url = f"{DELETED}/{quote(entry['id'], safe='')}/restore"
        with ThreadPoolExecutor(max_workers=1) as requests:
            pause_session.set()
            restore = requests.submit(client.post, restore_url)
            try:
                assert restore_session_opening.wait(10)
                assert original_dir.is_dir()
                created = client.post(
                    "/api/v1/projects", json={"name": "demo", "title": "New", "generation_mode": "storyboard"}
                )
                assert created.status_code == 400, created.text
                assert created.json()["detail"] == "项目 'demo' 已存在"
            finally:
                finish_restore.set()
            restored = restore.result(timeout=10)

        assert restored.status_code == 200, restored.text
        assert restored.json() == {"name": "demo"}
        assert client.get(DELETED).json()["projects"] == []

    assert manager.list_projects() == ["demo"]
    assert manager.load_project("demo")["title"] == "Old"
    assert (original_dir / "source" / "chapter.txt").read_text(encoding="utf-8") == "old text"
    async with file_db_factory() as session:
        assert (await TaskRepository(session).get(old["running"]) or {})["project_name"] == "demo"


def _files_size(root) -> int:
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file() and not path.is_symlink())


async def test_deleted_projects_report_the_space_they_take(tmp_path, monkeypatch, db_factory):
    """列表给出每个已删除项目目录占用的字节数，包括里面的子目录。"""
    manager = ProjectManager(tmp_path)
    _create(manager, "Old")
    project_dir = manager.get_project_path("demo")
    (project_dir / "source" / "chapter.txt").write_bytes(b"x" * 5000)
    expected = _files_size(project_dir)

    with build_projects_client(monkeypatch, manager, session_factory=db_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 200
        [entry] = client.get(DELETED).json()["projects"]

    assert entry["size"] == expected
    assert entry["size"] >= 5000


async def test_deleted_project_sizes_are_counted_off_the_event_loop(tmp_path, monkeypatch, db_factory):
    """统计目录大小是阻塞的磁盘遍历，不在事件循环线程上执行。"""
    manager = ProjectManager(tmp_path)
    _create(manager, "Old")
    with build_projects_client(monkeypatch, manager, session_factory=db_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 200

    loop_thread = threading.get_ident()
    counted_on: list[int] = []
    real_tree_size = deleted_projects.tree_size

    def recording_tree_size(root):
        counted_on.append(threading.get_ident())
        return real_tree_size(root)

    monkeypatch.setattr(deleted_projects, "tree_size", recording_tree_size)
    listing = await projects.list_deleted_projects()

    assert listing["projects"][0]["size"] > 0
    assert counted_on
    assert loop_thread not in counted_on


async def test_restore_cancelled_while_moving_out_still_finishes(tmp_path, monkeypatch, db_factory):
    """目录移出途中请求被取消：恢复照常做完，记录改回、迁移照跑，不会只留下移回的目录。"""
    manager = ProjectManager(tmp_path)
    _create(manager, "Old")
    old = await seed_project_records(db_factory)
    with build_projects_client(monkeypatch, manager, session_factory=db_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 200
        [entry] = client.get(DELETED).json()["projects"]

    moving, release = threading.Event(), threading.Event()
    real_move_out, real_migrate = deleted_projects.move_out, deleted_projects.migrate_restored
    migrated: list[str] = []

    def slow_move_out(layout, entry_id):
        moving.set()
        release.wait(5)
        return real_move_out(layout, entry_id)

    def recording_migrate(project_dir, **kwargs):
        migrated.append(project_dir.name)
        real_migrate(project_dir, **kwargs)

    monkeypatch.setattr(deleted_projects, "move_out", slow_move_out)
    monkeypatch.setattr(deleted_projects, "migrate_restored", recording_migrate)
    restore = asyncio.create_task(projects.restore_deleted_project(entry["id"]))
    assert await asyncio.to_thread(moving.wait, 5)
    restore.cancel()
    release.set()

    assert await restore == {"name": "demo"}
    assert migrated == ["demo"]
    assert manager.load_project("demo")["title"] == "Old"
    assert deleted_projects.list_entries(manager.layout) == []
    async with db_factory() as session:
        assert (await TaskRepository(session).get(old["running"]) or {})["project_name"] == "demo"


async def test_project_stays_in_place_when_its_records_cannot_be_retired(tmp_path, monkeypatch, db_factory):
    """目录已移走而记录提交失败时，目录移回原处，记录仍挂在原项目名下。"""
    manager = ProjectManager(tmp_path)
    _create(manager, "Old")
    old = await seed_project_records(db_factory)

    async def failing_commit(awaitable):
        awaitable.close()
        raise OSError("database disk is full")

    monkeypatch.setattr(project_retirement, "run_noninterruptible_async", failing_commit)
    with build_projects_client(monkeypatch, manager, session_factory=db_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 500

    assert manager.load_project("demo")["title"] == "Old"
    assert deleted_projects.list_entries(manager.layout) == []
    async with db_factory() as session:
        assert (await TaskRepository(session).get(old["queued"]) or {})["project_name"] == "demo"


async def test_purged_project_cannot_be_restored(tmp_path, monkeypatch, db_factory):
    manager = ProjectManager(tmp_path)
    _create(manager, "Old")

    with build_projects_client(monkeypatch, manager, session_factory=db_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 200
        [entry] = client.get(DELETED).json()["projects"]
        assert client.delete(f"{DELETED}/{quote(entry['id'], safe='')}").status_code == 200
        assert client.get(DELETED).json()["projects"] == []
        missing = client.post(f"{DELETED}/{quote(entry['id'], safe='')}/restore")
        assert missing.status_code == 404
        assert missing.json()["detail"].startswith("已删除项目里没有这个项目")
        assert client.delete(f"{DELETED}/projects").status_code == 404

    assert list(manager.layout.deleted_projects_dir.iterdir()) == []


async def test_embedded_agent_token_cannot_purge_a_deleted_project(tmp_path, monkeypatch, db_factory):
    """内嵌 Agent 持有本地服务的令牌：彻底删除已删除项目在服务端拒绝它，恢复照常可用。"""
    manager = ProjectManager(tmp_path)
    _create(manager, "Old")

    with build_projects_client(monkeypatch, manager, session_factory=db_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 200
        [entry] = client.get(DELETED).json()["projects"]
        override(client, get_current_user, lambda: CurrentUserInfo(id="default", sub=EMBEDDED_AGENT_SUB, role="admin"))

        assert client.delete(f"{DELETED}/{quote(entry['id'], safe='')}").status_code == 403
        assert [p["id"] for p in client.get(DELETED).json()["projects"]] == [entry["id"]]


def test_deleted_projects_expire_after_the_retention_period(tmp_path):
    manager = ProjectManager(tmp_path)
    for name in ("old", "fresh"):
        manager.create_project(name)
    layout = manager.layout
    deleted_projects.move_in(layout, manager.get_project_path("old"), "old#deleted-20261001T000000Z")
    deleted_projects.move_in(layout, manager.get_project_path("fresh"), "fresh#deleted-20261020T000000Z")

    invalid = layout.deleted_projects_dir / "demo#deleted-20260231T000000Z"
    invalid.mkdir()

    now = datetime(2026, 11, 1, tzinfo=UTC)
    assert deleted_projects.purge_expired(layout, now=now) == ["old#deleted-20261001T000000Z"]
    assert [entry.name for entry in deleted_projects.list_entries(layout)] == ["fresh"]
    assert invalid.is_dir()


def _snapshot_files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() or path.is_symlink()
    }


async def test_restore_deleted_v21_project_refuses_before_moving_or_restoring_db(tmp_path, monkeypatch, db_factory):
    """整项目恢复遇到 v21 墓碑项目时，在搬移目录与恢复数据库记录前拒绝并返回升级提示。"""
    manager = ProjectManager(tmp_path)
    _create(manager, "Legacy")
    old = await seed_project_records(db_factory)

    with build_projects_client(monkeypatch, manager, session_factory=db_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 200
        [entry] = client.get(DELETED).json()["projects"]
        tombstone_dir = manager.layout.deleted_projects_dir / entry["id"]
        project_file = tombstone_dir / "project.json"
        data = json.loads(project_file.read_text(encoding="utf-8"))
        data["schema_version"] = 21
        project_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        before = _snapshot_files(tombstone_dir)

        restored = client.post(f"{DELETED}/{quote(entry['id'], safe='')}/restore")
        assert restored.status_code == 409, restored.text
        assert MIN_SUPPORTED_APP_VERSION in restored.json()["detail"]

        assert [p["id"] for p in client.get(DELETED).json()["projects"]] == [entry["id"]]
        assert not (manager.layout.projects_dir / "demo").exists()
        assert _snapshot_files(tombstone_dir) == before

    async with db_factory() as session:
        tasks = TaskRepository(session)
        assert (await tasks.get(old["queued"]) or {})["project_name"] == entry["id"]
        assert (await tasks.list_tasks(project_name="demo"))["total"] == 0


async def test_unsupported_schemas_reject_overview_patch_and_list_as_needing_repair_without_mutating_disk(
    tmp_path, monkeypatch, db_factory
):
    manager = ProjectManager(tmp_path)
    snapshots: dict[str, dict[str, bytes]] = {}
    future = CURRENT_PROJECT_SCHEMA_VERSION + 1
    cases = [
        ("legacy-v21", 21, MIN_SUPPORTED_APP_VERSION),
        ("future", future, f"v{future} is newer than the supported v{CURRENT_PROJECT_SCHEMA_VERSION}"),
    ]
    for name, version, _ in cases:
        project_dir = manager.layout.projects_dir / name
        project_dir.mkdir(parents=True)
        (project_dir / "project.json").write_text(
            json.dumps(
                {
                    "schema_version": version,
                    "title": f"Title {version}",
                    "content_mode": "narration",
                    "episodes": [],
                    "overview": {"synopsis": "unchanged"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        snapshots[name] = _snapshot_files(project_dir)

    with build_projects_client(monkeypatch, manager, session_factory=db_factory) as client:
        for name, _, expected_token in cases:
            resp = client.patch(
                f"/api/v1/projects/{name}/overview",
                json={"synopsis": "should not persist", "base": {"synopsis": "unchanged"}},
            )
            assert resp.status_code == 409, resp.text
            assert expected_token in resp.json()["detail"]
            assert _snapshot_files(manager.layout.projects_dir / name) == snapshots[name]

        listed = client.get("/api/v1/projects")
        assert listed.status_code == 200, listed.text
        by_name = {item["name"]: item for item in listed.json()["projects"]}
        for name in snapshots:
            assert by_name[name]["status"]["needs_repair"] is True
            assert by_name[name]["status"]["repair_reason"]
            assert _snapshot_files(manager.layout.projects_dir / name) == snapshots[name]


async def test_restore_deleted_tombstone_missing_project_json_refuses_before_moving(tmp_path, monkeypatch, db_factory):
    """墓碑目录缺少 project.json 时，恢复入口必须在移回目录与恢复数据库记录前拒绝。"""
    manager = ProjectManager(tmp_path)
    _create(manager, "Broken")
    old = await seed_project_records(db_factory)

    with build_projects_client(monkeypatch, manager, session_factory=db_factory) as client:
        assert client.delete("/api/v1/projects/demo").status_code == 200
        [entry] = client.get(DELETED).json()["projects"]
        tombstone_dir = manager.layout.deleted_projects_dir / entry["id"]
        (tombstone_dir / "project.json").unlink()

        restored = client.post(f"{DELETED}/{quote(entry['id'], safe='')}/restore")
        assert restored.status_code == 409, restored.text
        assert not (manager.layout.projects_dir / "demo").exists()
        assert tombstone_dir.is_dir()

    async with db_factory() as session:
        tasks = TaskRepository(session)
        assert (await tasks.get(old["queued"]) or {})["project_name"] == entry["id"]


async def test_incompatible_v21_project_guards_block_cascade_locks_reconcile_and_trash_expiry(
    tmp_path, monkeypatch, db_factory
):
    """不兼容 v21 项目被 rename_asset、reconcile_project_references、远端对象扫描与后台过期回收站清理零副作用保护。"""
    import pytest

    from lib.material.formal_objects import reconcile_project_references, retain_formal_objects
    from lib.material.remote_holders import ActiveProjectsHolder
    from lib.project.project_migration_failure import UnsupportedProjectSchemaError, load_migration_verdict
    from lib.project.project_schema import inspect_project_schema
    from lib.project.project_trash import trash_dir
    from server.services.project import trash_expiry

    manager = ProjectManager(tmp_path)
    project_dir = manager.layout.projects_dir / "legacy-v21"
    (project_dir / "drafts" / "episode_1").mkdir(parents=True)
    (project_dir / "project.json").write_text(
        json.dumps({"schema_version": 21, "title": "Legacy", "characters": {"Hero": {}}}),
        encoding="utf-8",
    )
    (project_dir / "drafts" / "episode_1" / "script_plan_normalized_script.json").write_text("{}", encoding="utf-8")
    expired_record = trash_dir(project_dir) / "20200101T000000Z-deadbeef"
    expired_record.mkdir(parents=True)
    (expired_record / "record.json").write_text(
        json.dumps(
            {
                "format": 1,
                "object": {"kind": "file"},
                "files": ["source/chapter.txt"],
                "schema_version": 21,
                "deleted_at": "2020-01-01T00:00:00+00:00",
                "origin": "user",
                "size": 1,
            }
        ),
        encoding="utf-8",
    )
    before = _snapshot_files(project_dir)

    with pytest.raises(UnsupportedProjectSchemaError):
        manager.rename_asset("legacy-v21", "characters", "Hero", "NewHero")
    assert _snapshot_files(project_dir) == before

    with pytest.raises(UnsupportedProjectSchemaError):
        await reconcile_project_references("legacy-v21", project_dir, session_factory=db_factory)
    assert _snapshot_files(project_dir) == before

    holder = ActiveProjectsHolder(manager.layout)
    with pytest.raises(UnsupportedProjectSchemaError):
        await holder.enumerate_remote_items(1, "bucket")
    assert await holder.permanent_candidates({"deadbeef"}) == []
    assert _snapshot_files(project_dir) == before

    assert await retain_formal_objects(manager.layout.projects_dir, session_factory=db_factory) == 0
    assert _snapshot_files(project_dir) == before

    sweep_done = asyncio.Event()
    release_sleep = asyncio.Event()

    async def fake_sleep(_seconds: float) -> None:
        sweep_done.set()
        await release_sleep.wait()

    monkeypatch.setattr(trash_expiry.asyncio, "sleep", fake_sleep)
    sweep_task = asyncio.create_task(trash_expiry._sweep_loop(manager.layout))
    try:
        await asyncio.wait_for(sweep_done.wait(), timeout=5.0)
    finally:
        sweep_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sweep_task
    assert expired_record.is_dir()
    assert _snapshot_files(project_dir) == before

    # Unreadable project.json (real OSError carrying host absolute path) must strip host path from public verdict
    unreadable_dir = manager.layout.projects_dir / "unreadable-project"
    (unreadable_dir / "project.json").mkdir(parents=True)
    status = inspect_project_schema(unreadable_dir)
    assert status.state == "invalid"
    assert status.reason is not None
    assert str(tmp_path) not in status.reason
    verdict = load_migration_verdict(unreadable_dir)
    assert verdict is not None
    assert str(tmp_path) not in verdict.reason
