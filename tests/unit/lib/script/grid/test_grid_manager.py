from pathlib import Path

from lib.script.grid.grid_manager import GridManager
from lib.script.grid.models import GridGeneration


def test_list_keeps_valid_records_beside_non_object_json(tmp_path: Path):
    manager = GridManager(tmp_path)
    grid = GridGeneration.create(1, "episode_1.json", ["E1S01"], 2, 2, "grid_4", "demo", "test", "9:16")
    manager.save(grid)
    (tmp_path / "grids" / "grid_000000000000.json").write_text("[]", encoding="utf-8")

    assert manager.list_all() == [grid]
