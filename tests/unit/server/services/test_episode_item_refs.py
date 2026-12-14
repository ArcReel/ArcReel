from typing import Any

from server.services.project.episode_item_refs import with_episode_item_refs


class _FakeProjects:
    def __init__(self, project: dict[str, Any]) -> None:
        self._project = project

    def load_project(self, _name: str) -> dict[str, Any]:
        return self._project

    def load_script_readonly(self, _name: str, _script_file: str) -> dict[str, Any]:
        return {}


def test_with_episode_item_refs_resolves_episode_from_script_file() -> None:
    projects: Any = _FakeProjects(
        {
            "episodes": [
                {"episode": 1, "title": "Opening", "script_file": "scripts/custom_one.json"},
                {"episode": 4, "title": "Finale", "script_file": "scripts/finale_script.json"},
            ]
        }
    )

    result = with_episode_item_refs(
        [
            {
                "task_id": "t-grid",
                "project_name": "demo",
                "task_type": "grid",
                "resource_id": "grid_abc123",
                "script_file": "finale_script.json",
            }
        ],
        id_field="resource_id",
        ref_field="resource_ref",
        projects=projects,
    )

    assert len(result) == 1
    assert result[0]["episode"] == 4
    assert result[0]["resource_ref"] is None
