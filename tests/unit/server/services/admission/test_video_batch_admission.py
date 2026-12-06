"""Web 与 Agent 共用的整批准入判定适配层：分镜图生视频与参考生视频的当前状态判定。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifest, ProjectArtifactManifestAdapter
from lib.generation.batch_admission import BatchAdmissionDecision
from lib.generation.generation_result import GenerationAction, GenerationProblemCode, GenerationSelectionMode
from lib.generation.video_request_facts import VideoRequestFactsFailure
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from lib.script.reference_video.request_projection import ReferenceRequestOptions
from lib.script.reference_video.unit_capabilities import evaluate_reference_unit_capabilities
from server.services.admission import video_batch_admission as admission_mod
from server.services.admission.video_batch_admission import admit_reference_video_batch, admit_storyboard_video_batch
from server.services.tasks.video_caps import reference_request_facts_lookup
from tests.factories import activate_reference_project, make_video_request_facts
from tests.fakes import use_active_tasks_lookup, use_reference_projection

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _stub_state(
    monkeypatch: pytest.MonkeyPatch,
    *,
    active: list[dict[str, Any]] | None = None,
) -> list[str]:
    probes: list[str] = []

    async def _active(**_kwargs):
        probes.append("active_tasks")
        return list(active or [])

    use_active_tasks_lookup(monkeypatch, _active)
    return probes


async def test_storyboard_admission_consults_only_active_tasks(monkeypatch, tmp_path: Path):
    """分镜图生视频的档位由执行期按剧本取，整批准入唯一查询的状态是在途任务冲突。"""

    probes = _stub_state(monkeypatch)

    admission = await admit_storyboard_video_batch(
        project_name="demo",
        project={},
        script_file="episode_1.json",
        items=[("E1S01", {"duration_seconds": 4}), ("E1S02", {})],
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
        video_request_facts=make_video_request_facts(),
    )

    assert admission.decision is BatchAdmissionDecision.ADMITTED
    assert admission.unit_ids == ("E1S01", "E1S02")
    assert probes == ["active_tasks"]


async def test_storyboard_facts_failure_blocks_each_target_with_code_params_and_action(monkeypatch, tmp_path: Path):
    """分镜路线只有一个桶：事实失败时每个目标都带同一问题码、参数与修复指引，不塌成一句通用错误。"""
    _stub_state(monkeypatch)
    failure = VideoRequestFactsFailure(
        "video_supported_durations_incompatible",
        (("provider", "gemini-aistudio"), ("model", "veo-3.1"), ("resolution", "1080p"), ("capability", "i2v")),
    )
    admission = await admit_storyboard_video_batch(
        project_name="demo",
        project={},
        script_file="episode_1.json",
        items=[("E1S01", {}), ("E1S02", {})],
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
        video_request_facts=failure,
    )
    assert [ticket.unit_id for ticket in admission.tickets] == ["E1S01", "E1S02"]
    for ticket in admission.tickets:
        assert [(problem.code, problem.action, problem.params) for problem in ticket.problems] == [
            (failure.code, GenerationAction.CONFIGURE_PROVIDER, failure.parameters())
        ]


async def test_an_active_task_conflicts_before_anything_is_projected(monkeypatch, tmp_path: Path):
    """在途任务是整批的前置冲突：占用中的 unit 不再解析，也不让整批入队。"""

    _stub_state(monkeypatch, active=[{"resource_id": "E1U1", "id": "task-1", "status": "queued"}])
    projected: list[str] = []

    async def _project(**kwargs):
        projected.append(kwargs["unit"]["unit_id"])
        raise AssertionError("occupied units must not be projected")

    use_reference_projection(monkeypatch, _project)

    admission = await admit_reference_video_batch(
        project_name="demo",
        project={},
        project_path=tmp_path,
        script={"video_units": []},
        script_file="episode_1.json",
        units=[{"unit_id": "E1U1", "text": "镜头"}],
        request_options=ReferenceRequestOptions(),
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
    )

    assert projected == []
    assert admission.decision is BatchAdmissionDecision.BLOCKED
    problem = admission.tickets[0].problems[0]
    assert problem.code == GenerationProblemCode.ACTIVE_TASK_CONFLICT
    assert problem.action is GenerationAction.WAIT_FOR_TASK
    assert problem.params["task_id"] == "task-1"


async def test_a_unit_that_cannot_be_enqueued_is_refused_with_its_own_code(monkeypatch, tmp_path: Path):
    _stub_state(monkeypatch)

    async def _project(**_kwargs):
        raise AssertionError("unenqueueable units must not be projected")

    use_reference_projection(monkeypatch, _project)

    def _reject(_unit):
        raise ValueError("正文为空")

    admission = await admit_reference_video_batch(
        project_name="demo",
        project={},
        project_path=tmp_path,
        script={"video_units": []},
        script_file="episode_1.json",
        units=[{"unit_id": "E1U1"}],
        request_options=ReferenceRequestOptions(),
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
        spec_check=_reject,
    )

    assert admission.decision is BatchAdmissionDecision.BLOCKED
    assert admission.tickets[0].problems[0].code == GenerationProblemCode.UNIT_REQUEST_INVALID


async def test_text_only_unit_on_image_only_model_blocks_the_whole_batch(monkeypatch, tmp_path: Path):
    from tests.fakes import fake_reference_request_projector

    _stub_state(monkeypatch)

    use_reference_projection(monkeypatch, fake_reference_request_projector(durations=(3,), text_to_video=False))

    admission = await admit_reference_video_batch(
        project_name="demo",
        project={},
        project_path=tmp_path,
        script={"video_units": []},
        script_file="episode_1.json",
        units=[
            {"unit_id": "E1U1", "text": "空镜头一", "duration_seconds": 3},
            {"unit_id": "E1U2", "text": "空镜头二", "duration_seconds": 3},
        ],
        request_options=ReferenceRequestOptions(),
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
    )

    assert admission.decision is BatchAdmissionDecision.BLOCKED
    assert [ticket.problems[0].code for ticket in admission.tickets] == [
        "video_capability_missing_t2v",
        "video_capability_missing_t2v",
    ]


async def test_reference_facts_failure_keeps_action_for_each_unit(monkeypatch, tmp_path: Path, set_video_request_facts):
    _stub_state(monkeypatch)
    failure = VideoRequestFactsFailure(
        "video_capability_reference_unavailable", (("provider", "ark"), ("model", "removed"))
    )
    set_video_request_facts(failure)
    project = {"schema_version": CURRENT_PROJECT_SCHEMA_VERSION}
    (tmp_path / "project.json").write_text(json.dumps(project), encoding="utf-8")
    admission = await admit_reference_video_batch(
        project_name="demo",
        project=project,
        project_path=tmp_path,
        script={"video_units": []},
        script_file="episode_1.json",
        units=[
            {"unit_id": "E1U1", "text": "空镜头一", "duration_seconds": 4},
            {"unit_id": "E1U2", "text": "空镜头二", "duration_seconds": 4},
        ],
        request_options=ReferenceRequestOptions(),
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
    )
    assert [ticket.unit_id for ticket in admission.tickets] == ["E1U1", "E1U2"]
    for ticket in admission.tickets:
        assert [(p.code, p.action) for p in ticket.problems] == [(failure.code, GenerationAction.CONFIGURE_PROVIDER)]


async def test_reference_bucket_failure_blocks_only_its_units_and_withholds_the_healthy_bucket(
    monkeypatch, tmp_path: Path
):
    """i2v 桶解析不出、r2v 桶健康：无图单元带自己的问题码阻断，有图单元本身通过，整批只因前者受阻。"""
    from tests.fakes import fake_reference_request_facts, fake_reference_request_projector

    _stub_state(monkeypatch)
    (tmp_path / "characters").mkdir()
    (tmp_path / "characters" / "a.png").write_bytes(b"\x89PNG")
    project = {"generation_mode": "reference_video", "characters": {"阿离": {"character_sheet": "characters/a.png"}}}
    failure = VideoRequestFactsFailure(
        "reference_supported_durations_incompatible",
        (("provider", "gemini-aistudio"), ("model", "veo-3.1"), ("resolution", "4k")),
    )

    use_reference_projection(
        monkeypatch,
        fake_reference_request_projector(
            request_facts=fake_reference_request_facts(durations=(4,), failures={"i2v": failure})
        ),
    )

    admission = await admit_reference_video_batch(
        project_name="demo",
        project=project,
        project_path=tmp_path,
        script={"video_units": []},
        script_file="episode_1.json",
        units=[
            {"unit_id": "E1U1", "text": "@[阿离] 走入画面。", "duration_seconds": 4},
            {"unit_id": "E1U2", "text": "空镜头。", "duration_seconds": 4},
        ],
        request_options=ReferenceRequestOptions(),
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
    )

    assert admission.decision is BatchAdmissionDecision.BLOCKED
    tickets = {ticket.unit_id: ticket for ticket in admission.tickets}
    assert tickets["E1U1"].admitted
    assert tickets["E1U1"].problems == ()
    assert [(p.code, p.action, p.params) for p in tickets["E1U2"].problems] == [
        (failure.code, GenerationAction.CONFIGURE_PROVIDER, {"capability": "i2v", **failure.parameters()})
    ]
    withheld = admission.withheld_problem_for(tickets["E1U1"])
    assert withheld is not None
    assert (withheld.code, withheld.params) == (
        GenerationProblemCode.BATCH_ADMISSION_WITHHELD,
        {"blocked_unit_ids": ["E1U2"]},
    )
    assert admission.withheld_problem_for(tickets["E1U2"]) is None


async def test_extra_tickets_join_the_same_verdict(monkeypatch, tmp_path: Path):
    """调用方在准入前就判死的目标（不存在的 ID、坏 unit）与本批共用一个结论。"""

    from lib.generation.batch_admission import refused_ticket

    _stub_state(monkeypatch)

    async def _project(**kwargs):
        class _Projection:
            unit_id = kwargs["unit"]["unit_id"]
            blocking_problems: tuple[object, ...] = ()
            cost = None
            planned_duration = 4
            request_duration = None

            def to_advisory_payload(self):
                return {"allowed": True, "unit_id": self.unit_id, "problems": []}

        return _Projection()

    use_reference_projection(monkeypatch, _project)

    admission = await admit_reference_video_batch(
        project_name="demo",
        project={},
        project_path=tmp_path,
        script={"video_units": []},
        script_file="episode_1.json",
        units=[{"unit_id": "E1U1", "text": "镜头"}],
        request_options=ReferenceRequestOptions(),
        operation="generate_videos",
        selection=GenerationSelectionMode.EXPLICIT,
        extra_tickets=[
            refused_ticket(
                "E9U9",
                code=GenerationProblemCode.UNIT_NOT_FOUND,
                detail="unit E9U9 不在 video_units 中",
                action=GenerationAction.FIX_INPUT,
            )
        ],
    )

    assert admission.decision is BatchAdmissionDecision.BLOCKED
    assert admission.unit_ids == ("E9U9", "E1U1")


def _activated_project_with_unclaimed_sheet(tmp_path: Path) -> dict[str, Any]:
    """已激活产物清单的项目：张三的图由补录认领；李四的图在盘上、路径已登记，但清单从未认领。"""
    (tmp_path / "characters").mkdir()
    (tmp_path / "characters" / "张三.png").write_bytes(b"image")
    project = activate_reference_project(
        tmp_path, {"characters": {"张三": {"description": "x", "character_sheet": "characters/张三.png"}}}
    )
    project["characters"]["李四"] = {"description": "y", "character_sheet": "characters/李四.png"}
    (tmp_path / "characters" / "李四.png").write_bytes(b"image")
    (tmp_path / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    return project


async def test_admission_buckets_an_unclaimed_sheet_like_the_canvas_and_blocks(
    monkeypatch, tmp_path: Path, set_video_request_facts
):
    """整批准入与画布逐单元结论同判据：图在盘上但清单未认领的单元两侧都落 i2v，准入阻断而非按 r2v 放行。"""
    _stub_state(monkeypatch)

    set_video_request_facts(
        {
            "i2v": make_video_request_facts(
                route="reference_video", generation_type="i2v", supported_durations=(5, 10), allowed_durations=(5, 10)
            ),
            "r2v": make_video_request_facts(
                route="reference_video", generation_type="r2v", supported_durations=(9,), allowed_durations=(9,)
            ),
        }
    )
    project = _activated_project_with_unclaimed_sheet(tmp_path)
    units = [
        {"unit_id": "E1U1", "text": "镜头1：@[张三] 推门", "duration_seconds": 9},
        {"unit_id": "E1U2", "text": "镜头2：@[李四] 回头", "duration_seconds": 9},
    ]
    script = {"episode": 1, "generation_mode": "reference_video", "video_units": units}

    admission = await admit_reference_video_batch(
        project_name="demo",
        project=project,
        project_path=tmp_path,
        script=script,
        script_file="scripts/episode_1.json",
        units=units,
        request_options=ReferenceRequestOptions(),
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
        confirmed_request_durations={"E1U1": 9, "E1U2": 9},
    )
    capabilities = await evaluate_reference_unit_capabilities(
        project, tmp_path, units, request_facts=reference_request_facts_lookup(project)
    )

    assert admission.decision is BatchAdmissionDecision.BLOCKED
    claimed, unclaimed = admission.tickets
    assert (claimed.projection["hydrated_capability"], claimed.problems) == ("r2v", ())
    assert unclaimed.projection["hydrated_capability"] == "i2v"
    assert [problem.code for problem in unclaimed.problems][:2] == [
        "reference_asset_missing",
        "reference_capability_changed",
    ]
    assert [capability.generation_type for capability in capabilities] == ["r2v", "i2v"]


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
    project = _activated_project_with_unclaimed_sheet(tmp_path)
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


async def test_reference_admission_is_identical_for_tts_and_post_production_projects(
    monkeypatch, tmp_path: Path, set_video_request_facts
):
    """旁白交付方式不影响视频请求：同一批单元在 use_tts 与 post_production 项目下取档、确认与报价坐标一致。"""
    _stub_state(monkeypatch)
    set_video_request_facts(
        make_video_request_facts(
            route="reference_video", generation_type="i2v", supported_durations=(4, 8), allowed_durations=(4, 8)
        )
    )
    units = [
        {"unit_id": "E1U1", "text": "镜头1：海面\n{旁白正文。}", "duration_seconds": 5},
        {"unit_id": "E1U2", "text": "镜头2：灯塔", "duration_seconds": 4},
    ]
    script = {"episode": 1, "video_units": units}

    async def _payload(narration_delivery: str) -> dict[str, Any]:
        project = activate_reference_project(tmp_path, {"narration_delivery": narration_delivery})
        admission = await admit_reference_video_batch(
            project_name="demo",
            project=project,
            project_path=tmp_path,
            script=script,
            script_file="scripts/episode_1.json",
            units=units,
            request_options=ReferenceRequestOptions(),
            operation="generate_videos",
            selection=GenerationSelectionMode.MISSING_ONLY,
        )
        return admission.to_payload()

    use_tts = await _payload("use_tts")
    post_production = await _payload("post_production")

    assert use_tts == post_production
    assert use_tts["decision"] == BatchAdmissionDecision.CONFIRMATION_REQUIRED.value
    assert [unit["request_duration_seconds"] for unit in use_tts["units"]] == [8, 4]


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


async def test_pending_authoring_reference_unit_with_non_empty_text_blocks_batch(monkeypatch, tmp_path: Path):
    """参考生视频单元即使带有规划阶段的非空 text，只要 pending_authoring=True 就必须阻断整批且不投影。"""

    _stub_state(monkeypatch)
    projected: list[str] = []

    async def _project(**kwargs):
        projected.append(kwargs["unit"]["unit_id"])
        raise AssertionError("pending_authoring units must not be projected")

    use_reference_projection(monkeypatch, _project)

    with pytest.raises(admission_mod.PromptPendingAuthoringError):
        admission_mod.reference_unit_task_spec(
            {"unit_id": "E1U1", "text": "规划阶段正文", "pending_authoring": True},
            "episode_1.json",
        )
    assert admission_mod.reference_unit_task_spec({"unit_id": "E1U2", "text": "历史合法正文"}, "episode_1.json")
    assert admission_mod.reference_unit_task_spec(
        {"unit_id": "E1U3", "text": "已编写正文", "pending_authoring": False}, "episode_1.json"
    )

    admission = await admit_reference_video_batch(
        project_name="demo",
        project={},
        project_path=tmp_path,
        script={"video_units": []},
        script_file="episode_1.json",
        units=[{"unit_id": "E1U1", "text": "规划阶段正文", "pending_authoring": True}],
        request_options=ReferenceRequestOptions(),
        operation="generate_videos",
        selection=GenerationSelectionMode.MISSING_ONLY,
        spec_check=lambda unit: admission_mod.reference_unit_task_spec(unit, "episode_1.json"),
    )

    assert projected == []
    assert admission.decision is BatchAdmissionDecision.BLOCKED
    problem = admission.tickets[0].problems[0]
    assert problem.code == "script_prompt_pending"
    assert problem.action is GenerationAction.FIX_INPUT
    assert problem.params == {"segment_id": "E1U1"}


def test_build_storyboard_video_specs_blocks_pending_authoring_even_with_non_empty_prompt(tmp_path: Path):
    """分镜图生视频条目带 pending_authoring=True 时，即使 video_prompt 非空也必须以 script_prompt_pending 拒绝。"""

    specs, refused = admission_mod.build_storyboard_video_specs(
        items=[
            {
                "segment_id": "E1S01",
                "novel_text": "第一段",
                "video_prompt": "碰巧非空的提示词",
                "pending_authoring": True,
            }
        ],
        id_field="segment_id",
        content_mode="narration",
        skeleton_kind="segments",
        script_filename="episode_1.json",
        project_dir=tmp_path,
        skip_ids=None,
        project={"schema_version": CURRENT_PROJECT_SCHEMA_VERSION},
        episode=1,
    )

    assert specs == []
    assert len(refused) == 1
    assert refused[0].unit_id == "E1S01"
    assert refused[0].problems[0].code == "script_prompt_pending"
    assert refused[0].problems[0].action is GenerationAction.FIX_INPUT
    assert refused[0].problems[0].params == {"segment_id": "E1S01"}
