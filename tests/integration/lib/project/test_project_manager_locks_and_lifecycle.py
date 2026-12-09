"""Non-reentrant lock ownership transfer and ProjectManagerStore lifecycle tests."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from lib.infra.app_data_dir import reset_for_tests
from lib.project.project_manager import (
    ProjectManager,
    ProjectManagerStore,
    bind_project_manager,
    get_project_manager,
)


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


def test_project_manager_store_isolates_dual_data_roots_and_binding_scopes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_a = tmp_path / "root-a"
    root_b = tmp_path / "root-b"
    store = ProjectManagerStore()

    with bind_project_manager(store):
        monkeypatch.setenv("ARCREEL_DATA_DIR", str(root_a))
        reset_for_tests()
        pm_a1 = get_project_manager()
        pm_a2 = get_project_manager()
        assert pm_a1 is pm_a2
        assert pm_a1.data_root == root_a.resolve()

        monkeypatch.setenv("ARCREEL_DATA_DIR", str(root_b))
        reset_for_tests()
        pm_b = get_project_manager()
        assert pm_b is not pm_a1
        assert pm_b.data_root == root_b.resolve()

        explicit_pm = ProjectManager(root_a)
        with bind_project_manager(explicit_pm):
            assert get_project_manager() is explicit_pm

        assert get_project_manager() is pm_b
