from lib.script.item_ids import ItemIdIssuer, episode_item_id_high_water, reissue_item_ids


def test_high_water_ignores_boolean_episode_before_episode_one():
    project = {"episodes": [{"episode": True}, {"episode": 1, "item_id_high_water": 17}]}

    assert episode_item_id_high_water(project, 1) == 17


def test_reissue_maps_only_unique_previous_ids():
    items = [{"scene_id": value} for value in ("a", "b", "a", "a", "")]

    renamed = reissue_item_ids(items, "scene_id", ItemIdIssuer(1, "scenes", 0))

    assert renamed == {"b": "E1S02"}
    assert [item["scene_id"] for item in items] == ["E1S01", "E1S02", "E1S03", "E1S04", "E1S05"]
