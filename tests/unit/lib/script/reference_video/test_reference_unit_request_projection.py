"""用内存中的请求事实和资产检查分桶、时长、计费和失败信息。"""

from dataclasses import replace
from pathlib import Path

import pytest

from lib.generation.video_request_facts import VideoRequestFacts, VideoRequestFactsFailure
from lib.script.reference_video.request_projection import (
    ReferenceRequestOptions,
    ReferenceUnitRequestProjector,
    ResolvedReferenceAsset,
    VideoRequestFactsResult,
    unit_reference_declarations,
)
from lib.script.script_models import ReferenceResource
from tests.factories import make_video_request_facts


def _bucket_facts(generation_type: str) -> VideoRequestFacts:
    if generation_type == "r2v":
        return make_video_request_facts(
            route="reference_video",
            generation_type="r2v",
            provider_id="reference-provider",
            model_id="reference-model",
            resolution="1080p",
            supported_durations=(8, 16),
            allowed_durations=(8, 16),
            max_reference_images=2,
            audio_switch_controllable=True,
        )
    return make_video_request_facts(
        route="reference_video",
        generation_type="i2v",
        provider_id="fallback-provider",
        model_id="fallback-model",
        resolution="720p",
        supported_durations=(4, 8, 16),
        allowed_durations=(4, 8, 16),
        max_reference_images=0,
        generate_audio=False,
        requested_generate_audio=False,
        has_audio_track=False,
        audio_switch_controllable=False,
    )


class _FakeRequestFacts:
    """按桶返回构造好的视频请求事实，并记录投影请求过的桶。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, generation_type: str) -> VideoRequestFactsResult:
        self.calls.append(generation_type)
        return _bucket_facts(generation_type)


def _fixed_request_facts(result: VideoRequestFactsResult):
    async def lookup(generation_type: str) -> VideoRequestFactsResult:
        del generation_type
        return result

    return lookup


class _FakeAssets:
    def __init__(self, missing: set[Path]) -> None:
        self._missing = missing

    def is_available(self, asset: ResolvedReferenceAsset) -> bool:
        return asset.path not in self._missing


def _asset(kind: str, name: str, path: str, *, image_kind: str = "asset") -> ResolvedReferenceAsset:
    return ResolvedReferenceAsset(
        reference=ReferenceResource(type=kind, name=name),
        path=Path(path),
        kind=image_kind,
    )


def test_request_options_only_treat_payload_without_options_as_legacy_confirmed() -> None:
    legacy = ReferenceRequestOptions.from_payload({}, legacy_duration_confirmed=True)
    malformed = ReferenceRequestOptions.from_payload(
        {"reference_request_options": "bad"},
        legacy_duration_confirmed=True,
    )
    partial = ReferenceRequestOptions.from_payload(
        {"reference_request_options": {"narration_delivery": "use_tts"}},
        legacy_duration_confirmed=True,
    )

    assert legacy.legacy_duration_confirmed is True
    assert malformed.legacy_duration_confirmed is False
    assert partial.legacy_duration_confirmed is False


def test_request_options_payload_keeps_only_the_explicit_accepted_tier() -> None:
    options = ReferenceRequestOptions(confirmed_request_duration_seconds=16)

    assert ReferenceRequestOptions().to_payload() == {}
    assert options.to_payload() == {"confirmed_request_duration_seconds": 16}
    restored = ReferenceRequestOptions.from_payload(
        {
            "reference_request_options": {
                **options.to_payload(),
                "narration_delivery": "use_tts",
                "narration_duration_floor": 123,
                "duration_confirmed": True,
            }
        }
    )
    assert restored == options
    assert restored.to_payload() == {"confirmed_request_duration_seconds": 16}
    assert restored.legacy_duration_confirmed is False


@pytest.mark.asyncio
async def test_projection_canonicalizes_current_intent_and_reprojects_after_edit() -> None:
    request_facts = _FakeRequestFacts()
    missing_scene = Path("/fake/scene.png")
    projector = ReferenceUnitRequestProjector(request_facts, _FakeAssets({missing_scene}))
    project = {
        "generation_mode": "reference_video",
        "products": {"手袋": {}},
        "scenes": {"大厅": {}},
        "characters": {"阿离": {}},
        "props": {"长剑": {}},
    }
    unit = {
        "unit_id": "E1U1",
        "text": "@[手袋] 放在 @[大厅]，@[阿离] 握着 @[长剑] 走入画面。",
        "duration_seconds": 6,
    }
    script = {"video_units": [unit]}
    assets = [
        _asset("product", "手袋", "/fake/product-sheet.png", image_kind="sheet"),
        _asset("scene", "大厅", str(missing_scene)),
        _asset("character", "阿离", "/fake/character.png"),
        _asset("prop", "长剑", "/fake/prop.png"),
    ]

    first = await projector.project_current(
        project=project,
        script=script,
        unit=unit,
        resolved_assets=assets,
        options=ReferenceRequestOptions(),
    )

    assert [(ref.type, ref.name) for ref in first.declared_references] == [
        ("product", "手袋"),
        ("scene", "大厅"),
        ("character", "阿离"),
        ("prop", "长剑"),
    ]
    assert [asset.path.name for asset in first.request_assets] == ["product-sheet.png", "character.png", "prop.png"]
    assert first.declared_generation_type == "r2v"
    assert first.hydrated_generation_type == "r2v"
    assert first.request_duration.seconds == 8
    assert first.request_facts is not None
    assert (first.provider_id, first.model_id) == ("reference-provider", "reference-model")
    assert first.cost is not None
    assert first.cost.duration_seconds == 8
    assert [problem.code for problem in first.problems] == [
        "reference_asset_missing",
        "video_reference_images_exceeded",
        "reference_duration_confirmation_required",
    ]

    edited_unit = {**unit, "text": "空镜：海面翻涌。", "duration_seconds": 12}
    edited_script = {"video_units": [edited_unit]}
    second = await projector.project_current(
        project=project,
        script=edited_script,
        unit=edited_unit,
        resolved_assets=assets,
        options=ReferenceRequestOptions(),
    )

    assert second.declared_references == ()
    assert second.request_assets == ()
    assert second.declared_generation_type == "i2v"
    assert second.hydrated_generation_type == "i2v"
    assert second.request_duration.seconds == 16
    assert second.request_facts is not None
    assert (second.provider_id, second.model_id) == ("fallback-provider", "fallback-model")
    assert [problem.code for problem in second.problems] == ["reference_duration_confirmation_required"]
    assert request_facts.calls == ["r2v", "i2v"]


@pytest.mark.parametrize("endpoint_fixed", [False, True])
async def test_projection_is_identical_for_tts_and_post_production_projects(endpoint_fixed: bool) -> None:
    """旁白交付方式是项目配置，不进入视频请求：两种项目得到同一时长基准、申请档位与计费事实。"""

    facts = _bucket_facts("i2v")
    if endpoint_fixed:
        facts = replace(facts, supported_durations=(), allowed_durations=(), duration_endpoint_fixed=True)
    projector = ReferenceUnitRequestProjector(_fixed_request_facts(facts), _FakeAssets(set()))
    unit = {"unit_id": "E1U1", "text": "海面翻涌。", "voiceover": "旁白内容很长很长。", "duration_seconds": 6}
    script = {"episode": 1, "video_units": [unit]}
    tts_project = {
        "generation_mode": "reference_video",
        "narration_delivery": "use_tts",
        "audio_backend": "gemini/gemini-tts",
        "narration_voice": "Kore",
        "narration_speed": 1.2,
    }
    post_project = {"generation_mode": "reference_video", "narration_delivery": "post_production"}

    tts, post = [
        await projector.project_current(project=project, script=script, unit=unit, resolved_assets=[])
        for project in (tts_project, post_project)
    ]

    assert tts.to_advisory_payload() == post.to_advisory_payload()
    assert tts.cost == post.cost
    assert tts.cost is not None
    assert (tts.duration_input, tts.cost.duration_seconds) == (6, 6 if endpoint_fixed else 8)


@pytest.mark.asyncio
async def test_projection_requires_confirmation_for_the_current_cross_tier_only() -> None:
    projector = ReferenceUnitRequestProjector(_FakeRequestFacts(), _FakeAssets(set()))
    unit = {"unit_id": "E1U1", "text": "空镜：海面翻涌。", "duration_seconds": 6}

    async def project_current(**options: ReferenceRequestOptions):
        return await projector.project_current(
            project={}, script={"video_units": [unit]}, unit=unit, resolved_assets=[], **options
        )

    missing = await project_current()
    wrong_tier = await project_current(options=ReferenceRequestOptions(confirmed_request_duration_seconds=16))
    accepted = await project_current(options=ReferenceRequestOptions(confirmed_request_duration_seconds=8))

    assert [problem.code for problem in missing.blocking_problems] == ["reference_duration_confirmation_required"]
    assert [problem.code for problem in wrong_tier.blocking_problems] == ["reference_duration_confirmation_required"]
    assert not accepted.blocking_problems


@pytest.mark.asyncio
async def test_projection_rejects_duration_above_maximum_as_needs_replan() -> None:
    projector = ReferenceUnitRequestProjector(_FakeRequestFacts(), _FakeAssets(set()))
    unit = {"unit_id": "E1U1", "text": "空镜：海面翻涌。", "duration_seconds": 18}

    result = await projector.project_current(
        project={},
        script={"video_units": [unit]},
        unit=unit,
        resolved_assets=[],
        options=ReferenceRequestOptions(confirmed_request_duration_seconds=16),
    )

    assert result.request_duration is not None
    assert result.request_duration.seconds == 16
    assert [problem.code for problem in result.blocking_problems] == ["needs_replan"]
    assert result.blocking_problems[0].parameters() == {
        "duration_input": 18,
        "maximum_duration": 16,
    }
    assert result.problem_payloads()[0]["action"] == "replan_unit"


@pytest.mark.asyncio
async def test_projection_exposes_declared_to_hydrated_bucket_change() -> None:
    request_facts = _FakeRequestFacts()
    missing = Path("/fake/missing.png")
    projector = ReferenceUnitRequestProjector(request_facts, _FakeAssets({missing}))
    unit = {"unit_id": "E1U1", "text": "@[阿离] 抬头。", "duration_seconds": 8}

    result = await projector.project_current(
        project={"characters": {"阿离": {}}},
        script={"video_units": [unit]},
        unit=unit,
        resolved_assets=[_asset("character", "阿离", str(missing))],
    )

    assert (result.declared_generation_type, result.hydrated_generation_type) == ("r2v", "i2v")
    assert result.request_facts is not None
    assert (result.provider_id, result.model_id) == ("fallback-provider", "fallback-model")
    assert [problem.code for problem in result.problems[:2]] == [
        "reference_asset_missing",
        "reference_capability_changed",
    ]
    assert all(problem.blocking for problem in result.problems[:2])


@pytest.mark.asyncio
async def test_projection_blocks_empty_duration_metadata_without_cost_facts() -> None:
    facts = replace(_bucket_facts("i2v"), supported_durations=(), allowed_durations=())
    projector = ReferenceUnitRequestProjector(_fixed_request_facts(facts), _FakeAssets(set()))
    unit = {"unit_id": "E1U1", "text": "空镜：海面翻涌。", "duration_seconds": 8}
    result = await projector.project_current(project={}, script={"video_units": [unit]}, unit=unit, resolved_assets=[])

    assert result.request_duration is None
    assert result.cost is None
    assert [(problem.code, problem.blocking) for problem in result.problems] == [
        ("reference_supported_durations_missing", True)
    ]


async def _endpoint_fixed_projector() -> ReferenceUnitRequestProjector:
    """时长这一维由端点固定的投影器：档位集是合法空集，成片多长由 workflow 决定。"""

    facts = replace(_bucket_facts("i2v"), supported_durations=(), allowed_durations=(), duration_endpoint_fixed=True)
    return ReferenceUnitRequestProjector(_fixed_request_facts(facts), _FakeAssets(set()))


@pytest.mark.asyncio
async def test_projection_passes_the_planned_duration_through_endpoint_fixed_durations() -> None:
    """时长由端点固定时空集是合法状态：不收窄、不要求确认，规划秒数原样透传。"""

    projector = await _endpoint_fixed_projector()
    unit = {"unit_id": "E1U1", "text": "空镜：海面翻涌。", "duration_seconds": 10}
    result = await projector.project_current(project={}, script={"video_units": [unit]}, unit=unit, resolved_assets=[])

    assert result.problems == ()
    assert result.request_duration is not None
    assert (result.request_duration.seconds, result.request_duration.adjustment) == (10, "unconstrained")
    assert result.request_duration.needs_confirmation is False
    assert result.cost is not None
    assert result.cost.duration_seconds == 10


@pytest.mark.asyncio
async def test_projection_sanitizes_unexpected_capability_failures() -> None:
    async def _broken_request_facts(generation_type: str) -> VideoRequestFactsResult:
        del generation_type
        raise RuntimeError("database password leaked by driver")

    projector = ReferenceUnitRequestProjector(_broken_request_facts, _FakeAssets(set()))
    unit = {"unit_id": "E1U1", "text": "空镜：海面翻涌。", "duration_seconds": 8}

    result = await projector.project_current(project={}, script={"video_units": [unit]}, unit=unit, resolved_assets=[])

    assert result.cost is None
    assert len(result.problems) == 1
    assert result.problems[0].code == "reference_capability_unavailable"
    assert result.problems[0].parameters() == {"capability": "i2v"}
    assert result.problems[0].blocking
    assert "database password leaked by driver" not in str(result.problem_payloads())


@pytest.mark.asyncio
async def test_projection_owns_audio_switch_conflict() -> None:
    facts = replace(
        _bucket_facts("i2v"),
        requested_generate_audio=False,
        has_audio_track=True,
        audio_switch_controllable=False,
    )
    projector = ReferenceUnitRequestProjector(_fixed_request_facts(facts), _FakeAssets(set()))
    unit = {"unit_id": "E1U1", "text": "空镜：海面翻涌。", "duration_seconds": 8}
    result = await projector.project_current(project={}, script={"video_units": [unit]}, unit=unit, resolved_assets=[])

    assert any(problem.code == "video_audio_switch_not_supported" for problem in result.blocking_problems)


def test_unit_reference_declarations_follow_first_mention_order() -> None:
    """重复提及去重、保留首现顺序——顺序即执行期参考图编号。"""
    project = {"products": {"手袋": {}}, "scenes": {"大厅": {}}, "characters": {"阿离": {}}}
    unit = {"text": "@[大厅] 内，@[阿离] 拿起 @[手袋]。\n@[阿离] 再看一眼 @[大厅]。"}

    assert [(ref.type, ref.name) for ref in unit_reference_declarations(project, unit)] == [
        ("scene", "大厅"),
        ("character", "阿离"),
        ("product", "手袋"),
    ]


def test_unit_reference_declarations_skip_unregistered_and_speaker_positions() -> None:
    """未登记的名字不产生引用；只出现在台词记号说话人位的角色也不进参考图。"""
    project = {"characters": {"阿离": {}}}
    unit = {"text": '@[未登记] 出现。\n<say who="阿离">我来了</say>'}

    assert unit_reference_declarations(project, unit) == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected_params"),
    [
        (
            VideoRequestFactsFailure(
                "reference_supported_durations_incompatible",
                (("provider", "gemini-aistudio"), ("model", "veo-3.1"), ("resolution", "1080p"), ("capability", "i2v")),
            ),
            {"capability": "i2v", "provider": "gemini-aistudio", "model": "veo-3.1", "resolution": "1080p"},
        ),
        (
            VideoRequestFactsFailure("video_capability_missing_t2v", (("provider", "ark"), ("model", "m"))),
            {"capability": "i2v", "provider": "ark", "model": "m"},
        ),
    ],
)
async def test_projection_folds_request_facts_failure_into_a_blocking_problem(
    failure: VideoRequestFactsFailure, expected_params: dict[str, object]
) -> None:
    """视频请求事实的失败原码进入结构化 problem，参数键名不变并补上所落的桶。"""

    projector = ReferenceUnitRequestProjector(_fixed_request_facts(failure), _FakeAssets(set()))
    unit = {"unit_id": "E1U1", "text": "空镜：海面翻涌。", "duration_seconds": 8}

    result = await projector.project_current(project={}, script={"video_units": [unit]}, unit=unit, resolved_assets=[])

    assert result.request_facts is None
    assert result.cost is None
    assert [(problem.code, problem.blocking) for problem in result.problems] == [(failure.code, True)]
    assert result.problems[0].parameters() == expected_params
    assert result.problems[0].to_payload(unit_id="E1U1")["action"] == "configure_video_model"


@pytest.mark.asyncio
async def test_projection_prices_the_request_resolution_without_a_fallback_tier() -> None:
    """未设分辨率的事实原样进入计价事实：请求不携带分辨率，报价也不换成兜底档位。"""

    facts = replace(_bucket_facts("i2v"), resolution=None)
    projector = ReferenceUnitRequestProjector(_fixed_request_facts(facts), _FakeAssets(set()))
    unit = {"unit_id": "E1U1", "text": "空镜：海面翻涌。", "duration_seconds": 8}

    result = await projector.project_current(project={}, script={"video_units": [unit]}, unit=unit, resolved_assets=[])

    assert result.cost is not None
    assert result.cost.resolution is None


async def test_a_product_with_one_missing_original_cannot_send_only_its_other_original():
    good = _asset("product", "手袋", "/fake/front.png")
    missing = _asset("product", "手袋", "/fake/back.png")
    projector = ReferenceUnitRequestProjector(_FakeRequestFacts(), _FakeAssets({missing.path}))
    unit = {"unit_id": "E1U1", "text": "@[手袋]", "duration_seconds": 6}
    projection = await projector.project_current(
        project={"products": {"手袋": {}}}, script={"video_units": [unit]}, unit=unit, resolved_assets=[good, missing]
    )
    problem = next(problem for problem in projection.problems if problem.code == "video_reference_images_unreadable")
    assert problem.blocking
    assert dict(problem.params)["names"] == "back.png"


async def test_excess_originals_of_one_product_name_the_product_once():
    originals = [_asset("product", "手袋", f"/fake/view-{index}.png") for index in range(4)]
    projector = ReferenceUnitRequestProjector(_FakeRequestFacts(), _FakeAssets(set()))
    unit = {"unit_id": "E1U1", "text": "@[手袋]", "duration_seconds": 8}
    projection = await projector.project_current(
        project={"products": {"手袋": {}}}, script={"video_units": [unit]}, unit=unit, resolved_assets=originals
    )
    problem = next(problem for problem in projection.problems if problem.code == "video_reference_images_exceeded")
    assert problem.blocking
    params = dict(problem.params)
    assert (params["count"], params["limit"], params["names"]) == (4, 2, "手袋")


@pytest.mark.parametrize(
    ("duration", "override"), [(0, None), (6, 0), (6, False), ("6", None), (2.5, None), ("", None)]
)
async def test_projection_rejects_explicit_invalid_durations(duration, override):
    from lib.generation.spec import generation_options

    projector = ReferenceUnitRequestProjector(_FakeRequestFacts(), _FakeAssets(set()))
    unit = {"unit_id": "E1U1", "text": "空镜", "duration_seconds": duration}
    with generation_options.set({"duration_seconds": override}), pytest.raises(ValueError, match="duration_seconds"):
        await projector.project_current(project={}, script={"video_units": [unit]}, unit=unit, resolved_assets=[])
