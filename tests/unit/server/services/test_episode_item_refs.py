from typing import Any

from server.services.project.episode_item_refs import with_episode_item_refs


class _FakeProjects:
    def __init__(self, **episodes: list[Any]) -> None:
        self.episodes = episodes
        self.scripts: dict[tuple[str, str], dict[str, Any]] = {}

    def load_project(self, name: str) -> dict[str, Any]:
        return {"episodes": self.episodes[name]}

    def load_script_readonly(self, name: str, script_file: str) -> dict[str, Any]:
        return self.scripts[name, script_file]


def _refs(projects: _FakeProjects, *items: dict[str, Any]) -> list[dict[str, Any]]:
    return with_episode_item_refs(items, id_field="resource_id", ref_field="resource_ref", projects=projects)


def test_with_episode_item_refs_resolves_episode_from_script_file() -> None:
    projects = _FakeProjects(
        demo=[
            {"episode": 1, "script_file": "scripts/custom_one.json"},
            {"episode": "04", "script_file": "scripts/finale_script.json"},
            {"episode": 3, "script_file": "finale_script.json"},
            {"episode": False, "script_file": "broken.json"},
            {"episode": 5, "script_file": "scripts/broken.json"},
        ]
    )
    grid = {"project_name": "demo", "resource_id": "grid_abc123", "script_file": "finale_script.json"}
    match, invalid, existing = _refs(
        projects, grid, {**grid, "script_file": "scripts/broken.json"}, {**grid, "episode": 7}
    )

    assert match == {**grid, "episode": 4, "resource_ref": None}
    assert "episode" not in invalid
    assert existing["episode"] == 7


def test_episode_order_counts_valid_duplicates_but_uses_first_entry() -> None:
    projects = _FakeProjects(
        demo=[
            None,
            {"episode": True},
            {"episode": 1.5},
            {"episode": 0},
            {"episode": "09", "title": " First ", "script_file": ""},
            {"episode": 9, "title": "Duplicate", "script_file": "duplicate.json"},
            {"episode": 2},
        ]
    )
    first, later, missing = _refs(
        projects,
        {"project_name": "demo", "resource_id": "E9S1", "message": "E9S1", "params": {"message": "E9S1"}},
        {"project_name": "demo", "resource_id": "E2A1"},
        {"project_name": "demo", "resource_id": "E7S1"},
    )

    assert first["message"] == "First · S1"
    assert first["params"] == {"message": "E9S1"}
    assert first["resource_ref"] == {
        "episode_title": "First",
        "episode_position": 1,
        "item_id": "S1",
        "item_position": None,
        "item_excerpt": "",
        "item_thumbnail": None,
    }
    assert later["resource_ref"]["episode_position"] == 3
    assert later["resource_ref"]["episode_title"] == ""
    assert "position" not in later
    assert missing["resource_ref"] is None

    projects.episodes["demo"].reverse()
    (reordered,) = _refs(projects, {"project_name": "demo", "resource_id": "E2A1"})
    assert reordered["resource_ref"]["episode_position"] == 1


def test_first_item_wins_with_positions_local_to_each_script_array() -> None:
    projects = _FakeProjects(demo=[{"episode": 3, "script_file": "a.json"}])
    projects.scripts["demo", "a.json"] = {
        "segments": [None, {"segment_id": "E3S1", "novel_text": "First"}],
        "scenes": [
            {"scene_id": "E3S1"},
            {"scene_id": []},
            {"scene_id": "E3S2", "scene_description": "Scene", "generated_assets": {"storyboard_image": " s.png "}},
            {"scene_id": "E3S2"},
        ],
        "shots": [{"shot_id": "E3S3", "voiceover_text": "Shot"}],
        "video_units": [{"unit_id": "E3U4", "text": "@[Name]"}],
    }
    rows = _refs(projects, *({"project_name": "demo", "resource_id": key} for key in ("E3S1", "E3S2", "E3S3", "E3U4")))
    assert [(row["position"], row["resource_ref"]["item_excerpt"]) for row in rows] == [
        (2, "First"),
        (3, "Scene"),
        (1, "Shot"),
        (1, "@Name"),
    ]
    assert rows[1]["resource_ref"]["item_thumbnail"] == "s.png"


def test_same_filename_across_projects_and_scene_deleted_between_polls() -> None:
    projects = _FakeProjects(
        a=[{"episode": 1, "title": "A", "script_file": "shared.json"}],
        b=[{"episode": 1, "title": "B", "script_file": "shared.json"}],
    )
    projects.scripts["a", "shared.json"] = {"scenes": [{"scene_id": "E1S1"}]}
    projects.scripts["b", "shared.json"] = {"scenes": [{"scene_id": "E1S2"}, {"scene_id": "E1S1"}]}
    task = {"project_name": "a", "resource_id": "E1S1"}
    rows = _refs(projects, task, {**task, "project_name": "b"}, task)
    assert [(row["resource_ref"]["episode_title"], row["position"]) for row in rows] == [("A", 1), ("B", 2), ("A", 1)]

    projects.scripts["a", "shared.json"] = {"scenes": []}
    (deleted,) = _refs(projects, task)
    assert (deleted["episode"], deleted["item_id"], deleted["position"]) == (1, "E1S1", None)
    assert deleted["resource_ref"]["item_position"] is None
    assert deleted["resource_ref"]["item_excerpt"] == ""
    assert deleted["resource_ref"]["item_thumbnail"] is None
