"""Test that concurrent update_project calls do not lose each other's writes."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION


def _make_project(tmp_path: Path, characters: dict) -> str:
    """Create a minimal project.json and return the project name."""
    project_name = "test-proj"
    project_dir = tmp_path / "projects" / project_name
    project_dir.mkdir(parents=True)
    project_file = project_dir / "project.json"
    project_file.write_text(
        json.dumps(
            {
                "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                "characters": characters,
                "metadata": {"created_at": "2025-01-01", "updated_at": "2025-01-01"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return project_name


class TestUpdateProjectAtomicity:
    """Verify update_project serialises concurrent writes correctly."""

    def test_sequential_updates_preserve_all(self, tmp_path: Path):
        """Two sequential updates should both be visible."""
        pm = ProjectManager(tmp_path)
        name = _make_project(
            tmp_path,
            {
                "alice": {"description": "A", "character_sheet": ""},
                "bob": {"description": "B", "character_sheet": ""},
            },
        )

        pm.update_project(
            name, lambda p: p["characters"]["alice"].__setitem__("character_sheet", "characters/alice.png")
        )
        pm.update_project(name, lambda p: p["characters"]["bob"].__setitem__("character_sheet", "characters/bob.png"))

        result = pm.load_project(name)
        assert result["characters"]["alice"]["character_sheet"] == "characters/alice.png"
        assert result["characters"]["bob"]["character_sheet"] == "characters/bob.png"

    def test_concurrent_updates_preserve_all(self, tmp_path: Path):
        """Start all writers together and verify that every change reaches disk."""
        pm = ProjectManager(tmp_path)
        chars = {f"char_{i}": {"description": f"Desc {i}", "character_sheet": ""} for i in range(10)}
        name = _make_project(tmp_path, chars)

        start = Barrier(len(chars), timeout=10)

        def update(char_id: str):
            def mutate(project: dict):
                project["characters"][char_id]["character_sheet"] = f"characters/{char_id}.png"

            start.wait()
            pm.update_project(name, mutate)

        with ThreadPoolExecutor(max_workers=len(chars)) as pool:
            list(pool.map(update, chars))

        result = pm.load_project(name)
        for i in range(10):
            assert result["characters"][f"char_{i}"]["character_sheet"] == f"characters/char_{i}.png", (
                f"char_{i} character_sheet was lost — concurrent write race condition"
            )

    def test_update_project_metadata_updated(self, tmp_path: Path):
        """update_project should bump the updated_at timestamp."""
        pm = ProjectManager(tmp_path)
        name = _make_project(tmp_path, {"a": {"character_sheet": ""}})

        pm.update_project(name, lambda p: p["characters"]["a"].__setitem__("character_sheet", "x.png"))

        result = pm.load_project(name)
        assert result["metadata"]["updated_at"] != "2025-01-01"

    def test_update_project_returns_the_persisted_dict(self, tmp_path: Path):
        """update_project 在单次调用内返回写回后的 dict，无需二次 load_project。"""
        project_name = "returned-proj"
        project_dir = tmp_path / "projects" / project_name
        project_dir.mkdir(parents=True)
        (project_dir / "project.json").write_text(
            json.dumps(
                {
                    "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                    "characters": {"a": {"character_sheet": ""}},
                    "metadata": {"created_at": "2025-01-01", "updated_at": "2025-01-01"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        pm = ProjectManager(tmp_path)

        returned = pm.update_project(
            project_name, lambda p: p["characters"]["a"].__setitem__("character_sheet", "x.png")
        )

        assert returned["characters"]["a"]["character_sheet"] == "x.png"
        assert pm.load_project(project_name) == returned
