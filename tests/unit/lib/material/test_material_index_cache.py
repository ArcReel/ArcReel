import json
import os
from datetime import UTC, datetime
from pathlib import Path

from lib.material import materials
from lib.material.materials import (
    INDEX,
    MaterialRecord,
    clear_index_cache,
    read_index,
    write_index,
)


def _record(index: int, *, name: str | None = None) -> MaterialRecord:
    mid = f"mat_{index:016x}"
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    return MaterialRecord(
        id=mid,
        scope="project",
        media_type="image",
        name=name or f"Item {index:04d}",
        relative_path=f"materials/images/{mid}.png",
        extension=".png",
        content_version_id=f"cv_{index:016x}",
        content_digest=f"{index:064x}",
        size_bytes=128,
        width=64,
        height=64,
        source_kind="upload",
        created_at=now,
        updated_at=now,
    )


def test_read_index_returns_defensive_copy_and_invalidates_on_write_and_delete(tmp_path: Path):
    clear_index_cache()
    first = _record(1)
    second = _record(2)
    write_index(tmp_path, [first])

    loaded = read_index(tmp_path)
    assert loaded == [first]
    loaded.append(second)
    loaded.clear()

    assert read_index(tmp_path) == [first]

    write_index(tmp_path, [first, second])
    assert read_index(tmp_path) == [first, second]

    (tmp_path / INDEX).unlink()
    assert read_index(tmp_path) == []


def test_read_index_detects_same_size_in_place_external_edit_with_coarse_timestamp(tmp_path: Path):
    clear_index_cache()
    first = _record(1, name="Alpha1")
    write_index(tmp_path, [first])

    index_path = tmp_path / INDEX
    coarse_ts = 1_760_000_000
    os.utime(index_path, (coarse_ts, coarse_ts))
    assert [item.name for item in read_index(tmp_path)] == ["Alpha1"]

    raw = index_path.read_text(encoding="utf-8")
    edited = raw.replace("Alpha1", "Bravo2")
    assert len(edited.encode("utf-8")) == len(raw.encode("utf-8"))
    with index_path.open("w", encoding="utf-8") as handle:
        handle.write(edited)
    os.utime(index_path, (coarse_ts, coarse_ts))

    assert [item.name for item in read_index(tmp_path)] == ["Bravo2"]


def test_read_index_detects_immediate_in_place_external_edit(tmp_path: Path):
    clear_index_cache()
    write_index(tmp_path, [_record(1, name="NameAA")])
    assert [item.name for item in read_index(tmp_path)] == ["NameAA"]

    index_path = tmp_path / INDEX
    payload = json.loads(index_path.read_text(encoding="utf-8"))
    payload["items"][0]["name"] = "NameBB"
    index_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    assert [item.name for item in read_index(tmp_path)] == ["NameBB"]


def test_read_index_cache_is_lru_bounded(tmp_path: Path):
    clear_index_cache()
    total = materials._INDEX_CACHE_MAX_ENTRIES + 12
    roots = [tmp_path / f"proj_{i}" for i in range(total)]
    for i, root in enumerate(roots):
        root.mkdir()
        write_index(root, [_record(i)])
        assert len(read_index(root)) == 1

    assert len(materials._INDEX_CACHE) == materials._INDEX_CACHE_MAX_ENTRIES
    oldest_path = (roots[0] / INDEX).resolve()
    newest_path = (roots[-1] / INDEX).resolve()
    assert oldest_path not in materials._INDEX_CACHE
    assert newest_path in materials._INDEX_CACHE
