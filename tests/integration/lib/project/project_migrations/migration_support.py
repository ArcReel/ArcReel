import json
from pathlib import Path

import pytest

from lib.artifacts.sqlite_history import SQLiteHistory
from lib.project.project_migrations.runner import CURRENT_SCHEMA_VERSION


@pytest.fixture
def tmp_projects(tmp_path: Path) -> Path:
    root = tmp_path / "projects"
    root.mkdir()
    return root


def write_project(root: Path, name: str, data: dict) -> Path:
    project_dir = root / name
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "project.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    if data.get("schema_version") == CURRENT_SCHEMA_VERSION:
        SQLiteHistory(project_dir).create({})
    return project_dir
