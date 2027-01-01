from pathlib import Path
from unittest.mock import patch

from lib.project.project_manager import ProjectManager
from server.services.project.episode_item_refs import clear_episode_item_refs_cache, with_episode_item_refs


def test_file_identity_cache_hits_and_invalidates_on_edit_delete_recreate(tmp_path: Path) -> None:
    clear_episode_item_refs_cache()
    pm = ProjectManager(tmp_path)
    pm.create_project("cached")
    pm.create_project_metadata("cached", "Cached Demo", "", "drama")
    pdir = pm.get_project_path("cached")
    script_path = pdir / "scripts" / "episode_1.json"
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
