from pathlib import Path
from typing import Any
from unittest.mock import patch

from lib.project.project_manager import ProjectManager
from server.services.project.episode_item_refs import clear_episode_item_refs_cache, with_episode_item_refs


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


def test_file_identity_cache_hits_and_invalidates_on_edit_delete_recreate(tmp_path: Path) -> None:
    clear_episode_item_refs_cache()
    pm = ProjectManager(tmp_path)
    pm.create_project("cached")
    pm.create_project_metadata("cached", "Cached Demo", "", "drama")
    pdir = pm.get_project_path("cached")
    script_path = pdir / "scripts" / "episode_1.json"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    pm.update_project(
        "cached",
        lambda p: p.update(episodes=[{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}]),
    )
    script_path.write_text(
        '{"episode": 1, "title": "第一集", "content_mode": "drama", "scenes": ['
        '{"scene_id": "E1S01", "scene_description": "v1", "generated_assets": {"storyboard_image": "sb1.png"}}]}',
        encoding="utf-8",
    )

    task = {"project_name": "cached", "resource_id": "E1S01"}
    with (
        patch.object(pm, "load_project", wraps=pm.load_project) as load_project_spy,
        patch.object(pm, "load_script_readonly", wraps=pm.load_script_readonly) as load_script_spy,
    ):
        (r1,) = with_episode_item_refs([task], id_field="resource_id", ref_field="resource_ref", projects=pm)
        assert r1["resource_ref"]["item_excerpt"] == "v1"
        assert r1["resource_ref"]["item_position"] == 1
        assert load_project_spy.call_count == 1
        assert load_script_spy.call_count == 1

        # Second poll with unchanged files: 0 extra project or script reads!
        (r2,) = with_episode_item_refs([task], id_field="resource_id", ref_field="resource_ref", projects=pm)
        assert r2["resource_ref"] == r1["resource_ref"]
        assert load_project_spy.call_count == 1
        assert load_script_spy.call_count == 1

        # Edit script -> cache misses and returns updated excerpt & position
        script_path.write_text(
            '{"episode": 1, "title": "第一集", "content_mode": "drama", "scenes": ['
            '{"scene_id": "E1S00", "scene_description": "intro"},'
            '{"scene_id": "E1S01", "scene_description": "v2-edited", "generated_assets": {"storyboard_image": "sb2.png"}}]}',
            encoding="utf-8",
        )
        (r3,) = with_episode_item_refs([task], id_field="resource_id", ref_field="resource_ref", projects=pm)
        assert r3["resource_ref"]["item_excerpt"] == "v2-edited"
        assert r3["resource_ref"]["item_position"] == 2
        assert r3["resource_ref"]["item_thumbnail"] == "sb2.png"
        assert load_script_spy.call_count == 2

        # Delete script -> cache evicted, item_position becomes None
        script_path.unlink()
        (r4,) = with_episode_item_refs([task], id_field="resource_id", ref_field="resource_ref", projects=pm)
        assert r4["resource_ref"]["item_position"] is None
        assert r4["resource_ref"]["item_excerpt"] == ""

        # Recreate script -> cache misses and picks up recreated file
        script_path.write_text(
            '{"episode": 1, "title": "第一集", "content_mode": "drama", "scenes": ['
            '{"scene_id": "E1S01", "scene_description": "reborn"}]}',
            encoding="utf-8",
        )
        (r5,) = with_episode_item_refs([task], id_field="resource_id", ref_field="resource_ref", projects=pm)
        assert r5["resource_ref"]["item_excerpt"] == "reborn"
        assert r5["resource_ref"]["item_position"] == 1
        assert load_script_spy.call_count == 3

        # Edit project.json episode title -> ledger cache invalidates immediately
        pm.update_project(
            "cached",
            lambda p: p.update(episodes=[{"episode": 1, "title": "重命名集", "script_file": "scripts/episode_1.json"}]),
        )
        (r6,) = with_episode_item_refs([task], id_field="resource_id", ref_field="resource_ref", projects=pm)
        assert r6["resource_ref"]["episode_title"] == "重命名集"
        assert load_project_spy.call_count == 2
