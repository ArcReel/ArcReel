from pathlib import Path

import pytest

from lib.script.storyboard_sequence import (
    build_storyboard_dependency_plan,
    get_storyboard_items,
    resolve_previous_storyboard_path,
)


class TestStoryboardSequence:
    def test_resolve_previous_storyboard_path_respects_first_item_and_segment_break(self, tmp_path: Path):
        project_path = tmp_path / "demo"
        (project_path / "storyboards").mkdir(parents=True)
        previous_path = project_path / "storyboards" / "scene_E1S01.png"
        previous_path.write_bytes(b"png")

        items = [
            {
                "segment_id": "E1S01",
                "segment_break": False,
                "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
            },
            {"segment_id": "E1S02", "segment_break": False},
            {"segment_id": "E1S03", "segment_break": True},
        ]

        assert resolve_previous_storyboard_path(project_path, items, "segment_id", "E1S01") is None
        assert resolve_previous_storyboard_path(project_path, items, "segment_id", "E1S02") == previous_path
        assert resolve_previous_storyboard_path(project_path, items, "segment_id", "E1S03") is None

    def test_resolve_previous_storyboard_path_does_not_backtrack(self, tmp_path: Path):
        project_path = tmp_path / "demo"
        (project_path / "storyboards").mkdir(parents=True)
        (project_path / "storyboards" / "scene_E1S01.png").write_bytes(b"png")

        items = [
            {
                "segment_id": "E1S01",
                "segment_break": False,
                "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
            },
            {
                "segment_id": "E1S02",
                "segment_break": False,
                "generated_assets": {"storyboard_image": "storyboards/scene_E1S02.png"},
            },
            {"segment_id": "E1S03", "segment_break": False},
        ]

        assert resolve_previous_storyboard_path(project_path, items, "segment_id", "E1S03") is None

    def test_previous_storyboard_requires_an_explicit_binding(self, tmp_path: Path):
        project_path = tmp_path / "demo"
        (project_path / "storyboards").mkdir(parents=True)
        previous_path = project_path / "storyboards" / "scene_E1S01.png"
        previous_path.write_bytes(b"residue")
        items = [
            {"segment_id": "E1S01", "generated_assets": {}},
            {"segment_id": "E1S02", "generated_assets": {}},
        ]

        assert resolve_previous_storyboard_path(project_path, items, "segment_id", "E1S02") is None

        items[0]["generated_assets"] = {"storyboard_image": "storyboards/scene_E1S01.png"}
        assert resolve_previous_storyboard_path(project_path, items, "segment_id", "E1S02") == previous_path

    def test_build_storyboard_dependency_plan_groups_contiguous_ranges(self):
        items = [
            {"segment_id": "E1S01", "segment_break": False},
            {"segment_id": "E1S02", "segment_break": False},
            {"segment_id": "E1S03", "segment_break": True},
            {"segment_id": "E1S04", "segment_break": False},
            {"segment_id": "E1S05", "segment_break": False},
        ]

        plans = build_storyboard_dependency_plan(
            items,
            "segment_id",
            ["E1S01", "E1S02", "E1S03", "E1S04"],
            "episode_1.json",
        )

        assert [(plan.resource_id, plan.dependency_resource_id, plan.dependency_index) for plan in plans] == [
            ("E1S01", None, 0),
            ("E1S02", "E1S01", 1),
            ("E1S03", None, 0),
            ("E1S04", "E1S03", 1),
        ]
        assert plans[0].dependency_group == plans[1].dependency_group
        assert plans[2].dependency_group == plans[3].dependency_group
        assert plans[0].dependency_group != plans[2].dependency_group

    def test_build_storyboard_dependency_plan_starts_new_group_when_selection_has_gap(self):
        items = [
            {"scene_id": "E1S01", "segment_break": False},
            {"scene_id": "E1S02", "segment_break": False},
            {"scene_id": "E1S03", "segment_break": False},
            {"scene_id": "E1S04", "segment_break": False},
        ]

        plans = build_storyboard_dependency_plan(
            items,
            "scene_id",
            ["E1S01", "E1S03", "E1S04"],
            "episode_1.json",
        )

        assert [(plan.resource_id, plan.dependency_resource_id) for plan in plans] == [
            ("E1S01", None),
            ("E1S03", None),
            ("E1S04", "E1S03"),
        ]


class TestAdStoryboardItems:
    def test_ad_script_resolves_shots_with_chars_field(self):
        from lib.script.storyboard_sequence import get_storyboard_items

        script = {
            "content_mode": "ad",
            "shots": [{"shot_id": "E1S01", "characters_in_shot": ["主播"]}],
        }
        items, id_field, char_field, scenes_field, props_field = get_storyboard_items(script)
        assert id_field == "shot_id"
        assert char_field == "characters_in_shot"
        assert (scenes_field, props_field) == ("scenes", "props")
        assert items[0]["shot_id"] == "E1S01"


_SCRIPT_BY_KIND = {
    "segments": {"content_mode": "narration", "segments": [{"segment_id": "E1S01"}]},
    "scenes": {"content_mode": "drama", "scenes": [{"scene_id": "E1S01"}]},
    "shots": {"content_mode": "ad", "shots": [{"shot_id": "E1S01"}]},
    "video_units": {"video_units": [{"unit_id": "E1U01"}]},
}


class TestStoryboardSkeletonExhaustiveness:
    """穷尽性断言：get_storyboard_items 的 id_field / char_field 覆盖 SKELETONS 全部键。

    id_field / char_field 直接查 SKELETONS，第五种骨架加入时 _SCRIPT_BY_KIND 未登记即报红；
    原按模式硬编码的 narration/drama 映射断言收敛到此。
    """

    @pytest.mark.parametrize("kind", list(_SCRIPT_BY_KIND))
    def test_get_storyboard_items_fields_match_registry(self, kind):
        from lib.script.script_skeleton import SKELETONS

        assert set(_SCRIPT_BY_KIND) == set(SKELETONS)

        _items, id_field, char_field, scenes_field, props_field = get_storyboard_items(_SCRIPT_BY_KIND[kind])
        assert id_field == SKELETONS[kind].id_field
        assert char_field == SKELETONS[kind].chars_field
        assert (scenes_field, props_field) == ("scenes", "props")


class TestMismatchedScriptStaysEditable:
    """存量失配剧本（分镜图生视频项目下的 video_units 骨架）：生成被拒，编辑/查看仍可用。"""

    def test_storyboard_items_are_empty_without_raising(self):
        from lib.script.storyboard_sequence import get_storyboard_items

        script = {"content_mode": "narration", "video_units": [{"unit_id": "E1U01"}]}
        items, id_field, char_field, _scenes, _props = get_storyboard_items(script)
        assert items == []
        assert (id_field, char_field) == ("unit_id", None)

    def test_edit_core_still_reaches_the_units(self):
        from lib.script.script_editor import resolve_items

        script = {"content_mode": "narration", "video_units": [{"unit_id": "E1U01"}]}
        items, id_field, kind = resolve_items(script)
        assert kind == "video_units"
        assert id_field == "unit_id"
        assert [item["unit_id"] for item in items] == ["E1U01"]


class TestCorruptScriptEntries:
    """磁盘剧本 JSON 的条目数组只保证外层是 list，元素形状由访问处判定。"""

    def test_find_storyboard_item_skips_non_mapping_entries(self):
        from lib.script.storyboard_sequence import find_storyboard_item

        items = ["E1S01", None, {"segment_id": "E1S02"}]

        assert find_storyboard_item(items, "segment_id", "E1S02") == ({"segment_id": "E1S02"}, 2)
        assert find_storyboard_item(items, "segment_id", "E1S01") is None

    def test_resolve_previous_storyboard_path_skips_non_mapping_predecessor(self, tmp_path: Path):
        project_path = tmp_path / "demo"
        (project_path / "storyboards").mkdir(parents=True)

        items = ["broken", {"segment_id": "E1S02", "segment_break": False}]

        assert resolve_previous_storyboard_path(project_path, items, "segment_id", "E1S02") is None


class TestGroupScenesBySegmentBreak:
    def test_splits_at_breaks_and_handles_edge_cases(self):
        from lib.script.storyboard_sequence import group_scenes_by_segment_break

        items = [{"segment_id": f"E1S0{i}", "segment_break": i == 3} for i in range(1, 7)]
        assert [len(g) for g in group_scenes_by_segment_break(items, "segment_id")] == [2, 4]
        assert [len(g) for g in group_scenes_by_segment_break([{"id": "a"}, {"id": "b"}], "id")] == [2]
        assert group_scenes_by_segment_break([], "id") == []
        assert [
            len(g)
            for g in group_scenes_by_segment_break([{"id": "a", "segment_break": True}, {"id": "b"}, {"id": "c"}], "id")
        ] == [3]
