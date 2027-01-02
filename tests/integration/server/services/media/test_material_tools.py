import asyncio
import io
import os
import subprocess
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from arcreel_catalog_core import DecisionFacts
from lib.backends.decision_backends import BinaryAnswer, DecisionResponse, DecisionUsage, ScoreAnswer
from lib.db.models.task import Task
from lib.infra.ffmpeg import ffmpeg_executable
from lib.project.project_change_hints import register_project_change_listener
from lib.video_review import signals
from lib.video_runtime.decision import EffectiveDecisionTarget
from server.services import decision_service
from server.services.media_evaluation.post_generation import SavedMedia, evaluate_media
from server.services.runtime import CallerContext
from tests.fakes import use_project_manager
from tests.integration.server.agent_tool_support import ToolHarness, run_declared_tool
from tests.integration.server.services.tasks.generation_tasks_support import seed_real_task_project


@pytest.fixture
def library(tmp_path, bound_db_factory, monkeypatch):
    pm, root = seed_real_task_project(tmp_path, seed_files=False)
    use_project_manager(monkeypatch, pm)
    Image.new("RGB", (80, 50), "blue").save(root / "source.png")
    Image.new("RGB", (80, 50), "red").save(tmp_path / "other.png")
    (root / "link.png").symlink_to(tmp_path / "other.png")
    return ToolHarness("demo", pm.data_root, pm)


async def test_material_import_inspection_and_scope(library):
    async def call(tool, **kwargs):
        return await run_declared_tool(tool, library, kwargs)

    for path in ["/etc/passwd", "link.png", "../other.png", str(library.data_root / "other.png")]:
        assert (await call("import_material", local_path=path)).problem
    assert (await call("import_material", local_path="source.png", upload_ticket="a" * 32)).problem
    for name in ["Beta", "Alpha"]:
        item = await call("import_material", local_path="source.png", name=name)
        assert not item.problem
    key = item.value.id
    await call("manage_material", action="favorite", material_id=key, favorite=True)
    page = (await call("list_materials", sort="name", offset=1, limit=1)).value
    assert page["total"] == 2
    assert page["items"][0].name == "Beta"
    page = (
        await call(
            "list_materials",
            favorite=True,
            q="alp",
            media_type="image",
            source_kind="import",
            since=datetime.now(UTC) - timedelta(minutes=1),
        )
    ).value
    assert [m.id for m in page["items"]] == [key]
    promoted = await call("manage_material", action="promote_to_global", material_id=key)
    global_id = promoted.value.id
    page = (await call("list_materials", scope="global", q="Alpha", limit=1)).value
    assert page["total"] == 1
    assert page["items"][0].id == global_id
    assert (await call("list_materials", scope="global", offset=1)).value["items"] == []
    for action in ["delete", "overwrite", "rename"]:
        assert (await call("manage_material", scope="global", action=action, material_id=global_id, name="X")).problem
    assert (await call("list_materials", project="other")).problem
    adopted = await call("manage_material", action="adopt_global", material_id=global_id)
    assert adopted.value.id not in (key, global_id)
    material = {"kind": "material", "scope": "project", "material_id": key}
    single = (await call("inspect_media", targets=[material])).value
    assert Image.open(io.BytesIO(single.images[0].data)).size == (80, 50)
    many = (
        await call(
            "inspect_media", targets=[material, {"kind": "path", "relative_path": "source.png"}], mode="contact_sheet"
        )
    ).value
    assert [row["index"] for row in many.items] == [1, 2]
    assert len(many.images) == 1
    assert Image.open(io.BytesIO(many.images[0].data)).width > 160
    for path in ["../other.png", "link.png", "/etc/passwd"]:
        blocked = await call("inspect_media", targets=[{"kind": "path", "relative_path": path}])
        assert not blocked.value.images
        assert blocked.value.items[0]["status"] == "unreadable"
    root = library.project_path
    (root / "storyboards").mkdir(exist_ok=True)
    (root / "storyboards/scene_E1S01.png").write_bytes((root / "source.png").read_bytes())
    sources = (
        await call("list_materials", scope="project_sources", source_category="storyboard", limit=1, q="E1S01")
    ).value
    assert sources["items"][0]["read_only"]
    assert (await call("list_materials", scope="project_sources", since=datetime.now(UTC) + timedelta(hours=1))).value[
        "total"
    ] == 0
    target = {"kind": "target", "resource_type": "storyboard", "resource_id": "E1S01"}
    targets = [material, target, {"kind": "path", "relative_path": "source.png"}]
    embedded = (await call("inspect_media", targets=targets)).value
    assert [row["relative_path"] for row in embedded.items[:2]] == [
        item.value.relative_path,
        "storyboards/scene_E1S01.png",
    ]
    external = ToolHarness("demo", library.data_root, library.pm, caller=CallerContext("default", "mcp"))
    remote = (await run_declared_tool("inspect_media", external, {"targets": targets})).value
    assert [row["status"] for row in remote.items] == ["ok"] * 3
    assert all("relative_path" not in row and "relative_path" not in row["target"] for row in remote.items)
    saved = await call("manage_material", action="save_from_target", resource_type="storyboard", resource_id="E1S01")
    assert saved.value.source_kind == "saved_from_target"
    renamed = await call("manage_material", action="rename", material_id=saved.value.id, name="Updated")
    assert renamed.value.name == "Updated"
    applied = await call(
        "manage_material", action="apply_to_target", material_id=key, target={"target_kind": "style_reference"}
    )
    assert not applied.problem
    sources_seen = []
    unsubscribe = register_project_change_listener(lambda name, source, paths: sources_seen.append(source))
    try:
        deletion = await call("delete_project_file", path=saved.value.relative_path)
    finally:
        unsubscribe()
    assert set(sources_seen) == {"worker"}
    assert deletion.value["record"]["object"]["kind"] == "project_material"
    assert not (root / saved.value.relative_path).exists()


async def test_delete_with_unreadable_material_index_returns_problem(library):
    (library.project_path / "materials/index.json").mkdir(parents=True)
    outcome = await run_declared_tool("delete_project_file", library, {"path": "materials/images/a.png"})
    assert outcome.problem.code == "internal_error"


@pytest.fixture
def clip(library):
    path = library.project_path / "clip.mp4"
    subprocess.run(
        [
            ffmpeg_executable(),
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=black:s=160x90:r=24:d=1",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=1",
            "-shortest",
            str(path),
        ],
        check=True,
    )
    return {"targets": [{"kind": "path", "relative_path": "clip.mp4"}]}


async def test_auto_packs_only_multiple_images_and_respects_edge_limits(library, clip):
    await asyncio.to_thread(Image.new("RGB", (2000, 1000), "red").save, library.project_path / "large.png")
    image = {"kind": "path", "relative_path": "large.png"}
    mixed = (await run_declared_tool("inspect_media", library, {"targets": [image, *clip["targets"]]})).value
    assert len(mixed.images) == 2
    assert Image.open(io.BytesIO(mixed.images[0].data)).size == (1280, 640)
    assert mixed.items[0]["width"] == 2000

    many = (await run_declared_tool("inspect_media", library, {"targets": [image] * 16})).value
    assert len(many.images) == 1
    assert max(Image.open(io.BytesIO(many.images[0].data)).size) <= 1600
    full = (await run_declared_tool("inspect_media", library, {"targets": [image] * 2, "mode": "full"})).value
    assert len(full.images) == 2
    assert Image.open(io.BytesIO(full.images[0].data)).size == (1800, 900)


async def test_signals_only_returns_metadata_without_images(library, clip):
    args = {"targets": [*clip["targets"], {"kind": "path", "relative_path": "source.png"}], "mode": "signals_only"}
    result = (await run_declared_tool("inspect_media", library, args)).value
    assert len(result.images) == 0
    video, image = result.items
    assert video["signals"]["black"]
    assert video["signals"]["audio_state"] == "sound"
    assert video["duration_seconds"] == pytest.approx(1)
    assert (video["width"], video["height"]) == (160, 90)
    assert "timestamps_seconds" not in video
    assert (image["width"], image["height"]) == (80, 50)


async def test_many_cuts_stay_within_one_video_sheet(library, clip, monkeypatch):
    cuts = tuple(i / 24 for i in range(1, 24))
    monkeypatch.setattr(signals, "detect_signals", AsyncMock(return_value=signals.VideoSignals(1, (), (), cuts)))
    result = (await run_declared_tool("inspect_media", library, {**clip, "detect_signals": True})).value
    assert len(result.items[0]["signals"]["cuts"]) == 23
    assert len(result.items[0]["timestamps_seconds"]) == 6
    assert len(result.images) == 1
    assert max(Image.open(io.BytesIO(result.images[0].data)).size) <= 1600


async def test_video_signal_cache_shared_by_snapshots_and_tools(library, clip, tmp_path, monkeypatch):
    detection_runs = AsyncMock(wraps=signals.run_with_deadline)
    monkeypatch.setattr(signals, "run_with_deadline", detection_runs)
    item = (await run_declared_tool("import_material", library, {"local_path": "clip.mp4"})).value
    task = Task(media_type="video")
    media = SavedMedia(library.project_path, task, "", item.id, 1, item)
    target = EffectiveDecisionTarget("p", "m", "e", DecisionFacts(video_input=True, audio_input=True))
    service = AsyncMock()
    service.current_target.return_value = target
    monkeypatch.setattr(decision_service, "active", service)
    service.decide.return_value = DecisionResponse({"integrity": ScoreAnswer(4)}, DecisionUsage())
    for name in ("first.mp4", "retry.mp4"):
        path = tmp_path / name
        grounding = await media.snapshot(path, target.capabilities)
        record = await evaluate_media(
            service, target, path, video=True, grounding=grounding, task=task, mark_sending=AsyncMock(return_value=True)
        )
        assert record
        assert record.coverage
        assert record.coverage["audio_state"] == "sound"
    detection_runs.assert_awaited_once()

    service.decide.return_value = DecisionResponse({"t1_plot": BinaryAnswer(0.9)}, DecisionUsage())
    targets = [{"kind": "material", "material_id": item.id}]
    questions = {"plot": {"kind": "binary", "instructions": "Is the screen black?"}}
    for _ in range(2):
        evaluated = await run_declared_tool("evaluate_media", library, {"targets": targets, "questions": questions})
        inspected = await run_declared_tool("inspect_media", library, {"targets": targets, "detect_signals": True})
        assert evaluated.value["items"][0]["signals"] == inspected.value.items[0]["signals"]
    detection_runs.assert_awaited_once()

    source = library.project_path / item.relative_path
    stat = await asyncio.to_thread(source.stat)
    await asyncio.to_thread(os.utime, source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
    await run_declared_tool("inspect_media", library, {"targets": targets, "detect_signals": True})
    assert detection_runs.await_count == 2


async def test_video_timestamps_and_optional_signals(library, clip):
    auto = (await run_declared_tool("inspect_media", library, clip)).value
    assert auto.images
    assert len(auto.items[0]["timestamps_seconds"]) == 6
    assert "signals" not in auto.items[0]
    single = (await run_declared_tool("inspect_media", library, {**clip, "frames": 1})).value
    assert len(single.items[0]["timestamps_seconds"]) == 1
    args = {**clip, "timestamps_seconds": [0, 0.5], "detect_signals": True}
    detected = (await run_declared_tool("inspect_media", library, args)).value
    row = detected.items[0]
    assert row["timestamps_seconds"] == [0, 0.5]
    assert (row["width"], row["height"], row["has_audio"]) == (160, 90, True)
    assert row["duration_seconds"] == pytest.approx(1)
    assert row["signals"]["black"]
    assert {"freeze", "cuts"} <= row["signals"].keys()


async def test_signal_failure_still_returns_video_sheet(library, clip, monkeypatch):
    async def fail(*args):
        raise RuntimeError("filter error")

    monkeypatch.setattr(signals, "detect_signals", fail)
    args = {**clip, "detect_signals": True}
    result = (await run_declared_tool("inspect_media", library, args)).value
    assert result.images
    assert result.items[0]["status"] == "ok"
    assert result.items[0]["signal_warning"]


@pytest.mark.parametrize("target", ["image_edits", "narration_audio", "asset_sheets"])
async def test_formal_generation_options_and_replay(target, tmp_path, bound_db_factory, monkeypatch):
    from lib.config.service import ConfigService
    from lib.generation.generation_queue import GenerationQueue
    from tests.integration.server.services.tasks.generation_tasks_support import seed_current_storyboard

    script = {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": "E1S01",
                "novel_text": "夜色深沉。",
                "duration_seconds": 4,
                "characters_in_segment": [],
                "scenes": [],
                "props": [],
                "image_prompt": "moon",
                "generated_assets": {},
            }
        ],
    }
    pm, root = seed_real_task_project(
        tmp_path, script=script, project_overrides={"narration_voice": "male-qn-qingse", "narration_speed": 1.0}
    )
    use_project_manager(monkeypatch, pm)
    queue = GenerationQueue(session_factory=bound_db_factory, project_manager=pm)
    harness = ToolHarness("demo", pm.data_root, pm, queue=queue, caller=CallerContext("default", "session_mcp"))
    async with bound_db_factory() as db:
        for provider in ("agnes", "minimax"):
            await ConfigService(db).set_provider_config(provider, "api_key", "test")
        await db.commit()
    args = {"target": target, "model": "agnes/agnes-image-2.5-flash", "client_request_id": "try-1", "count": 2}
    if target == "image_edits":
        Image.new("RGB", (160, 90), "blue").save(root / "storyboards/scene_E1S01.png")
        seed_current_storyboard(root)
        args.update(episode_id=1, resource_type="storyboard", edits=[{"id": "E1S01", "instruction": "more light"}])
    elif target == "asset_sheets":
        Image.new("RGB", (160, 90), "blue").save(root / "ref.png")
        ref = await run_declared_tool("import_material", harness, {"local_path": "ref.png"})
        args.update(unit_ids=["character/Alice"], force=True, extra_ref_material_ids=[ref.value.id])
    else:
        args.update(episode_id=1, model="minimax/speech-2.8-hd")
    quote = await run_declared_tool("estimate_generation", harness, args)
    assert not quote.problem, quote
    assert quote.value["total_calls"] == 2, quote.value
    assert quote.value["items"]
    assert not quote.value["blocked"]
    submitted = await run_declared_tool("submit_generation", harness, args)
    assert not submitted.problem, submitted
    batch = submitted.value
    assert len(batch.members) == 2, batch
    task = await queue.get_task(batch.members[0].task_id)
    assert task["payload"]["generation_options"]["model"] == args["model"]
    assert (await run_declared_tool("submit_generation", harness, args)).value.batch_id == batch.batch_id


async def test_scene_view_material_can_be_applied_discovered_and_inspected(library):
    library.pm.upsert_assets("demo", "scenes", {"客厅": {"derivatives": {"反打": {"description": "面朝门口"}}}})
    imported = await run_declared_tool("import_material", library, {"local_path": "source.png"})
    applied = await run_declared_tool(
        "manage_material",
        library,
        {
            "action": "apply_to_target",
            "material_id": imported.value.id,
            "target": {
                "target_kind": "asset_sheet",
                "asset_type": "scene",
                "asset_name": "客厅",
                "derivative_name": "反打",
            },
        },
    )
    assert applied.problem is None
    sources = await run_declared_tool(
        "list_materials", library, {"scope": "project_sources", "source_category": "asset_sheet", "q": "客厅/反打"}
    )
    [current] = [row for row in sources.value["items"] if row["current"]]
    assert current["relative_path"] == "scenes/derivatives/客厅/反打.png"
    assert current["resource_type"] == "scene_derivatives"
    inspected = await run_declared_tool(
        "inspect_media",
        library,
        {"targets": [{"kind": "target", "resource_type": "scene_derivative", "resource_id": "客厅/反打"}]},
    )
    assert inspected.value.images


@pytest.mark.parametrize("scope", ["project", "global"])
async def test_owned_materials_reject_blank_source_category(library, scope):
    outcome = await run_declared_tool("list_materials", library, {"scope": scope, "source_category": "  "})
    assert outcome.problem
    assert outcome.problem.code == "invalid_request"
