from pathlib import Path

from lib.project.project_manager import ProjectManager
from tests.fakes import use_project_manager
from tests.integration.project_samples import copy_projects


def storage_projects(tmp_path: Path, monkeypatch, storage_template: Path) -> ProjectManager:
    pm = copy_projects(storage_template, tmp_path / "projects")
    use_project_manager(monkeypatch, pm)
    return pm
