import hashlib
import json
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lib.artifacts.sqlite_history import SQLiteHistory
from lib.material import materials
from lib.material.materials import MaterialRecord, delete_project_materials_batch, read_index, write_index
from lib.project import project_trash
from lib.project.project_manager import ProjectManager
from server.routers import materials as materials_router
from server.routers.projects import project_trash as trash_router
from tests.integration.server.derivative_sheet_support import solid_png_bytes
from tests.integration.server.routers.router_app_support import router_test_client
from tests.integration.server.routers.storage_support import storage_projects

project = pytest.fixture(storage_projects)


@pytest.fixture
def api(bound_db_factory, project) -> Generator[TestClient]:
    with router_test_client(
        materials_router.router,
        trash_router.router,
        session_factory=bound_db_factory,
        raise_server_exceptions=False,
    ) as client:
        yield client


def _seed_material(project_dir: Path, idx: int, *, with_locator: bool = False) -> MaterialRecord:
    mid = f"mat_{idx:016x}"
    rel = f"materials/images/{mid}.png"
    target = project_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    data = solid_png_bytes((idx % 250, (idx * 37) % 250, (idx * 73) % 250), size=(32, 32))
    target.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    now = datetime(2026, 12, 1, 12, 0, idx % 60, tzinfo=UTC)
    record = MaterialRecord(
        id=mid,
        scope="project",
        media_type="image",
        name=f"Shot {idx}",
        relative_path=rel,
        extension=".png",
        content_version_id=f"cv_{idx:016x}",
        content_digest=digest,
        size_bytes=len(data),
        width=32,
        height=32,
        source_kind="upload",
        created_at=now,
        updated_at=now,
    )
    if with_locator:
        SQLiteHistory(project_dir).put_media_locator(
            rel,
            digest=digest,
            extension=".png",
            stored=None,
            content_id=record.content_version_id,
        )
    return record


def test_batch_delete_preserves_order_handles_missing_duplicates_and_restores_from_trash(
    api: TestClient,
    project: ProjectManager,
):
    project_dir = project.get_project_path("demo")
    records = [_seed_material(project_dir, i, with_locator=True) for i in range(1, 5)]
    write_index(project_dir, records)
    expected_bytes = {r.id: (project_dir / r.relative_path).read_bytes() for r in records}

    missing_a = "mat_aaaaaaaaaaaaaaaa"
    missing_b = "mat_bbbbbbbbbbbbbbbb"
    response = api.post(
        "/api/v1/projects/demo/materials/batch-delete",
        json={"material_ids": [missing_a, records[2].id, records[0].id, records[2].id, missing_b]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["deleted"] == [records[2].id, records[0].id]
    assert body["missing"] == [missing_a, missing_b]
    assert len(body["trash_ids"]) == 2

    remaining_ids = [item.id for item in read_index(project_dir)]
    assert remaining_ids == [records[1].id, records[3].id]
    assert not (project_dir / records[0].relative_path).exists()
    assert not (project_dir / records[2].relative_path).exists()
    assert (project_dir / records[1].relative_path).is_file()
    assert (project_dir / records[3].relative_path).is_file()

    # Every deleted item is independently restorable from project trash.
    for trash_id, deleted_record in zip(body["trash_ids"], [records[2], records[0]], strict=True):
        restored = api.post(f"/api/v1/projects/demo/trash/{trash_id}/restore")
        assert restored.status_code == 200
        assert (project_dir / deleted_record.relative_path).read_bytes() == expected_bytes[deleted_record.id]

    assert {item.id for item in read_index(project_dir)} == {r.id for r in records}


def test_batch_delete_all_missing_is_noop(api: TestClient, project: ProjectManager):
    project_dir = project.get_project_path("demo")
    existing = _seed_material(project_dir, 1)
    write_index(project_dir, [existing])

    response = api.post(
        "/api/v1/projects/demo/materials/batch-delete",
        json={"material_ids": ["mat_1111111111111111", "mat_2222222222222222"]},
    )
    assert response.status_code == 200
    assert response.json() == {
        "deleted": [],
        "missing": ["mat_1111111111111111", "mat_2222222222222222"],
        "trash_ids": [],
    }
    assert read_index(project_dir) == [existing]
    assert project_trash.list_records(project_dir) == []


async def test_batch_delete_rolls_back_files_locators_trash_and_index_on_mid_batch_error(
    bound_db_factory,
    project: ProjectManager,
    monkeypatch: pytest.MonkeyPatch,
):
    project_dir = project.get_project_path("demo")
    first = _seed_material(project_dir, 10, with_locator=True)
    second = _seed_material(project_dir, 11, with_locator=True)
    write_index(project_dir, [first, second])

    first_bytes = (project_dir / first.relative_path).read_bytes()
    second_bytes = (project_dir / second.relative_path).read_bytes()
    real_record_deletion = project_trash.record_deletion
    calls = 0

    def fail_on_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated disk error on second material")
        return real_record_deletion(*args, **kwargs)

    monkeypatch.setattr(project_trash, "record_deletion", fail_on_second)

    with pytest.raises(OSError, match="simulated disk error"):
        await delete_project_materials_batch(project_dir, [first.id, second.id])

    assert (project_dir / first.relative_path).read_bytes() == first_bytes
    assert (project_dir / second.relative_path).read_bytes() == second_bytes
    assert [item.id for item in read_index(project_dir)] == [first.id, second.id]
    assert project_trash.list_records(project_dir) == []

    history = SQLiteHistory(project_dir)
    assert history.get_media_locator(first.relative_path) is not None
    assert history.get_media_locator(second.relative_path) is not None


async def test_batch_delete_legacy_bgm_updates_project_json_and_restores(
    bound_db_factory,
    project: ProjectManager,
):
    project_dir = project.get_project_path("demo")
    bgm_dir = project_dir / "bgm"
    bgm_dir.mkdir(exist_ok=True)
    audio_a = b"ID3-audio-a" * 8
    audio_b = b"ID3-audio-b" * 8
    (bgm_dir / "bgm-aaaaaaaa.mp3").write_bytes(audio_a)
    (bgm_dir / "bgm-bbbbbbbb.mp3").write_bytes(audio_b)

    project_json = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    project_json["bgm"] = {
        "bgm-aaaaaaaa": {
            "id": "bgm-aaaaaaaa",
            "name": "Track A",
            "file": "bgm/bgm-aaaaaaaa.mp3",
            "duration_us": 3_000_000,
            "integrated_lufs": -18.0,
            "gain_db": 2.0,
            "content_digest": hashlib.sha256(audio_a).hexdigest(),
            "uploaded_at": now.isoformat(),
        },
        "bgm-bbbbbbbb": {
            "id": "bgm-bbbbbbbb",
            "name": "Track B",
            "file": "bgm/bgm-bbbbbbbb.mp3",
            "duration_us": 4_000_000,
            "integrated_lufs": -15.0,
            "gain_db": -1.0,
            "content_digest": hashlib.sha256(audio_b).hexdigest(),
            "uploaded_at": now.isoformat(),
        },
    }
    (project_dir / "project.json").write_text(json.dumps(project_json, ensure_ascii=False, indent=2), encoding="utf-8")

    # Trigger legacy BGM registration into materials index.
    listed = materials.list_project_materials(project_dir)["items"]
    assert len(listed) == 2

    result = await delete_project_materials_batch(project_dir, [listed[0].id, listed[1].id])
    assert result["deleted"] == [listed[0].id, listed[1].id]
    assert result["missing"] == []
    assert len(result["trash_ids"]) == 2
    assert read_index(project_dir) == []
    updated_project = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
    assert updated_project["bgm"] == {}

    project_trash.restore(project_dir, result["trash_ids"][0])
    assert len(read_index(project_dir)) == 1
    restored_project = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
    assert len(restored_project["bgm"]) == 1
