"""Tests for grid layout calculator."""

import pytest

from lib.script.grid.layout import (
    GRID_FALLBACK_RESOLUTION,
    calculate_grid_layout,
    grid_aspect_ratio_for,
    large_grid_allowed,
    plan_grid_chunks,
    video_aspect_ratio_of,
)
from lib.script.grid.models import GridGeneration, build_frame_chain
from lib.script.grid.prompt_builder import build_grid_prompt


class TestCalculateGridLayout:
    @pytest.mark.parametrize(
        ("count", "aspect", "allow_large_grid", "size", "side", "placeholders"),
        [
            (1, "16:9", False, "grid_4", 2, 3),
            (4, "16:9", False, "grid_4", 2, 0),
            (4, "9:16", False, "grid_4", 2, 0),
            (5, "9:16", False, "grid_9", 3, 4),
            (6, "9:16", False, "grid_9", 3, 3),
            (9, "16:9", False, "grid_9", 3, 0),
            (10, "16:9", False, "grid_9", 3, 0),
            (10, "16:9", True, "grid_16", 4, 6),
            (16, "9:16", True, "grid_16", 4, 0),
            (17, "16:9", True, "grid_25", 5, 8),
            (25, "9:16", True, "grid_25", 5, 0),
            (40, "16:9", True, "grid_25", 5, 0),
        ],
    )
    def test_layout_tiers(self, count, aspect, allow_large_grid, size, side, placeholders):
        layout = calculate_grid_layout(count, aspect, allow_large_grid=allow_large_grid)
        assert layout is not None
        assert layout.grid_size == size
        assert (layout.rows, layout.cols) == (side, side)
        assert layout.cell_count == side * side
        assert layout.placeholder_count == placeholders
        assert layout.grid_aspect_ratio == aspect

    def test_large_grid_is_disabled_by_default(self):
        layout = calculate_grid_layout(12, "16:9")
        assert layout is not None
        assert (layout.grid_size, layout.cell_count) == ("grid_9", 9)

    def test_zero_returns_none(self):
        assert calculate_grid_layout(0, "16:9") is None

    @pytest.mark.parametrize(("count", "aspect"), [(4, "16:9"), (25, "9:16")])
    def test_prompt_uses_the_layout_aspect(self, count, aspect):
        layout = calculate_grid_layout(count, aspect, allow_large_grid=True)
        assert layout is not None
        prompt = build_grid_prompt(
            scenes=[{"scene_id": "S1", "image_prompt": "s1", "video_prompt": "a1"}],
            id_field="scene_id",
            rows=layout.rows,
            cols=layout.cols,
            style="realistic",
            style_description="",
            grid_aspect_ratio=layout.grid_aspect_ratio,
        )
        assert f"每个画格比例：{aspect}" in prompt

    def test_non_canonical_aspect_maps_to_orientation(self):
        layout = calculate_grid_layout(4, "4:3")
        assert layout is not None
        assert layout.grid_aspect_ratio == "16:9"


class TestPlanGridChunks:
    def test_empty_group_returns_no_plans(self):
        assert plan_grid_chunks([], "16:9") == []

    def test_group_within_cap_is_single_chunk(self):
        scenes = [f"S{i}" for i in range(1, 8)]
        plans = plan_grid_chunks(scenes, "16:9")
        assert len(plans) == 1
        chunk, layout = plans[0]
        assert chunk == scenes
        assert layout.grid_size == "grid_9"
        assert layout.placeholder_count == 2

    def test_group_above_cap_splits_into_multiple_chunks(self):
        scenes = [f"S{i:02d}" for i in range(1, 13)]
        plans = plan_grid_chunks(scenes, "9:16", allow_large_grid=False)
        assert [(len(chunk), layout.grid_size) for chunk, layout in plans] == [(9, "grid_9"), (3, "grid_4")]
        assert [s for chunk, _ in plans for s in chunk] == scenes

    def test_remainder_chunk_falls_to_smaller_tier_with_placeholders(self):
        scenes = [f"S{i:02d}" for i in range(1, 13)]
        plans = plan_grid_chunks(scenes, "9:16")
        _, tail_layout = plans[-1]
        assert (tail_layout.rows, tail_layout.cols) == (2, 2)
        assert tail_layout.placeholder_count == 1

    def test_large_grid_keeps_group_in_one_chunk(self):
        scenes = [f"S{i:02d}" for i in range(1, 13)]
        plans = plan_grid_chunks(scenes, "16:9", allow_large_grid=True)
        assert [(len(chunk), layout.grid_size) for chunk, layout in plans] == [(12, "grid_16")]

    def test_above_25_splits_even_with_large_grid(self):
        scenes = [f"S{i:02d}" for i in range(1, 31)]
        plans = plan_grid_chunks(scenes, "16:9", allow_large_grid=True)
        assert [(len(chunk), layout.grid_size) for chunk, layout in plans] == [(25, "grid_25"), (5, "grid_9")]
        assert [s for chunk, _ in plans for s in chunk] == scenes

    def test_every_chunk_fits_its_layout(self):
        for n in (1, 4, 9, 10, 18, 27):
            plans = plan_grid_chunks(list(range(n)), "16:9", allow_large_grid=False)
            assert sum(len(chunk) for chunk, _ in plans) == n
            for chunk, layout in plans:
                assert len(chunk) <= layout.cell_count == layout.rows * layout.cols


class TestLargeGridGate:
    @pytest.mark.parametrize("resolution", ["4K", "4k", " 4K "])
    def test_4k_allows_large_grid(self, resolution: str):
        assert large_grid_allowed(resolution) is True

    @pytest.mark.parametrize("resolution", ["2K", "1K", "1080p", "", None])
    def test_below_4k_and_unset_block_large_grid(self, resolution: str | None):
        assert large_grid_allowed(resolution) is False

    def test_fallback_resolution_is_not_4k(self):
        assert large_grid_allowed(GRID_FALLBACK_RESOLUTION) is False


class TestGridAspectRatioFor:
    def test_square_records_keep_video_aspect(self):
        assert grid_aspect_ratio_for(2, 2, "16:9") == "16:9"
        assert grid_aspect_ratio_for(5, 5, "9:16") == "9:16"

    def test_legacy_non_square_record_keeps_original_aspect(self):
        assert grid_aspect_ratio_for(3, 2, "16:9") == "4:3"
        assert grid_aspect_ratio_for(2, 3, "9:16") == "3:4"

    def test_unregistered_non_square_falls_back_to_video_aspect(self):
        assert grid_aspect_ratio_for(2, 4, "16:9") == "16:9"


class TestBuildFrameChain:
    def test_4_scenes_grid_4(self):
        chain = build_frame_chain(["E1S01", "E1S02", "E1S03", "E1S04"], rows=2, cols=2)
        assert len(chain) == 4
        assert chain[0].frame_type == "first"
        assert chain[0].next_scene_id == "E1S01"
        assert chain[1].frame_type == "transition"
        assert chain[1].prev_scene_id == "E1S01"
        assert chain[1].next_scene_id == "E1S02"
        assert chain[3].frame_type == "transition"
        assert chain[3].prev_scene_id == "E1S03"
        assert chain[3].next_scene_id == "E1S04"

    def test_remaining_cells_become_placeholders(self):
        chain = build_frame_chain(["S1", "S2", "S3", "S4", "S5"], rows=3, cols=3)
        assert [c.frame_type for c in chain[5:]] == ["placeholder"] * 4

    def test_row_col_assignment(self):
        chain = build_frame_chain(["A", "B", "C", "D"], rows=2, cols=2)
        assert (chain[0].row, chain[0].col) == (0, 0)
        assert (chain[1].row, chain[1].col) == (0, 1)
        assert (chain[2].row, chain[2].col) == (1, 0)
        assert (chain[3].row, chain[3].col) == (1, 1)


class TestGridGeneration:
    def test_create(self):
        grid = GridGeneration.create(
            episode=1,
            script_file="ep1.json",
            scene_ids=["E1S01", "E1S02", "E1S03", "E1S04"],
            rows=2,
            cols=2,
            grid_size="grid_4",
            provider="test",
            model="test-m",
            video_aspect_ratio="9:16",
        )
        assert grid.status == "pending"
        assert grid.cell_count == 4
        assert len(grid.frame_chain) == 4
        assert grid.id.startswith("grid_")


class TestVideoAspectRatioOf:
    def test_reads_project_value(self):
        assert video_aspect_ratio_of({"aspect_ratio": "16:9"}) == "16:9"

    def test_missing_key_falls_back(self):
        assert video_aspect_ratio_of({}) == "9:16"

    def test_explicit_null_falls_back(self):
        assert video_aspect_ratio_of({"aspect_ratio": None}) == "9:16"
