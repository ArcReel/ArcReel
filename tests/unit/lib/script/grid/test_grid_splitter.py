"""Tests for lib/script/grid/splitter.py."""

import pytest
from PIL import Image, ImageDraw

from lib.script.grid.splitter import center_crop_to_ratio, split_grid_image


class TestCenterCropToRatio:
    def test_no_crop_needed(self):
        img = Image.new("RGB", (160, 90))
        result = center_crop_to_ratio(img, "16:9")
        assert result is img

    def test_crop_2_1_to_16_9(self):
        img = Image.new("RGB", (200, 100))
        result = center_crop_to_ratio(img, "16:9")
        expected_w = int(100 * 16 / 9)
        assert result.size == (expected_w, 100)

    def test_crop_1_2_to_9_16(self):
        img = Image.new("RGB", (100, 200))
        result = center_crop_to_ratio(img, "9:16")
        expected_h = int(100 * 16 / 9)
        assert result.size == (100, expected_h)


class TestSplitGridImage:
    def test_split_2x2(self):
        grid = Image.new("RGB", (200, 200), color=(100, 150, 200))
        cells = split_grid_image(grid, 2, 2, "16:9", edge_margin=0.0)
        assert len(cells) == 4
        for cell in cells:
            assert abs(cell.size[0] / cell.size[1] - 16 / 9) < 0.05

    def test_split_with_margin(self):
        grid = Image.new("RGB", (400, 400), color=(128, 128, 128))
        cells = split_grid_image(grid, 2, 2, "16:9", edge_margin=0.02)
        for cell in cells:
            assert cell.size[0] < 200

    @pytest.mark.parametrize("divider", [(255, 255, 255), (0, 0, 0), (255, 0, 127)])
    def test_strips_offset_dividers_and_outer_frame(self, divider):
        grid = Image.new("RGB", (1000, 1000))
        draw = ImageDraw.Draw(grid)
        colors = [(30, 60, 90), (90, 120, 150), (180, 80, 40), (40, 140, 240)]
        for i, color in enumerate(colors):
            x, y = i % 2 * 520, i // 2 * 470
            draw.rectangle((x, y, x + 519, y + 529), fill=color)
        draw.rectangle((520, 0, 532, 999), fill=divider)
        draw.rectangle((0, 470, 999, 482), fill=divider)
        draw.rectangle((0, 0, 999, 999), outline=divider, width=9)
        cells = split_grid_image(grid, 2, 2, "1:1")
        for cell, color in zip(cells, colors, strict=True):
            assert cell.getcolors() == [(cell.width * cell.height, color)]

    def test_incomplete_dividers_fall_back_to_one_percent_inset(self):
        grid = Image.new("RGB", (400, 400), "gray")
        ImageDraw.Draw(grid).line((200, 0, 200, 399), fill="black", width=3)
        cells = split_grid_image(grid, 2, 2, "1:1")
        assert [cell.size for cell in cells] == [(196, 196)] * 4

    @pytest.mark.parametrize("width", [1, 4])
    def test_offset_dividers_on_flat_gray(self, width):
        gray = (128, 128, 128)
        grid = Image.new("RGB", (2048, 1152), gray)
        draw = ImageDraw.Draw(grid)
        draw.line((1060, 0, 1060, 1151), fill="white", width=width)
        draw.line((0, 596, 2047, 596), fill="white", width=width)
        cells = split_grid_image(grid, 2, 2, "16:9")
        assert len(cells) == 4
        for cell in cells:
            assert cell.getcolors() == [(cell.width * cell.height, gray)]
