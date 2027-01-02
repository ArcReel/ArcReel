from pathlib import Path

import pytest

from scripts.pytest_shard import main, shard_files

_INTEGRATION = Path(__file__).resolve().parents[2] / "integration"


def test_integration_shards_cover_each_file_once() -> None:
    shards = [shard_files(_INTEGRATION, index, 6) for index in range(1, 7)]
    expected = {p for pattern in ("test_*.py", "*_test.py") for p in _INTEGRATION.rglob(pattern) if p.is_file()}
    assert sorted(path for shard in shards for path in shard) == sorted(expected)
    sizes = [len(shard) for shard in shards]
    assert max(sizes) - min(sizes) <= 1


def test_round_robin_by_relative_posix_path(tmp_path: Path) -> None:
    for name in ("lib/test_z.py", "lib-extra/b_test.py", "server/test_c.py", "lib/test_a.py", "lib/helper.py"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.touch()

    assert shard_files(tmp_path, 1, 2) == [tmp_path / "lib-extra/b_test.py", tmp_path / "lib/test_z.py"]


def test_empty_shard_fails(tmp_path: Path) -> None:
    (tmp_path / "test_only.py").touch()
    with pytest.raises(ValueError, match="empty"):
        shard_files(tmp_path, 2, 2)


@pytest.mark.parametrize("spec", ["0/2", "3/2", "1/0", "1", "a/b", "1/2/3"])
def test_invalid_shard_is_a_usage_error(spec: str) -> None:
    with pytest.raises(SystemExit) as error:
        main([str(_INTEGRATION), spec])
    assert error.value.code == 2
