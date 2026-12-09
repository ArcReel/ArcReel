"""Non-reentrant lock ownership transfer and ProjectManagerStore lifecycle tests."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lib.infra.app_data_dir import app_data_dir, bind_app_data_dir
from lib.infra.data_root_layout import DataRootLayout
from lib.project import deleted_projects
from lib.project.project_manager import (
    ProjectManager,
    ProjectManagerStore,
    bind_project_manager,
    get_project_manager,
)
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.runtime_scope import bind_lib_runtime


def _seed_project(root: Path, name: str = "demo") -> ProjectManager:
    pm = ProjectManager(root)
    pm.create_project(name)
    pm.create_project_metadata(name, "Demo", "Anime", "narration")
    pm.save_script(
        name,
        {
            "episode": 1,
            "title": "Ep1",
            "content_mode": "narration",
            "segments": [
                {
                    "segment_id": "E1S01",
                    "novel_text": "开场",
                    "characters_in_segment": ["主角"],
                    "generated_assets": {},
                }
            ],
        },
        "episode_1.json",
        validate=False,
    )
    pm.add_character(name, "主角", "英雄")
    return pm


def test_nested_write_lock_ownership_does_not_deadlock(tmp_path: Path) -> None:
    """Verify decomposed script/project/asset write paths transfer lock ownership cleanly without intra-process deadlock."""
    pm = _seed_project(tmp_path)

    with pm.locked_script("demo", "episode_1.json", validate=False) as script:
        script["title"] = "Updated Title"

    with pm.locked_episode_script("demo", lambda _proj: "episode_1.json", validate=False) as script:
        script["title"] = "Locked Episode Title"

    with pm.script_lock("demo", "episode_1.json"), pm._project_lock("demo"):
        pm.update_script_locked("demo", "episode_1.json", lambda s: s.update({"title": "Explicit Locked Title"}))
        pm.update_project_locked("demo", lambda p: p.update({"style": "Updated Style"}))

    pm.rename_asset("demo", "characters", "主角", "新主角")

    project = pm.load_project("demo")
    script = pm.load_script("demo", "episode_1.json")
    assert project["style"] == "Updated Style"
    assert script["title"] == "Explicit Locked Title"
    assert "新主角" in project["characters"]
    assert script["segments"][0]["characters_in_segment"] == ["新主角"]


def test_concurrent_script_and_project_writes_preserve_all_updates(tmp_path: Path) -> None:
    """Concurrent project metadata and script updates across threads serialize cleanly without deadlock or lost updates."""
    pm = _seed_project(tmp_path)

    def _update_script(idx: int) -> None:
        with pm.locked_script("demo", "episode_1.json", validate=False) as script:
            tags = list(script.get("tags") or [])
            tags.append(f"s-{idx}")
            script["tags"] = tags

    def _update_project(idx: int) -> None:
        def _mutate(project: dict) -> None:
            notes = list(project.get("notes") or [])
            notes.append(f"p-{idx}")
            project["notes"] = notes

        pm.update_project("demo", _mutate)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(_update_script, i) for i in range(8)] + [
            pool.submit(_update_project, i) for i in range(8)
        ]
        for fut in futures:
            fut.result(timeout=15)

    assert sorted(pm.load_script("demo", "episode_1.json")["tags"]) == [f"s-{i}" for i in range(8)]
    assert sorted(pm.load_project("demo")["notes"]) == [f"p-{i}" for i in range(8)]


def test_project_manager_store_isolates_dual_data_roots_and_binding_scopes(tmp_path: Path) -> None:
    root_a = tmp_path / "root-a"
    root_b = tmp_path / "root-b"
    store = ProjectManagerStore()

    with bind_project_manager(store):
        with bind_app_data_dir(root_a):
            pm_a1 = get_project_manager()
            pm_a2 = get_project_manager()
            assert pm_a1 is pm_a2
            assert pm_a1.data_root == root_a.resolve()

        with bind_app_data_dir(root_b):
            pm_b = get_project_manager()
            assert pm_b is not pm_a1
            assert pm_b.data_root == root_b.resolve()

            explicit_pm = ProjectManager(root_a)
            with bind_project_manager(explicit_pm):
                assert get_project_manager() is explicit_pm

            assert get_project_manager() is pm_b


async def test_cold_scope_get_project_manager_does_not_block_event_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lazy get_project_manager() on a cold runtime scope must not touch disk or resolve symlinks on the event loop."""
    cold_root = tmp_path / "cold-data-root"
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(cold_root))

    with bind_lib_runtime():
        with monkeypatch.context() as mp:

            def _forbid_resolve(self: Path, strict: bool = False) -> Path:
                raise AssertionError(f"cold get_project_manager() performed synchronous Path.resolve({self})")

            mp.setattr(Path, "resolve", _forbid_resolve)
            manager = get_project_manager()

        assert manager.data_root == cold_root.resolve()
        assert not cold_root.exists()
        assert app_data_dir() == cold_root.resolve()
        assert cold_root.is_dir()


async def test_cold_scope_get_project_manager_preserves_dotdot_after_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ARCREEL_DATA_DIR with ``..`` after a symlink must preserve symlink semantics without calling Path.resolve()."""
    other_nested = tmp_path / "other" / "nested"
    other_nested.mkdir(parents=True)
    real_data = tmp_path / "other" / "data"
    _seed_project(real_data, "demo")

    base = tmp_path / "base"
    base.mkdir()
    (base / "link").symlink_to(other_nested)
    configured = base / "link" / ".." / "data"
    monkeypatch.setenv("ARCREEL_DATA_DIR", str(configured))

    with bind_lib_runtime():
        with monkeypatch.context() as mp:

            def _forbid_resolve(self: Path, strict: bool = False) -> Path:
                raise AssertionError(f"cold get_project_manager() performed synchronous Path.resolve({self})")

            mp.setattr(Path, "resolve", _forbid_resolve)
            manager = get_project_manager()

        assert manager.list_projects() == ["demo"]
        assert app_data_dir() == real_data.resolve()


def test_manifest_read_cache_rejects_negative_limit_and_facades_keep_public_constants() -> None:
    from lib.artifacts.artifact_manifest import (
        CONTENT_FACT_ARTIFACT_KINDS,
        FINAL_CUT_SUBTITLE_MODES,
        NARRATION_VERSIONS,
        ManifestReadCache,
    )
    from server.services.project.project_archive import ARCHIVE_SCRIPT_SCHEMA_VERSION, DEFAULT_IMPORT_FILENAME

    with pytest.raises(ValueError, match="non-negative"):
        ManifestReadCache(limit=-1)
    assert ManifestReadCache(limit=0).get((1, 2)) is None
    assert CONTENT_FACT_ARTIFACT_KINDS
    assert FINAL_CUT_SUBTITLE_MODES
    assert NARRATION_VERSIONS
    assert ARCHIVE_SCRIPT_SCHEMA_VERSION
    assert DEFAULT_IMPORT_FILENAME


def test_deleted_projects_move_out_creates_missing_projects_dir(tmp_path: Path) -> None:
    """Restoring a valid tombstone into a fresh data root whose projects/ dir does not exist yet must succeed."""
    import json

    root = tmp_path / "fresh-root"
    layout = DataRootLayout(root)
    tombstone = "demo#deleted-20260401T120000Z"
    tombstone_dir = layout.deleted_projects_dir / tombstone
    tombstone_dir.mkdir(parents=True)
    (tombstone_dir / "project.json").write_text(
        json.dumps({"schema_version": CURRENT_PROJECT_SCHEMA_VERSION, "title": "Demo"}),
        encoding="utf-8",
    )
    assert not layout.projects_dir.exists()

    restored = deleted_projects.move_out(layout, tombstone)

    assert restored == layout.projects_dir / "demo"
    assert restored.is_dir()
    assert not tombstone_dir.exists()
