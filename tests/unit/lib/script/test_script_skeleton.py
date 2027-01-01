"""声明骨架解析、历史数据解析和生成路由闸门。"""

import pytest

from lib.script.script_skeleton import (
    SkeletonRouteMismatchError,
    ensure_route_skeleton,
    resolve_declared_kind,
    resolve_script_kind,
)


class TestDeclaredResolver:
    """规范解析：(content_mode, generation_mode) → kind。"""

    @pytest.mark.parametrize("generation_mode", [None, "storyboard", "grid_4", "grid_6", "grid_9"])
    def test_storyboard_and_grid_paths(self, generation_mode):
        assert resolve_declared_kind("narration", generation_mode) == "segments"
        assert resolve_declared_kind("drama", generation_mode) == "scenes"
        assert resolve_declared_kind("ad", generation_mode) == "shots"

    def test_reference_video_routes_all_content_modes_to_video_units(self):
        assert resolve_declared_kind("narration", "reference_video") == "video_units"
        assert resolve_declared_kind("drama", "reference_video") == "video_units"
        assert resolve_declared_kind("ad", "reference_video") == "video_units"

    @pytest.mark.parametrize(
        ("content_mode", "generation_mode"),
        [(None, None), ("", None), ("reference_video", "reference_video"), ("unknown", "reference_video")],
    )
    def test_unknown_or_missing_content_mode_raises(self, content_mode, generation_mode):
        with pytest.raises(ValueError, match=r"未知或缺失 content_mode"):
            resolve_declared_kind(content_mode, generation_mode)


class TestScriptResolver:
    """取证解析阶梯逐台阶（判别顺序 1→4 + 终兜底）。"""

    def test_video_units_alone(self):
        assert resolve_script_kind({"video_units": []}) == "video_units"

    def test_floating_video_units_hijack_guard_without_content_mode(self):
        assert resolve_script_kind({"video_units": [], "segments": []}) == "segments"

    def test_content_mode_authority(self):
        assert resolve_script_kind({"content_mode": "ad"}) == "shots"
        assert resolve_script_kind({"content_mode": "drama"}) == "scenes"
        assert resolve_script_kind({"content_mode": "narration", "segments": []}) == "segments"

    def test_final_fallback_segments(self):
        assert resolve_script_kind({}) == "segments"


class TestRouteSkeletonGate:
    """生成模式闸门：剧本骨架与项目生成模式跨族即拒，族内差异放行。"""

    def test_matched_storyboard_route_passes(self):
        script = {"content_mode": "drama", "scenes": []}
        assert ensure_route_skeleton(script, "drama", "storyboard") == "scenes"

    def test_ad_reference_route_expects_video_units(self):
        script = {"content_mode": "ad", "video_units": []}
        assert ensure_route_skeleton(script, "ad", "reference_video") == "video_units"

    def test_ad_reference_route_rejects_legacy_shots_skeleton(self):
        script = {"content_mode": "ad", "shots": []}
        with pytest.raises(SkeletonRouteMismatchError) as exc:
            ensure_route_skeleton(script, "ad", "reference_video")
        assert (exc.value.expected, exc.value.actual) == ("video_units", "shots")

    def test_narration_data_in_scenes_key_is_not_a_mismatch(self):
        script = {"content_mode": "narration", "scenes": []}
        assert ensure_route_skeleton(script, "narration", "storyboard") == "scenes"

    def test_reference_route_passes_with_residual_storyboard_array(self):
        script = {
            "content_mode": "narration",
            "video_units": [{"unit_id": "E1U1"}],
            "segments": [{"segment_id": "E1S1"}],
        }
        assert ensure_route_skeleton(script, "narration", "reference_video") == "video_units"

    def test_storyboard_route_passes_with_residual_unit_array(self):
        script = {"content_mode": "narration", "segments": [{"segment_id": "E1S1"}], "video_units": []}
        assert ensure_route_skeleton(script, "narration", "storyboard") == "segments"

    def test_unit_script_on_storyboard_route_is_rejected(self):
        script = {"content_mode": "narration", "video_units": []}
        with pytest.raises(SkeletonRouteMismatchError) as exc:
            ensure_route_skeleton(script, "narration", "storyboard")
        assert exc.value.expected == "segments"
        assert exc.value.actual == "video_units"
        assert "骨架" in str(exc.value)
        assert "查看" in str(exc.value)

    def test_storyboard_script_on_reference_route_is_rejected(self):
        script = {"content_mode": "narration", "segments": []}
        with pytest.raises(SkeletonRouteMismatchError) as exc:
            ensure_route_skeleton(script, "narration", "reference_video")
        assert exc.value.expected == "video_units"
        assert exc.value.actual == "segments"

    def test_storyboard_route_rejects_script_without_any_skeleton_array(self):
        script = {"content_mode": "narration", "title": "第一集"}
        with pytest.raises(SkeletonRouteMismatchError) as exc:
            ensure_route_skeleton(script, "narration", "storyboard")
        assert exc.value.expected == "segments"
        assert exc.value.actual is None
        assert "没有任何骨架数组" in str(exc.value)
        assert "当前剧本是" not in str(exc.value)

    def test_reference_route_rejects_script_without_any_skeleton_array(self):
        script = {"content_mode": "narration"}
        with pytest.raises(SkeletonRouteMismatchError) as exc:
            ensure_route_skeleton(script, "narration", "reference_video")
        assert exc.value.expected == "video_units"
        assert exc.value.actual is None
        assert "没有任何骨架数组" in str(exc.value)

    def test_empty_skeleton_array_is_present_and_passes(self):
        assert ensure_route_skeleton({"content_mode": "narration", "segments": []}, "narration", "storyboard") == (
            "segments"
        )

    def test_unknown_content_mode_still_fails_loud(self):
        with pytest.raises(ValueError, match=r"未知或缺失 content_mode"):
            ensure_route_skeleton({"segments": []}, None, "storyboard")
