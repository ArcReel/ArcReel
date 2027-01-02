import json
from pathlib import Path
from typing import Any

import pytest

from lib.infra.json_io import atomic_write_json, load_json, serialize_json_bytes


@pytest.mark.parametrize(
    "payload",
    [
        {},
        [],
        {"name": "中文项目", "nested": {"items": [1, 2.5, True, False, None], "text": 'line1\nline2\t"quoted"'}},
        {"items": [{"id": f"mat_{i:016x}", "prompt": f"镜头 {i} — 电影感光影"} for i in range(50)]},
    ],
)
def test_atomic_write_json_matches_json_dump_byte_for_byte(tmp_path: Path, payload: Any):
    target = tmp_path / "target.json"
    reference = tmp_path / "reference.json"

    atomic_write_json(target, payload)
    with reference.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)

    written = target.read_bytes()
    assert written == reference.read_bytes()
    assert written == serialize_json_bytes(payload)
    assert load_json(target) == payload


def test_atomic_write_json_preserves_existing_file_and_cleans_temp_on_serialization_error(tmp_path: Path):
    target = tmp_path / "data.json"
    atomic_write_json(target, {"ok": True})
    before = target.read_bytes()

    with pytest.raises(TypeError):
        atomic_write_json(target, {"bad": object()})

    assert target.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["data.json"]
