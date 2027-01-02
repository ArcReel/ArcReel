"""Regression tests verifying batched SQLiteHistory reads on multi-item service paths."""

import hashlib
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest

from arcreel_catalog_core import DecisionFacts
from lib.artifacts.artifact_version_provenance import IMAGE_ARTIFACT_BASIS_FIELD
from lib.artifacts.version_manager import MediaEvaluationRecord, VersionManager
from lib.db.models.task import Task
from lib.project.asset_derivatives import derivative_artifact_id, derivative_resource_type
from lib.project.asset_views import VIEWS_FIELD, view_targets
from lib.project.project_manager import ProjectManager
from server.agent_runtime.wakeup_delivery import _attach_evaluations
from server.services.assets.global_library import _locate_sources
from server.services.media_evaluation.post_generation import (
    CommittedViewEntry,
    SavedMedia,
    snapshot_asset_view_pack,
)
from tests.factories import image_bytes

pytestmark = pytest.mark.sqlite_only


def _count_sqlite_connections(monkeypatch: pytest.MonkeyPatch) -> Mock:
    connect = Mock(wraps=sqlite3.connect)
    monkeypatch.setattr(sqlite3, "connect", connect)
    return connect


def _create_sqlite_project(tmp_path: Path) -> tuple[ProjectManager, Path, VersionManager]:
    pm = ProjectManager(tmp_path / "projects")
    pm.create_project("demo")
    pm.create_project_metadata("demo", "Demo", "Anime", "narration")
    root = pm.get_project_path("demo")
    vm = VersionManager(root)
    if not vm.sqlite.is_enabled():
        vm.enable_sqlite_history()
    return pm, root, vm


def test_attach_evaluations_batches_history_and_resolver_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_attach_evaluations reads all item and committed_view histories in one bulk SQLite call."""
    pm, _root, vm = _create_sqlite_project(tmp_path)
    src = tmp_path / "frame.png"
    src.write_bytes(image_bytes(11))

    items: list[dict] = []
    tasks: dict[str, dict] = {}
    for idx in range(1, 13):
        shot_id = f"E1S{idx:02d}"
        v1 = vm.add_version("storyboards", shot_id, f"shot {idx}", src)
        vm.set_evaluation(
            "storyboards",
            shot_id,
            v1,
            MediaEvaluationRecord(score=80 + (idx % 10), confidence=0.9, model="m"),
        )
        committed_views = []
        for slot_idx, slot in enumerate(("left", "right", "back")):
            view_id = f"Hero_{idx:02d}/{slot}"
            vv = vm.add_version("character_views", view_id, f"view {idx} {slot}", src)
            vm.set_evaluation(
                "character_views",
                view_id,
                vv,
                MediaEvaluationRecord(score=70 + slot_idx, confidence=0.85, model="m"),
            )
            committed_views.append(
                {"slot": slot, "resource_type": "character_views", "resource_id": view_id, "version": vv}
            )
        task_id = f"task-{idx:02d}"
        tasks[task_id] = {
            "task_id": task_id,
            "status": "succeeded",
            "eval_state": "recorded",
            "result": {
                "resource_type": "storyboards",
                "resource_id": shot_id,
                "version": v1,
                "file_path": f"storyboards/{shot_id}.png",
                "committed_views": committed_views,
            },
        }
        items.append(
            {
                "task_id": task_id,
                "artifact_key": None,
                "artifact_path": f"storyboards/{shot_id}.png",
            }
        )

    connect = _count_sqlite_connections(monkeypatch)
    _attach_evaluations(pm, "demo", items, tasks)

    # 12 primary resources + 36 committed views = 48 lookups must open at most 2 connections (1 bulk + 1 optional batch_inspect).
    assert connect.call_count <= 2, f"Expected <= 2 SQLite connections for 48 lookups, got {connect.call_count}"
    for idx, item in enumerate(items, start=1):
        assert item["evaluation"]["score"] == 80 + (idx % 10)
        assert item["evaluation"]["version"] == 1
        assert set(item["view_evaluations"]) == {"left", "right", "back"}
        assert item["view_evaluations"]["left"]["evaluation"]["score"] == 70
        assert item["view_evaluations"]["back"]["evaluation"]["score"] == 72


def test_locate_sources_batches_current_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_locate_sources fetches sheet, derivative, and view content IDs in a single SQLite connection."""
    pm, root, vm = _create_sqlite_project(tmp_path)
    pm.add_character("demo", "Alice", "Lead hero")
    png = image_bytes(23)

    sheet_rel = "characters/Alice.png"
    (root / sheet_rel).parent.mkdir(parents=True, exist_ok=True)
    (root / sheet_rel).write_bytes(png)
    vm.add_version("characters", "Alice", "sheet", root / sheet_rel)

    derivatives: dict[str, dict] = {}
    for d_idx in range(4):
        d_name = f"outfit_{d_idx}"
        d_rel = f"characters/derivatives/Alice/{d_name}.png"
        (root / d_rel).parent.mkdir(parents=True, exist_ok=True)
        (root / d_rel).write_bytes(png)
        vm.add_version(
            derivative_resource_type("character"),
            derivative_artifact_id("Alice", d_name),
            f"deriv {d_name}",
            root / d_rel,
        )
        derivatives[d_name] = {"description": f"Look {d_idx}", "character_sheet": d_rel}

    views_map: dict[str, str] = {}
    for target in view_targets("character", "Alice", None):
        (root / target.path).parent.mkdir(parents=True, exist_ok=True)
        (root / target.path).write_bytes(png)
        vm.add_version(target.resource_type, target.resource_id, f"view {target.view_slot}", root / target.path)
        views_map[target.view_slot] = target.path

    resource = {
        "description": "Lead hero",
        "character_sheet": sheet_rel,
        "derivatives": derivatives,
        VIEWS_FIELD: views_map,
    }

    connect = _count_sqlite_connections(monkeypatch)
    sheet, deriv_sources, audio_path, view_sources = _locate_sources(root, "character", "Alice", resource)

    assert connect.call_count == 1, f"Expected 1 SQLite connection for 8+ versioned files, got {connect.call_count}"
    assert audio_path is None
    assert sheet.path == root / sheet_rel
    assert sheet.content_version_id is not None
    assert len(deriv_sources) == 4
    assert all(src.content_version_id is not None for _n, _d, src in deriv_sources)
    assert len(view_sources) == len(views_map)
    assert all(src.content_version_id is not None for _v, src in view_sources)


async def test_saved_media_recorded_and_snapshot_asset_view_pack_batch_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SavedMedia.recorded() and snapshot_asset_view_pack() each use 1 SQLite connection across multi-view packs."""
    pm, root, vm = _create_sqlite_project(tmp_path)
    pm.add_character("demo", "Alice", "Lead hero")
    anchor_bytes = image_bytes(31)
    anchor_sha = hashlib.sha256(anchor_bytes).hexdigest()
    anchor_path = root / "characters" / "Alice.png"
    anchor_path.parent.mkdir(parents=True, exist_ok=True)
    anchor_path.write_bytes(anchor_bytes)
    vm.add_version("characters", "Alice", "front anchor", anchor_path)

    view_png = tmp_path / "view.png"
    view_png.write_bytes(image_bytes(37))
    targets = list(view_targets("character", "Alice", None))
    assert len(targets) >= 2

    entries: list[CommittedViewEntry] = []
    committed_views_payload: list[dict] = []
    for target in targets:
        ver = vm.add_version(
            target.resource_type,
            target.resource_id,
            f"view {target.view_slot}",
            view_png,
            **{
                IMAGE_ARTIFACT_BASIS_FIELD: {
                    "kind": "artifact-visual/asset-view",
                    "inputs": {
                        "description": "Lead hero",
                        "aspect_ratio": "1:1",
                        "source": anchor_sha,
                    },
                }
            },
        )
        entries.append(CommittedViewEntry(target.view_slot, target.resource_type, target.resource_id, ver))
        committed_views_payload.append(
            {
                "slot": target.view_slot,
                "resource_type": target.resource_type,
                "resource_id": target.resource_id,
                "version": ver,
            }
        )

    task = Task(
        task_id="view-pack-1",
        project_name="demo",
        task_type="character_view",
        media_type="image",
        resource_id="Alice",
        result_json={"committed_views": committed_views_payload},
    )
    media = SavedMedia(root, task, entries[0].resource_type, entries[0].resource_id, entries[0].version, None)

    connect = _count_sqlite_connections(monkeypatch)
    assert await media.recorded() is False
    assert connect.call_count == 1, f"Expected 1 SQLite connection for recorded(), got {connect.call_count}"

    connect.reset_mock()
    out_dir = tmp_path / "snap_out"
    out_dir.mkdir()
    snapshot = await snapshot_asset_view_pack(root, entries, out_dir, DecisionFacts(image_input=True))
    assert connect.call_count == 1, (
        f"Expected 1 SQLite connection for snapshot_asset_view_pack(), got {connect.call_count}"
    )
    assert len(snapshot.items) == len(entries)
    assert snapshot.anchor is not None
    assert snapshot.description == "Lead hero"
    assert snapshot.aspect_ratio == "1:1"

    # Mark all views recorded and confirm recorded() returns True in 1 SQLite connection.
    for entry in entries:
        vm.set_evaluation(
            entry.resource_type,
            entry.resource_id,
            entry.version,
            MediaEvaluationRecord(score=90, confidence=0.9, model="m"),
        )
    connect.reset_mock()
    assert await media.recorded() is True
    assert connect.call_count == 1, f"Expected 1 SQLite connection for recorded()==True, got {connect.call_count}"
