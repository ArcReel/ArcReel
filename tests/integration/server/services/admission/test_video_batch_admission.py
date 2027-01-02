"""Web 与 Agent 共用的整批准入判定适配层：分镜图生视频与参考生视频的当前状态判定。"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifest, ProjectArtifactManifestAdapter
from lib.generation.generation_result import GenerationAction, GenerationSelectionMode
from lib.script.reference_video.request_projection import ReferenceRequestOptions
from server.services.admission import video_batch_admission as admission_mod
from server.services.admission.video_batch_admission import admit_reference_video_batch, admit_storyboard_video_batch
from tests.factories import activate_reference_project, make_video_request_facts
from tests.fakes import use_active_tasks_lookup, use_reference_projection

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _stub_state(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _active(**_kwargs):
        return []

    use_active_tasks_lookup(monkeypatch, _active)


def _project_with_claimed_sheet(tmp_path: Path) -> dict[str, Any]:
    (tmp_path / "characters").mkdir()
    (tmp_path / "characters" / "张三.png").write_bytes(b"image")
    return activate_reference_project(
        tmp_path, {"characters": {"张三": {"description": "x", "character_sheet": "characters/张三.png"}}}
    )


async def test_reference_admission_judges_the_whole_batch_on_one_manifest_snapshot(
    monkeypatch, tmp_path: Path, set_video_request_facts
):
    """一批单元在同一份清单快照上判定：中途清单被替换（认领被撤），后面的单元仍按批开始时的结论。"""
    _stub_state(monkeypatch)
    set_video_request_facts(
        make_video_request_facts(
            route="reference_video", generation_type="r2v", supported_durations=(9,), allowed_durations=(9,)
        )
    )
    project = _project_with_claimed_sheet(tmp_path)
    units = [
        {"unit_id": "E1U1", "text": "镜头1：@[张三] 推门", "duration_seconds": 9},
        {"unit_id": "E1U2", "text": "镜头2：@[张三] 回头", "duration_seconds": 9},
    ]
    project_unit = admission_mod.project_reference_unit_request

    async def _project_then_replace_manifest(**kwargs):
        projection = await project_unit(**kwargs)
        await asyncio.to_thread(
            lambda: ArtifactManifest(ProjectArtifactManifestAdapter(tmp_path)).forget_entry_transactionally(
                ArtifactKey.asset_sheet("character", "张三")
            )
        )
        return projection

    use_reference_projection(monkeypatch, _project_then_replace_manifest)

    admission = await admit_reference_video_batch(
        project_name="demo",
        project=project,
        project_path=tmp_path,
        script={"episode": 1, "generation_mode": "reference_video", "video_units": units},
        script_file="scripts/episode_1.json",
        units=units,
        request_options=ReferenceRequestOptions(),
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
        confirmed_request_durations={"E1U1": 9, "E1U2": 9},
    )

    assert [(ticket.projection["hydrated_capability"], ticket.problems) for ticket in admission.tickets] == [
        ("r2v", ()),
        ("r2v", ()),
    ]


@pytest.mark.parametrize("duration", [8, None])
async def test_end_frame_duration_is_refused_without_changing_selected_seconds(monkeypatch, duration):
    _stub_state(monkeypatch)

    async def facts(*_args, **kwargs):
        assert kwargs["uses_end_frame"] is True
        return make_video_request_facts(
            supported_durations=(4, 6, 8),
            allowed_durations=(4, 6),
            excluded_durations=((8, "end_frame"),),
        )

    monkeypatch.setattr(admission_mod, "read_video_request_facts", facts)
    item = {"duration_seconds": duration, "end_frame_image": "end_frames/E1S01.png"}
    result = await admit_storyboard_video_batch(
        project_name="demo",
        project={"default_duration": 8},
        script_file="episode_1.json",
        items=[("E1S01", item)],
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
        video_request_facts=make_video_request_facts(),
    )
    assert not result.admitted
    problem = result.tickets[0].problems[0]
    assert problem.code == "video_duration_end_frame_not_supported"
    assert problem.params["duration"] == 8
    assert problem.action == GenerationAction.FIX_INPUT
    assert item["duration_seconds"] == duration


async def test_admit_reference_video_batch_memoizes_video_price_source_per_model(
    monkeypatch, tmp_path: Path, set_video_request_facts
):
    """20 个共享同一 (provider_id, model_id) 的单元预览只加载一次 VideoPriceSource。"""
    _stub_state(monkeypatch)
    set_video_request_facts(
        make_video_request_facts(
            provider_id="ark",
            model_id="doubao-seedance-2-0-260128",
            route="reference_video",
            generation_type="i2v",
            supported_durations=(5,),
            allowed_durations=(5,),
        )
    )
    project = activate_reference_project(tmp_path, {"characters": {}})
    units = [{"unit_id": f"E1U{i:02d}", "text": f"镜头 {i} 推进", "duration_seconds": 5} for i in range(1, 21)]

    load_calls = 0
    real_load = admission_mod.load_video_price_source

    async def counted_load(session, provider_id, model_id):
        nonlocal load_calls
        load_calls += 1
        return await real_load(session, provider_id, model_id)

    monkeypatch.setattr(admission_mod, "load_video_price_source", counted_load)

    admission = await admit_reference_video_batch(
        project_name="demo",
        project=project,
        project_path=tmp_path,
        script={"episode": 1, "generation_mode": "reference_video", "video_units": units},
        script_file="scripts/episode_1.json",
        units=units,
        request_options=ReferenceRequestOptions(),
        operation="generate_videos",
        selection=GenerationSelectionMode.EXPLICIT,
        preview=True,
    )

    assert len(admission.tickets) == 20
    assert load_calls == 1
    assert all(ticket.request_cost is not None for ticket in admission.tickets)


async def test_storyboard_external_image_problem_has_localized_guidance(monkeypatch):
    from unittest.mock import AsyncMock

    from lib.i18n import _

    _stub_state(monkeypatch)
    monkeypatch.setattr(admission_mod, "_storyboard_external_url_slots", AsyncMock(return_value={"start_image"}))
    result = await admit_storyboard_video_batch(
        project_name="demo",
        project={},
        script_file="episode_1.json",
        items=[("E1S01", {"duration_seconds": 5})],
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
        video_request_facts=make_video_request_facts(),
    )
    problem = next(p for p in result.tickets[0].problems if p.code == "external_image_supply_unavailable")
    assert problem.detail == _("external_image_supply_unavailable")
    assert problem.action == GenerationAction.CONFIGURE_PROVIDER
