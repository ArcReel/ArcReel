"""Tests for CostEstimationService."""

import json
from pathlib import Path

import pytest
from sqlalchemy import update

from arcreel_market_core.video_backend_contract import VideoGenerationRequest, VideoGenerationResult
from lib.backends.providers import PROVIDER_GEMINI, CallStatus
from lib.backends.video_backends.ark import Seedance2VideoBackend
from lib.catalog import query as catalog
from lib.config.resolver import ConfigResolver
from lib.db.models.api_call import ApiCall
from lib.db.repositories.usage_repo import SettlementInput, UsageRepository
from lib.generation.video_request_facts import (
    VideoRequestCostFacts,
    VideoRequestFacts,
    VideoRequestFactsFailure,
)
from lib.script.reference_video.request_projection import (
    configured_reference_request_facts,
    project_reference_unit_request,
)
from lib.video_runtime.builtin import builtin_video_metered_usage
from lib.video_runtime.resolution import read_video_request_facts
from server.services.admission import cost_estimation
from server.services.admission.cost_estimation import CostEstimationService, quote_video_request
from tests.catalog_support import install_catalog, with_entry_changes
from tests.factories import activate_reference_project, make_video_request_facts
from tests.fakes import fake_reference_request_facts

pytestmark = pytest.mark.usefixtures("bound_db_factory")


async def _seed_call(
    db_factory,
    project_name: str,
    call_type: str,
    model: str,
    *,
    provider: str = PROVIDER_GEMINI,
    resolution: str | None = None,
    segment_id: str | None = None,
    output_path: str | None = None,
    usage_tokens: int | None = None,
    cost_amount: float | None = None,
    currency: str | None = None,
    unpriced: bool = False,
    status: CallStatus = CallStatus.SUCCESS,
) -> None:
    """直连 UsageRepository 写入一条已完成调用记录（等价于旧 UsageTracker 的种子写法）。

    ``cost_amount`` 非空时绕过按价目表的自动计算，直接结算为该值——用于不依赖
    具体供应商定价配置、只关心分摊/聚合逻辑的用例（如 unit 费用按镜头摊回）。种子行不带上报用量，
    不给 ``cost_amount`` 时按结算规则记为未定价。
    """
    async with db_factory() as session:
        repo = UsageRepository(session)
        cid = await repo.start_call(
            project_name=project_name,
            call_type=call_type,
            model=model,
            provider=provider,
            resolution=resolution,
            segment_id=segment_id,
        )
        await repo.finish_call(
            cid,
            status=status,
            settlement=SettlementInput(usage_tokens=usage_tokens, cost_amount=cost_amount, currency=currency),
            output_path=output_path,
        )
        if unpriced:
            await session.execute(
                update(ApiCall).where(ApiCall.id == cid).values(cost_amount=None, unpriced_reason="missing_rate")
            )
            await session.commit()


def _make_script(
    episode: int,
    segment_ids: list[str],
    durations: list[int],
    generated_assets_overrides: list[dict] | None = None,
) -> dict:
    """Helper to create a narration episode script dict."""
    default_assets = {"storyboard_image": None, "video_clip": None, "status": "pending"}
    segments = []
    for i, (sid, dur) in enumerate(zip(segment_ids, durations, strict=True)):
        assets = {**default_assets}
        if generated_assets_overrides and i < len(generated_assets_overrides):
            assets.update(generated_assets_overrides[i])
        segments.append(
            {
                "segment_id": sid,
                "episode": episode,
                "duration_seconds": dur,
                "segment_break": False,
                "novel_text": "text",
                "characters_in_segment": [],
                "scenes": [],
                "props": [],
                "image_prompt": {
                    "scene": "s",
                    "composition": {"shot_type": "medium", "lighting": "l", "ambiance": "a"},
                },
                "video_prompt": {"action": "a", "camera_motion": "Static", "ambiance_audio": "aa"},
                "generated_assets": assets,
            }
        )
    return {
        "episode": episode,
        "title": f"Episode {episode}",
        "content_mode": "narration",
        "duration_seconds": sum(durations),
        "summary": "test",
        "novel": {"title": "t", "chapter": "c"},
        "segments": segments,
    }


def _make_reference_video_script(episode: int, content_mode: str, unit_specs: list[tuple[str, int]]) -> dict:
    """Helper to create a reference_video episode script dict (video_units[])."""
    units = []
    for unit_id, duration in unit_specs:
        units.append(
            {
                "unit_id": unit_id,
                "text": "t",
                "duration_seconds": duration,
                "generated_assets": {"video_clip": None, "status": "pending"},
            }
        )
    return {
        "episode": episode,
        "title": f"Episode {episode}",
        "content_mode": content_mode,
        "generation_mode": "reference_video",
        "duration_seconds": sum(d for _, d in unit_specs),
        "novel": {"title": "t", "chapter": "c"},
        "video_units": units,
    }


@pytest.fixture(autouse=True)
def active_video_pricing_models(monkeypatch):
    """费用用例验证请求与计量，关停行为由生命周期用例验证。"""
    data = catalog.factory_snapshot()
    for model in ("veo-3.1-generate-preview", "veo-3.1-fast-generate-preview", "veo-3.1-lite-generate-preview"):
        data = with_entry_changes(data, "gemini-aistudio", model, discontinued=False, shutdown_date=None)
    install_catalog(monkeypatch, data)


class TestCostEstimationService:
    async def test_storyboard_facts_failure_reports_each_segment_without_video_quote(
        self, db_factory, set_video_request_facts
    ):
        failure = VideoRequestFactsFailure(
            "video_supported_durations_incompatible",
            (("provider", "gemini-aistudio"), ("model", "veo-3.1-generate-preview"), ("resolution", "1080p")),
        )
        set_video_request_facts(failure)
        project = {
            "content_mode": "narration",
            "generation_mode": "storyboard",
            "video_provider_i2v": "gemini-aistudio/veo-3.1-generate-preview",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        result = await CostEstimationService(ConfigResolver(db_factory), db_factory).compute(
            project, {"ep1.json": _make_script(1, ["E1S001", "E1S002"], [8, 8])}, project_name="failed-facts"
        )
        for segment in result["episodes"][0]["segments"]:
            assert segment["estimate"]["video"] == {}
            assert segment["request_projection"]["allowed"] is False
            problem = segment["request_projection"]["problems"][0]
            assert (problem["code"], problem["action"], problem["params"]) == (
                failure.code,
                failure.action,
                failure.parameters(),
            )

    @pytest.mark.parametrize("generation_mode", ["storyboard", "reference_video"])
    @pytest.mark.parametrize("explicit_resolution", [False, True])
    @pytest.mark.parametrize(
        ("provider", "model", "selected_resolution", "duration"),
        [
            ("gemini-aistudio", "veo-3.1-generate-preview", "1080p", 8),
            ("grok", "grok-imagine-video-1.5", "1080p", 8),
            ("dashscope", "wan3.0-video", "1080p", 8),
            ("grok", "grok-imagine-video", "720p", 8),
            ("minimax", "MiniMax-H3", "2k", 6),
            ("minimax", "MiniMax-Hailuo-2.3", "1080p", 6),
            ("kling", "kling-v3", "4k", 8),
            ("vidu", "viduq3-turbo", "1080p", 8),
            ("ark", "doubao-seedance-2-0-260128", "1080p", 8),
        ],
    )
    async def test_video_estimate_uses_request_resolution_and_settlement_pricing(
        self,
        db_factory,
        generation_mode,
        explicit_resolution,
        provider,
        model,
        selected_resolution,
        duration,
    ):
        resolution = selected_resolution if explicit_resolution else None
        project = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": generation_mode,
            "video_provider_i2v": f"{provider}/{model}",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        if resolution is not None:
            project["model_settings"] = {f"{provider}/{model}": {"resolution": resolution}}
        script = (
            _make_script(1, ["E1S001"], [duration])
            if generation_mode == "storyboard"
            else _make_reference_video_script(1, "narration", [("E1U1", duration)])
        )

        result = await CostEstimationService(ConfigResolver(db_factory), db_factory).compute(
            project, {"ep1.json": script}, project_name="test-pricing-source"
        )

        estimate = result["episodes"][0]["segments"][0]["estimate"]["video"]
        assert estimate
        assert all(amount > 0 for amount in estimate.values())

        executed = await read_video_request_facts(
            project,
            route=generation_mode,
            generation_type="i2v",
            resolver=ConfigResolver(db_factory),
        )
        assert isinstance(executed, VideoRequestFacts)
        request = VideoGenerationRequest(
            prompt="p",
            output_path=Path("out.mp4"),
            aspect_ratio="9:16",
            duration_seconds=duration,
            resolution=executed.resolution,
            start_image=Path("storyboard.png") if generation_mode == "storyboard" else None,
            generate_audio=executed.requested_generate_audio,
        )
        tokens = (
            Seedance2VideoBackend.estimate_video_tokens(resolution=executed.resolution, ratio="9:16", seconds=duration)
            if provider == "ark"
            else None
        )
        result_reported = VideoGenerationResult(
            video_path=Path("out.mp4"),
            provider=provider,
            model=model,
            duration_seconds=duration,
            usage_tokens=int(tokens) if tokens is not None else None,
        )
        reported = builtin_video_metered_usage(provider, model, request, result_reported)
        async with db_factory() as session:
            usage = UsageRepository(session)
            call_id = await usage.start_call(
                project_name="test-pricing-source",
                call_type="video",
                provider=provider,
                model=model,
                resolution=executed.resolution,
                duration_seconds=duration,
                generate_audio=executed.generate_audio,
                segment_id="billed",
            )
            await usage.finish_call(
                call_id,
                status="success",
                settlement=SettlementInput(usage_tokens=result_reported.usage_tokens, usage=(reported,)),
            )
            actual = await usage.get_actual_costs_by_segment("test-pricing-source")
        assert estimate == actual["billed"]["video"]

    async def test_reference_bucket_quotes_match_execution_facts_and_settlement(self, db_factory):
        i2v = "gemini-aistudio/veo-3.1-generate-preview"
        r2v = "gemini-aistudio/veo-3.1-fast-generate-preview"
        project = {
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "video_provider_i2v": i2v,
            "video_provider_r2v": r2v,
            "model_settings": {i2v: {"resolution": "720p"}, r2v: {"resolution": "1080p"}},
            "characters": {"A": {"name": "A"}},
            "episodes": [{"episode": 1, "script_file": "ep1.json"}],
        }
        script = _make_reference_video_script(1, "narration", [("i2v", 8), ("r2v", 8)])
        script["video_units"][1]["text"] = "@[A] 走进房间"
        resolver = ConfigResolver(db_factory)
        result = await CostEstimationService(resolver, db_factory).compute(
            project, {"ep1.json": script}, project_name="bucket-resolutions"
        )
        segments = {segment["segment_id"]: segment for segment in result["episodes"][0]["segments"]}
        for bucket, resolution, allowed in (("i2v", "720p", (4, 6, 8)), ("r2v", "1080p", (8,))):
            executed = await read_video_request_facts(
                project,
                route="reference_video",
                generation_type=bucket,
                resolver=resolver,
            )
            assert isinstance(executed, VideoRequestFacts)
            assert executed.resolution == resolution
            assert executed.allowed_durations == allowed
            assert segments[bucket]["request_projection"]["capability"] == bucket
            async with db_factory() as session:
                usage = UsageRepository(session)
                call_id = await usage.start_call(
                    project_name="bucket-resolutions",
                    call_type="video",
                    provider=executed.provider_id,
                    model=executed.model_id,
                    resolution=executed.resolution,
                    duration_seconds=8,
                    generate_audio=executed.generate_audio,
                    segment_id=bucket,
                )
                reported = builtin_video_metered_usage(
                    executed.provider_id,
                    executed.model_id,
                    VideoGenerationRequest(
                        prompt="p",
                        output_path=Path("out.mp4"),
                        aspect_ratio="9:16",
                        duration_seconds=8,
                        resolution=executed.resolution,
                        reference_images=[Path("characters/A.png")] if bucket == "r2v" else None,
                        generate_audio=executed.requested_generate_audio,
                    ),
                    VideoGenerationResult(
                        video_path=Path("out.mp4"),
                        provider=executed.provider_id,
                        model=executed.model_id,
                        duration_seconds=8,
                    ),
                )
                await usage.finish_call(call_id, status="success", settlement=SettlementInput(usage=(reported,)))
                actual = await usage.get_actual_costs_by_segment("bucket-resolutions")
            assert segments[bucket]["estimate"]["video"], segments[bucket]["request_projection"]
            assert segments[bucket]["estimate"]["video"] == actual[bucket]["video"]

    async def test_reference_estimate_buckets_an_unclaimed_sheet_like_admission_and_execution(
        self, db_factory, tmp_path: Path, set_video_request_facts
    ):
        """报价与准入、执行同判据：图在盘上但产物清单未认领的单元落 i2v 并因分裂不报价，认领的单元按 r2v 报价。"""
        set_video_request_facts(
            {
                "i2v": make_video_request_facts(
                    route="reference_video", generation_type="i2v", model_id="veo-3.1-generate-preview"
                ),
                "r2v": make_video_request_facts(
                    route="reference_video",
                    generation_type="r2v",
                    model_id="veo-3.1-fast-generate-preview",
                    supported_durations=(8,),
                    allowed_durations=(8,),
                ),
            }
        )
        (tmp_path / "characters").mkdir()
        (tmp_path / "characters" / "张三.png").write_bytes(b"image")
        project = activate_reference_project(
            tmp_path, {"characters": {"张三": {"description": "x", "character_sheet": "characters/张三.png"}}}
        )
        project["characters"]["李四"] = {"description": "y", "character_sheet": "characters/李四.png"}
        (tmp_path / "characters" / "李四.png").write_bytes(b"image")
        (tmp_path / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
        script = _make_reference_video_script(1, "narration", [("E1U1", 8), ("E1U2", 8)])
        script["video_units"][0]["text"] = "@[张三] 推门"
        script["video_units"][1]["text"] = "@[李四] 回头"
        resolver = ConfigResolver(db_factory)

        result = await CostEstimationService(resolver, db_factory, project_path=tmp_path).compute(
            project, {"scripts/episode_1.json": script}, project_name="unclaimed-sheet"
        )
        lookup = configured_reference_request_facts(project, resolver)
        projections = {
            unit["unit_id"]: await project_reference_unit_request(
                project=project, script=script, unit=unit, project_path=tmp_path, request_facts_lookup=lookup
            )
            for unit in script["video_units"]
        }

        segments = {segment["segment_id"]: segment for segment in result["episodes"][0]["segments"]}
        claimed, unclaimed = segments["E1U1"]["request_projection"], segments["E1U2"]["request_projection"]
        assert claimed["capability"] == projections["E1U1"].hydrated_generation_type == "r2v"
        assert unclaimed["capability"] == projections["E1U2"].hydrated_generation_type == "i2v"
        assert (
            [problem["code"] for problem in unclaimed["problems"]]
            == [problem.code for problem in projections["E1U2"].blocking_problems]
            == ["reference_asset_missing", "reference_capability_changed"]
        )
        assert segments["E1U2"]["estimate"]["video"] == {}
        assert projections["E1U1"].cost is not None
        quote = await quote_video_request(projections["E1U1"].cost, db_factory)
        assert quote is not None
        assert quote.amount is not None
        assert quote.amount > 0
        assert segments["E1U1"]["estimate"]["video"] == {quote.currency: quote.amount}

    async def test_shared_video_quote_exposes_exact_amount_currency_and_request_coordinates(self, db_factory):
        quote = await quote_video_request(
            VideoRequestCostFacts(
                request_facts=make_video_request_facts(
                    provider_id="grok", model_id="grok-imagine-video", resolution="720p", generate_audio=True
                ),
                duration_seconds=8,
                aspect_ratio="16:9",
            ),
            db_factory,
        )

        assert quote is not None
        assert quote.to_payload() == {
            "amount": pytest.approx(0.56),
            "currency": "USD",
            "provider_id": "grok",
            "model_id": "grok-imagine-video",
            "request_duration_seconds": 8,
            "unpriced_reason": None,
            "billing_mode": "metered",
            "api_equivalent_amount": None,
        }

    async def test_ark_video_tokens_are_estimated_by_the_official_formula(self, db_factory):
        """Seedance 2.0 按 (输入视频秒数 + 输出秒数) × 宽 × 高 × 24 / 1024 估算视频 token，再按价目表计价。"""
        quote = await quote_video_request(
            VideoRequestCostFacts(
                request_facts=make_video_request_facts(
                    provider_id="ark", model_id="doubao-seedance-2-0-260128", resolution="720p"
                ),
                duration_seconds=5,
                aspect_ratio="16:9",
                has_first_frame=True,
            ),
            db_factory,
        )

        assert quote is not None
        assert (quote.amount, quote.currency, quote.unpriced_reason) == (pytest.approx(4.968), "CNY", None)

    async def test_video_tokens_without_an_estimate_are_unpriced_not_guessed(self, db_factory):
        """宽高比交给上游自适应时像素数不可知，视频 token 没有估算值：这次预估记为未定价，不按每秒固定 token 数猜。"""
        quote = await quote_video_request(
            VideoRequestCostFacts(
                request_facts=make_video_request_facts(
                    provider_id="ark", model_id="doubao-seedance-2-0-260128", resolution="720p"
                ),
                duration_seconds=5,
                aspect_ratio="adaptive",
            ),
            db_factory,
        )

        assert quote is not None
        assert (quote.amount, quote.currency, quote.unpriced_reason) == (None, None, "no_usage_estimate")

    @pytest.mark.parametrize("segment_id", [None, "E1S001"])
    async def test_settled_failed_text_counts_towards_project_spend(self, db_factory, segment_id):
        await _seed_call(
            db_factory,
            "qa-cost",
            "text",
            "model",
            segment_id=segment_id,
            cost_amount=0.046635,
            currency="USD",
            status=CallStatus.FAILED,
        )

        service = CostEstimationService(ConfigResolver(db_factory), db_factory)
        result = await service.compute({"episodes": []}, {}, project_name="qa-cost")

        assert result["project_totals"] == {"estimate": {}, "actual": {"text": {"USD": 0.046635}}}

    async def test_duplicate_unit_id_does_not_double_count_actual_cost(self, db_factory):
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)
        await _seed_call(
            db_factory,
            "duplicate-unit",
            "video",
            "veo-3.1",
            provider="veo",
            segment_id="E1U1",
            cost_amount=1.25,
            currency="USD",
        )
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {
            "ep1.json": _make_reference_video_script(
                1,
                "narration",
                [("E1U1", 5), ("E1U1", 5)],
            )
        }

        result = await service.compute(project_data, scripts, project_name="duplicate-unit")

        assert result["episodes"][0]["totals"]["actual"]["video"]["USD"] == pytest.approx(1.25)
        assert result["project_totals"]["actual"]["video"]["USD"] == pytest.approx(1.25)

    async def test_replaced_script_reconciles_all_historical_actual_costs(self, db_factory):
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)
        for unit_id, amount, call_type in (
            ("E1U1", 0.4, "image"),
            ("E1U2", 1.6, "video"),
            ("E1U3", 0.2, "audio"),
        ):
            await _seed_call(
                db_factory,
                "replaced-script",
                call_type,
                "historical-model",
                segment_id=unit_id,
                cost_amount=amount,
                currency="USD",
            )
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_reference_video_script(1, "narration", [("E1U9", 5)])}

        result = await service.compute(project_data, scripts, project_name="replaced-script")

        episode = result["episodes"][0]
        assert episode["totals"]["actual"]["unassigned"]["USD"] == pytest.approx(2.2)
        assert result["project_totals"]["actual"]["unassigned"]["USD"] == pytest.approx(2.2)

    async def test_missing_script_episode_still_gets_history_row(self, db_factory):
        """剧本文件缺失的集不进入估算，但它的历史支出仍要落在该集行上。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)
        await _seed_call(
            db_factory,
            "missing-script",
            "video",
            "historical-model",
            segment_id="E2U1",
            cost_amount=1.5,
            currency="USD",
        )
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "episodes": [
                {"episode": 1, "title": "Ep1", "script_file": "ep1.json"},
                {"episode": 2, "title": "Ep2", "script_file": "ep2.json"},
            ],
        }
        scripts = {"ep1.json": _make_reference_video_script(1, "narration", [("E1U1", 5)])}

        result = await service.compute(project_data, scripts, project_name="missing-script")

        episodes = result["episodes"]
        assert [ep["episode"] for ep in episodes] == [1, 2]
        assert episodes[1]["title"] == "Ep2"
        assert episodes[1]["segments"] == []
        assert episodes[1]["totals"]["actual"]["unassigned"]["USD"] == pytest.approx(1.5)
        assert result["project_totals"]["actual"]["unassigned"]["USD"] == pytest.approx(1.5)

    async def test_null_segment_history_counts_as_unassigned(self, db_factory):
        """segment_id 为空的历史 video/audio 与无法归类的图，同样是真实支出。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)
        await _seed_call(
            db_factory,
            "null-segment",
            "video",
            "historical-model",
            segment_id=None,
            cost_amount=2.0,
            currency="USD",
        )
        await _seed_call(
            db_factory,
            "null-segment",
            "audio",
            "historical-model",
            segment_id=None,
            cost_amount=0.5,
            currency="USD",
        )
        await _seed_call(
            db_factory,
            "null-segment",
            "image",
            "historical-model",
            segment_id=None,
            output_path="misc/legacy.png",
            cost_amount=0.3,
            currency="USD",
        )
        await _seed_call(
            db_factory,
            "null-segment",
            "image",
            "historical-model",
            segment_id=None,
            output_path="characters/hero.png",
            cost_amount=0.7,
            currency="USD",
        )
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_reference_video_script(1, "narration", [("E1U1", 5)])}

        result = await service.compute(project_data, scripts, project_name="null-segment")

        project_actual = result["project_totals"]["actual"]
        assert project_actual["characters"]["USD"] == pytest.approx(0.7)
        assert project_actual["unassigned"]["USD"] == pytest.approx(2.8)
        assert "unassigned" not in result["episodes"][0]["totals"]["actual"]

    async def test_unit_id_named_like_project_sentinel_is_not_double_counted(self, db_factory):
        """剧本用哨兵键字面量作 unit_id 时，它的支出只算一次（哨兵键不与真实 ID 共用取值）。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)
        await _seed_call(
            db_factory,
            "sentinel-unit",
            "video",
            "historical-model",
            segment_id="__project__",
            cost_amount=3.0,
            currency="USD",
        )
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_reference_video_script(1, "narration", [("__project__", 5)])}

        result = await service.compute(project_data, scripts, project_name="sentinel-unit")

        project_actual = result["project_totals"]["actual"]
        assert project_actual["video"]["USD"] == pytest.approx(3.0)
        assert "unassigned" not in project_actual

    async def test_grid_duplicate_ids_across_multiple_grids(self, db_factory):
        """同一 ID 既在一张宫格内出现 3 次、又跨到另一张宫格：每个条目只拿所属宫格的那一份。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        for grid_id, amount in (("grid_a", 0.9), ("grid_b", 1.0)):
            await _seed_call(
                db_factory,
                "proj-multi",
                "image",
                "historical-model",
                segment_id=grid_id,
                cost_amount=amount,
                currency="USD",
            )

        overrides = [
            {"grid_id": "grid_a", "grid_cell_index": 0},
            {"grid_id": "grid_a", "grid_cell_index": 1},
            {"grid_id": "grid_a", "grid_cell_index": 2},
            {"grid_id": "grid_b", "grid_cell_index": 0},
            {"grid_id": "grid_b", "grid_cell_index": 1},
        ]
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "storyboard",
            "grid_storyboard": True,
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        seg_ids = ["E1S001", "E1S001", "E1S001", "E1S001", "E1S002"]
        scripts = {"ep1.json": _make_script(1, seg_ids, [6] * 5, generated_assets_overrides=overrides)}

        result = await service.compute(project_data, scripts, project_name="proj-multi")

        per_scene_costs = [seg["actual"]["image"]["USD"] for seg in result["episodes"][0]["segments"]]
        assert per_scene_costs == pytest.approx([0.3, 0.3, 0.3, 0.5, 0.5])
        assert result["project_totals"]["actual"]["image"]["USD"] == pytest.approx(1.9)

    async def test_grid_actual_split_remainder_sums_exactly(self, db_factory):
        """除不尽的宫格实付（USD 0.101 均摊 9 份）分摊后，各份之和须与冻结实付分文不差。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        grid_id = "grid_remainder"
        seg_ids = [f"E1S{i:03d}" for i in range(1, 10)]

        await _seed_call(
            db_factory,
            "proj-rem",
            "image",
            "historical-model",
            segment_id=grid_id,
            cost_amount=0.101,
            currency="USD",
        )

        overrides = [{"grid_id": grid_id, "grid_cell_index": i} for i in range(9)]
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "storyboard",
            "grid_storyboard": True,
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, seg_ids, [6] * 9, generated_assets_overrides=overrides)}

        result = await service.compute(project_data, scripts, project_name="proj-rem")

        per_scene_costs = [seg["actual"]["image"]["USD"] for seg in result["episodes"][0]["segments"]]
        assert sum(per_scene_costs) == pytest.approx(0.101, abs=1e-9)

    async def test_claimed_key_keeps_unconsumed_cost_types_as_unassigned(self, db_factory):
        """认领粒度到 (记账 key, 类型)：宫格 key 上只消费 image，同 key 的 video 仍须计入未归属。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        grid_id = "grid_mixed"
        seg_ids = ["E1S001", "E1S002"]
        await _seed_call(
            db_factory,
            "mixed-key",
            "image",
            "historical-model",
            segment_id=grid_id,
            cost_amount=0.6,
            currency="USD",
        )
        await _seed_call(
            db_factory,
            "mixed-key",
            "video",
            "historical-model",
            segment_id=grid_id,
            cost_amount=1.4,
            currency="USD",
        )

        overrides = [{"grid_id": grid_id, "grid_cell_index": i} for i in range(2)]
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "storyboard",
            "grid_storyboard": True,
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, seg_ids, [6, 6], generated_assets_overrides=overrides)}

        result = await service.compute(project_data, scripts, project_name="mixed-key")

        project_actual = result["project_totals"]["actual"]
        assert project_actual["image"]["USD"] == pytest.approx(0.6)
        assert project_actual["unassigned"]["USD"] == pytest.approx(1.4)

    async def test_grid_partial_generation_some_without_grid_id(self, db_factory):
        """Scenes without grid_id should have empty actual image cost."""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        grid_id = "grid_partial"
        seg_ids = [f"E1S{i:03d}" for i in range(1, 6)]

        await _seed_call(
            db_factory,
            "proj",
            "image",
            "gemini-3.1-flash-image",
            resolution="2K",
            cost_amount=0.101,
            currency="USD",
            segment_id=grid_id,
            output_path="g.png",
        )

        overrides = [
            {"grid_id": grid_id, "grid_cell_index": 0},
            {"grid_id": grid_id, "grid_cell_index": 1},
            {"grid_id": grid_id, "grid_cell_index": 2},
            {},
            {},
        ]
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "storyboard",
            "grid_storyboard": True,
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, seg_ids, [6] * 5, generated_assets_overrides=overrides)}

        result = await service.compute(project_data, scripts, project_name="proj")

        segments = result["episodes"][0]["segments"]
        expected = round(0.101 / 3, 6)
        for seg in segments[:3]:
            assert seg["actual"]["image"]["USD"] == pytest.approx(expected, abs=1e-5)
        for seg in segments[3:]:
            assert seg["actual"]["image"] == {}

    async def test_single_mode_unaffected_by_grid_logic(self, db_factory):
        """Single generation mode should be completely unaffected by grid apportionment."""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        await _seed_call(
            db_factory,
            "proj",
            "image",
            "gemini-3.1-flash-image",
            resolution="1K",
            cost_amount=0.067,
            currency="USD",
            segment_id="E1S001",
            output_path="a.png",
        )

        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "single",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, ["E1S001", "E1S002"], [6, 8])}

        result = await service.compute(project_data, scripts, project_name="proj")

        seg1 = result["episodes"][0]["segments"][0]
        assert seg1["actual"]["image"]["USD"] == pytest.approx(0.067)
        seg2 = result["episodes"][0]["segments"][1]
        assert seg2["actual"]["image"] == {}

    async def test_grid_estimate_count_follows_4k_gate(self, db_factory, monkeypatch):
        """估算的宫格张数按 4K 门控走同一条阶梯：12 场景一组，4K 下一张 4×4 装下，
        非 4K 下封顶 3×3 要切两张，估算总价相应翻倍。

        用按张定价（与分辨率无关）的条目，把张数变化与单价随档位变化的影响隔开。
        """
        from lib.db.repositories.custom_provider_repo import CustomProviderRepository
        from server.services.admission import cost_estimation as ce

        async with db_factory() as session:
            await CustomProviderRepository(session).create_provider(
                display_name="Custom",
                discovery_format="openai",
                base_url="https://api.example.com",
                api_key="k",
                models=[
                    {
                        "model_id": "img",
                        "display_name": "Img",
                        "endpoint": "openai-images",
                        "entry_binding": "xai/grok-imagine-image",
                    },
                ],
            )
            await session.commit()

        seg_ids = [f"E1S{i:03d}" for i in range(1, 13)]
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "storyboard",
            "grid_storyboard": True,
            "image_provider_t2i": "custom-1/img",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, seg_ids, [6] * 12)}

        async def _estimated_image_total(resolution: str | None) -> float:
            async def _resolution(_r, _project):
                return resolution

            monkeypatch.setattr(ce, "resolve_image_resolution", _resolution)
            service = CostEstimationService(ConfigResolver(db_factory), db_factory)
            result = await service.compute(project_data, scripts, project_name="proj")
            return sum(seg["estimate"]["image"]["USD"] for seg in result["episodes"][0]["segments"])

        total_4k = await _estimated_image_total("4K")
        assert total_4k > 0
        assert await _estimated_image_total("2K") == pytest.approx(total_4k * 2, abs=2e-5)
        assert await _estimated_image_total(None) == pytest.approx(total_4k * 2, abs=2e-5)

    async def test_grid_estimate_prices_at_resolved_resolution(self, db_factory, monkeypatch):
        """宫格图按执行期生效的分辨率档计价：4K 项目按 4K 单价，未配置回落保底档。

        9 场景在任何档位下都只切一张 grid_9，张数不变，差异只来自单价。
        """
        from lib.script.grid.layout import GRID_FALLBACK_RESOLUTION
        from server.services.admission import cost_estimation as ce

        seg_ids = [f"E1S{i:03d}" for i in range(1, 10)]
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "storyboard",
            "grid_storyboard": True,
            "image_provider_t2i": "gemini-aistudio/gemini-3.1-flash-image",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, seg_ids, [6] * 9)}

        async def _estimated_image_total(resolution: str | None) -> float:
            async def _resolution(_r, _project):
                return resolution

            monkeypatch.setattr(ce, "resolve_image_resolution", _resolution)
            service = CostEstimationService(ConfigResolver(db_factory), db_factory)
            result = await service.compute(project_data, scripts, project_name="proj")
            return sum(seg["estimate"]["image"]["USD"] for seg in result["episodes"][0]["segments"])

        total_2k = await _estimated_image_total("2K")
        total_4k = await _estimated_image_total("4K")
        assert total_2k > 0
        assert total_4k > total_2k
        assert await _estimated_image_total(None) == pytest.approx(
            await _estimated_image_total(GRID_FALLBACK_RESOLUTION)
        )

    async def test_grid_estimate_without_fallback_tier_in_catalog_is_priced(self, db_factory, monkeypatch):
        """目录不含保底档的型号（viduq1 只声明 1080p），未配置分辨率时宫格不下发档位，按价目表默认档计价。"""
        from server.services.admission import cost_estimation as ce

        async def _unset(_r, _project):
            return None

        monkeypatch.setattr(ce, "resolve_image_resolution", _unset)
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "storyboard",
            "grid_storyboard": True,
            "image_provider_t2i": "vidu/viduq1",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, [f"E1S{i:03d}" for i in range(1, 10)], [6] * 9)}

        service = CostEstimationService(ConfigResolver(db_factory), db_factory)
        result = await service.compute(project_data, scripts, project_name="proj")

        segments = result["episodes"][0]["segments"]
        assert sum(seg["estimate"]["image"].get("CNY", 0) for seg in segments) == pytest.approx(0.625, rel=1e-4)

    async def test_project_level_actual_split_by_asset_type(self, db_factory):
        """project-level image 成本应按 output_path 前缀拆分为 characters/scenes/props 三项。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        for sub in ("characters", "scenes", "props"):
            await _seed_call(
                db_factory,
                "proj",
                "image",
                "gemini-3.1-flash-image",
                resolution="1K",
                cost_amount=0.067,
                currency="USD",
                output_path=f"projects/proj/{sub}/a.png",
            )

        result = await service.compute(
            {"title": "T", "content_mode": "narration", "episodes": []},
            {},
            project_name="proj",
        )
        actual = result["project_totals"]["actual"]

        assert "characters" in actual
        assert actual["characters"].get("USD", 0) > 0
        assert "scenes" in actual
        assert actual["scenes"].get("USD", 0) > 0
        assert "props" in actual
        assert actual["props"].get("USD", 0) > 0
        assert "character_and_clue" not in actual

    async def test_dirty_script_skipped_with_warning(self, db_factory, caplog):
        """单集脏脚本(segments=null)不应让整个项目费用估算 5xx;脏集降级为 0 segments
        + warning,其他正常集仍参与估算。"""
        import logging

        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "episodes": [
                {"episode": 1, "title": "Ep1", "script_file": "ep1.json"},
                {"episode": 2, "title": "Ep2-dirty", "script_file": "ep2.json"},
                {"episode": 3, "title": "Ep3", "script_file": "ep3.json"},
            ],
        }
        dirty_script = {
            "episode": 2,
            "title": "Dirty",
            "content_mode": "narration",
            "summary": "t",
            "novel": {"title": "t", "chapter": "c"},
            "segments": None,
        }
        scripts = {
            "ep1.json": _make_script(1, ["E1S001"], [6]),
            "ep2.json": dirty_script,
            "ep3.json": _make_script(3, ["E3S001"], [8]),
        }

        with caplog.at_level(logging.WARNING, logger="server.services.admission.cost_estimation"):
            result = await service.compute(project_data, scripts, project_name="test")

        assert len(result["episodes"]) == 3
        eps_by_episode = {ep["episode"]: ep for ep in result["episodes"]}
        assert len(eps_by_episode[1]["segments"]) == 1
        assert len(eps_by_episode[2]["segments"]) == 0
        assert len(eps_by_episode[3]["segments"]) == 1

        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any("ep2.json" in m for m in warnings), warnings

    async def test_audio_estimate_per_segment_by_characters(self, db_factory):
        """旁白配音预估与结算同一个计算器：novel_text 按条目的「汉字计 2」统计字符数；models 含 audio 条目。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "narration_delivery": "use_tts",
            "audio_backend": "dashscope/qwen3-tts-flash",
            "narration_voice": "Cherry",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        script = _make_script(1, ["E1S001", "E1S002"], [6, 8])
        script["segments"][0]["novel_text"] = "字" * 100
        script["segments"][1]["novel_text"] = ""
        scripts = {"ep1.json": script}

        result = await service.compute(project_data, scripts, project_name="test")

        assert result["models"]["audio"] == {"provider": "dashscope", "model": "qwen3-tts-flash"}
        segments = result["episodes"][0]["segments"]
        assert segments[0]["estimate"]["audio"]["CNY"] == pytest.approx(0.016)
        assert segments[1]["estimate"]["audio"] == {}
        assert result["episodes"][0]["totals"]["estimate"]["audio"]["CNY"] == pytest.approx(0.016)
        assert result["project_totals"]["estimate"]["audio"]["CNY"] == pytest.approx(0.016)

    async def test_post_production_project_has_no_audio_estimate(self, db_factory):
        """后期配音项目即使保留着 TTS 快照也不产生旁白配音预估，全局默认同样不参与。"""
        from lib.config.service import ConfigService

        async with db_factory() as session:
            await ConfigService(session).set_setting("default_audio_backend", "dashscope/qwen3-tts-flash")
            await session.commit()

        service = CostEstimationService(ConfigResolver(db_factory), db_factory)
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "narration_delivery": "post_production",
            "audio_backend": "dashscope/qwen3-tts-flash",
            "narration_voice": "Cherry",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        script = _make_script(1, ["E1S001"], [6])
        script["segments"][0]["novel_text"] = "字" * 100

        result = await service.compute(project_data, {"ep1.json": script}, project_name="test")

        assert result["episodes"][0]["segments"][0]["estimate"]["audio"] == {}

    async def test_audio_actual_costs_included(self, db_factory):
        """旁白实际费用按 segment 聚合进 actual.audio。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        await _seed_call(
            db_factory,
            "proj",
            "audio",
            "qwen3-tts-flash",
            provider="dashscope",
            segment_id="E1S001",
            output_path="a.wav",
            usage_tokens=100,
            cost_amount=0.008,
            currency="CNY",
        )

        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, ["E1S001"], [6])}

        result = await service.compute(project_data, scripts, project_name="proj")

        seg = result["episodes"][0]["segments"][0]
        assert seg["actual"]["audio"]["CNY"] == pytest.approx(0.008)
        assert result["project_totals"]["actual"]["audio"]["CNY"] == pytest.approx(0.008)

    async def test_narration_reference_video_estimate_uses_rounded_up_unit_duration(self, db_factory, monkeypatch):
        """取档向上的 unit：预估金额按取档后的秒数（6s）计，而非剧本原始总时长（5s）。

        Veo 3.1 未设分辨率时请求不携带分辨率，无参考图单元按全集 [4, 6, 8] 取档。
        """
        priced_durations: list[int | None] = []
        original = cost_estimation.price_builtin_call

        def _spy(*, model, media_type, requests, **kwargs):
            if media_type == "video":
                priced_durations.append(requests[0].dimensions["duration"])
            return original(model=model, media_type=media_type, requests=requests, **kwargs)

        monkeypatch.setattr(cost_estimation, "price_builtin_call", _spy)

        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        project_data = {
            "title": "Narration",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "video_provider_i2v": "gemini-aistudio/veo-3.1-generate-preview",
            "target_duration": 30,
            "episodes": [{"episode": 1, "title": "", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_reference_video_script(1, "narration", [("E1U1", 5)])}

        rounded = await service.compute(project_data, scripts, project_name="narration-ref-round")

        seg = rounded["episodes"][0]["segments"][0]
        assert seg["segment_id"] == "E1U1"
        assert seg["duration_seconds"] == 5
        assert seg["estimate"]["video"]
        assert seg["request_projection"]["request_duration"] == 6
        assert priced_durations == [6]
        assert seg["estimate"]["video"] == rounded["episodes"][0]["totals"]["estimate"]["video"]

    async def test_reference_video_estimate_blocks_when_duration_metadata_is_empty(self, db_factory, monkeypatch):
        request_facts = fake_reference_request_facts(
            durations=(),
            provider_id="kling",
            model_id="kling-v3",
            max_reference_images=4,
            resolution="1080p",
        )
        monkeypatch.setattr(
            "server.services.admission.cost_estimation.configured_reference_request_facts",
            lambda _project, _resolver: request_facts,
        )
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)
        project_data = {
            "title": "Narration",
            "content_mode": "narration",
            "generation_mode": "reference_video",
            "episodes": [{"episode": 1, "title": "", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_reference_video_script(1, "narration", [("E1U1", 5)])}

        result = await service.compute(project_data, scripts, project_name="missing-duration-metadata")

        segment = result["episodes"][0]["segments"][0]
        assert segment["estimate"]["video"] == {}
        assert segment["request_projection"]["request_duration"] is None
        assert segment["request_projection"]["problems"] == [
            {
                "code": "reference_supported_durations_missing",
                "blocking": True,
                "unit_id": "E1U1",
                "locations": [{"path": ["duration_seconds"], "line": None}],
                "params": {"provider": "kling", "model": "kling-v3"},
                "action": "configure_video_model",
            }
        ]

    @pytest.mark.parametrize(
        ("generation_mode", "mismatched_script"),
        [
            pytest.param(
                "reference_video", _make_script(1, ["E1S1", "E1S2"], [5, 5]), id="reference-route-with-segments"
            ),
            pytest.param(
                "storyboard",
                _make_reference_video_script(1, "narration", [("E1U1", 6)]),
                id="storyboard-route-with-units",
            ),
        ],
    )
    async def test_mismatched_route_script_produces_no_estimate(self, db_factory, generation_mode, mismatched_script):
        """项目生成模式与剧本骨架失配时不产生预估：估算只认项目生成模式。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        project_data = {
            "title": "Narration",
            "content_mode": "narration",
            "generation_mode": generation_mode,
            "video_provider_i2v": "kling/kling-v3",
            "target_duration": 30,
            "episodes": [{"episode": 1, "title": "", "script_file": "ep1.json"}],
        }
        result = await service.compute(
            project_data, {"ep1.json": mismatched_script}, project_name=f"mismatched-{generation_mode}"
        )

        assert result["episodes"][0]["segments"] == []
        assert not result["project_totals"]["estimate"]["video"]

    async def test_reference_video_estimate_skips_replan_unit_but_keeps_actual(self, db_factory):
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)
        project_data = {
            "title": "Ad",
            "content_mode": "ad",
            "generation_mode": "reference_video",
            "video_provider_i2v": "kling/kling-v3",
            "target_duration": 30,
            "episodes": [{"episode": 1, "title": "", "script_file": "ep1.json"}],
        }
        script = _make_reference_video_script(1, "ad", [("E1U1", 6)])
        await _seed_call(
            db_factory,
            "ad-replan-cost",
            "video",
            "veo-3.1-lite-generate-preview",
            segment_id="E1U1",
            cost_amount=1.23,
            currency="USD",
        )

        baseline = await service.compute(project_data, {"ep1.json": script}, project_name="ad-replan-cost")
        baseline_estimate = baseline["episodes"][0]["segments"][0]["estimate"]["video"]
        assert baseline_estimate
        assert sum(baseline_estimate.values()) > 0

        script["video_units"][0]["needs_replan"] = True
        result = await service.compute(project_data, {"ep1.json": script}, project_name="ad-replan-cost")

        segment = result["episodes"][0]["segments"][0]
        assert segment["estimate"]["video"] == {}
        assert segment["actual"]["video"] == {"USD": 1.23}
        assert result["project_totals"]["actual"]["video"] == {"USD": 1.23}

    async def test_cost_estimation_does_not_hide_unexpected_identity_error(self, db_factory, monkeypatch):
        """意外的程序错误应暴露，而不是作为能力不可用生成伪报价。"""
        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        from tests.fakes import use_video_read_bucket

        async def _raise(self, project, bucket, *, payload=None):
            raise RuntimeError("boom")

        use_video_read_bucket(monkeypatch, _raise)

        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "episodes": [],
        }

        with pytest.raises(RuntimeError, match="boom"):
            await service.compute(project_data, {}, project_name="test_resolution_exc")

    async def test_custom_provider_estimates_use_the_matched_entry_prices(self, db_factory):
        """自定义供应商预估：image/video/audio 按所对应条目的价目表 × 倍率计价，与实际记账同源。"""
        from lib.db.repositories.custom_provider_repo import CustomProviderRepository

        async with db_factory() as session:
            await CustomProviderRepository(session).create_provider(
                display_name="Custom",
                discovery_format="openai",
                base_url="https://api.example.com",
                api_key="k",
                models=[
                    {
                        "model_id": "img",
                        "display_name": "Img",
                        "endpoint": "openai-images",
                        "entry_binding": "xai/grok-imagine-image",
                    },
                    {
                        "model_id": "relay/kling-v2-6",
                        "display_name": "Vid",
                        "endpoint": "openai-video",
                        "capability_overrides": {"durations": [6], "audio_track": "always_off"},
                        "multiplier": 0.5,
                    },
                    {
                        "model_id": "aud",
                        "display_name": "Aud",
                        "endpoint": "openai-tts",
                        "entry_binding": "minimax/speech-2.8-turbo",
                    },
                ],
            )
            await session.commit()

        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "image_provider_t2i": "custom-1/img",
            "video_backend": "custom-1/relay/kling-v2-6",
            "narration_delivery": "use_tts",
            "audio_backend": "custom-1/aud",
            "narration_voice": "alloy",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        script = _make_script(1, ["E1S001"], [6])
        script["segments"][0]["novel_text"] = "字" * 10000
        scripts = {"ep1.json": script}

        result = await service.compute(project_data, scripts, project_name="test-custom")

        assert result["models"]["image"] == {"provider": "custom-1", "model": "img"}
        seg = result["episodes"][0]["segments"][0]
        assert seg["estimate"]["image"]["USD"] == pytest.approx(0.02)
        assert seg["estimate"]["video"]["CNY"] == pytest.approx(0.9)
        assert seg["estimate"]["audio"]["CNY"] == pytest.approx(4.0)
        assert result["project_totals"]["estimate"]["video"]["CNY"] == pytest.approx(0.9)

    async def test_custom_provider_grid_estimate_uses_the_entry_price(self, db_factory):
        """grid 模式下自定义供应商图片单价同样贯通（2K grid 单价 = 条目的每张价格）。"""
        from lib.db.repositories.custom_provider_repo import CustomProviderRepository

        async with db_factory() as session:
            await CustomProviderRepository(session).create_provider(
                display_name="Custom",
                discovery_format="openai",
                base_url="https://api.example.com",
                api_key="k",
                models=[
                    {
                        "model_id": "img",
                        "display_name": "Img",
                        "endpoint": "openai-images",
                        "entry_binding": "xai/grok-imagine-image",
                    },
                ],
            )
            await session.commit()

        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        seg_ids = [f"E1S{i:03d}" for i in range(1, 10)]
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "storyboard",
            "grid_storyboard": True,
            "image_provider_t2i": "custom-1/img",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, seg_ids, [6] * 9)}

        result = await service.compute(project_data, scripts, project_name="test-grid-custom")

        segments = result["episodes"][0]["segments"]
        for seg in segments:
            assert seg["estimate"]["image"]["USD"] == pytest.approx(round(0.02 / 9, 6))
        assert result["episodes"][0]["totals"]["estimate"]["image"]["USD"] == pytest.approx(0.02, abs=1e-4)

    async def test_grid_estimate_counts_every_chunk_of_oversized_group(self, db_factory):
        """超过单张格数上限的分组按切块后的张数计价，与入队实际产出的宫格张数一致。"""
        from lib.db.repositories.custom_provider_repo import CustomProviderRepository
        from lib.script.grid.layout import plan_grid_chunks

        async with db_factory() as session:
            await CustomProviderRepository(session).create_provider(
                display_name="Custom",
                discovery_format="openai",
                base_url="https://api.example.com",
                api_key="k",
                models=[
                    {
                        "model_id": "img",
                        "display_name": "Img",
                        "endpoint": "openai-images",
                        "entry_binding": "xai/grok-imagine-image",
                    },
                ],
            )
            await session.commit()

        resolver = ConfigResolver(db_factory)
        service = CostEstimationService(resolver, db_factory)

        seg_ids = [f"E1S{i:03d}" for i in range(1, 13)]
        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "generation_mode": "storyboard",
            "grid_storyboard": True,
            "aspect_ratio": "9:16",
            "image_provider_t2i": "custom-1/img",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, seg_ids, [6] * 12)}

        result = await service.compute(project_data, scripts, project_name="test-grid-oversized")

        expected_grids = len(plan_grid_chunks(seg_ids, "9:16", allow_large_grid=False))
        assert expected_grids == 2
        assert result["episodes"][0]["totals"]["estimate"]["image"]["USD"] == pytest.approx(
            0.02 * expected_grids, abs=1e-4
        )


class TestUnpricedCosts:
    """预估与实际两侧标出没有价格的部分，让界面区分真实的 0 与未知。"""

    async def test_custom_model_without_price_is_reported_on_both_sides(self, db_factory):
        from lib.db.repositories.custom_provider_repo import CustomProviderRepository

        async with db_factory() as session:
            await CustomProviderRepository(session).create_provider(
                display_name="Relay",
                discovery_format="openai",
                base_url="https://api.example.com",
                api_key="k",
                models=[
                    {"model_id": "img", "display_name": "Img", "endpoint": "openai-images"},
                    {
                        "model_id": "vid",
                        "display_name": "Vid",
                        "endpoint": "openai-video",
                        "capability_overrides": {"durations": [6]},
                        "multiplier": 0.0,
                    },
                ],
            )
            await session.commit()
        await _seed_call(
            db_factory, "test-unpriced", "image", "img", provider="custom-1", segment_id="E1S001", unpriced=True
        )
        await _seed_call(db_factory, "test-unpriced", "video", "vid", provider="custom-1", segment_id="E1S001")

        project_data = {
            "title": "Test",
            "content_mode": "narration",
            "image_provider_t2i": "custom-1/img",
            "video_provider_i2v": "custom-1/vid",
            "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
        }
        scripts = {"ep1.json": _make_script(1, ["E1S001", "E1S002"], [6, 6])}

        result = await CostEstimationService(ConfigResolver(db_factory), db_factory).compute(
            project_data, scripts, project_name="test-unpriced"
        )

        unpriced_img = {"call_type": "image", "provider": "custom-1", "provider_name": "Relay", "model": "img"}
        assert result["unpriced"]["estimate"] == [{**unpriced_img, "count": 2}]
        assert result["unpriced"]["actual"] == [{**unpriced_img, "count": 1}]
        assert result["missing_local_calls"] is False

    async def test_zero_cost_call_is_not_reported_as_unpriced(self, db_factory):
        """未计价看费用是否为 NULL：记为 0 的调用是真实的 0，模型有没有价格都不改变这一点。"""
        await _seed_call(
            db_factory,
            "test-zero",
            "image",
            "img",
            provider="custom-1",
            segment_id="E1S001",
            cost_amount=0.0,
            currency="USD",
        )
        await _seed_call(
            db_factory, "test-zero", "video", "vid", provider="custom-1", segment_id="E1S001", unpriced=True
        )
        await _seed_call(
            db_factory, "test-zero", "video", "vid", provider="custom-1", segment_id="E1S002", unpriced=True
        )

        result = await CostEstimationService(ConfigResolver(db_factory), db_factory).compute(
            {"title": "Test", "content_mode": "narration", "episodes": []}, {}, project_name="test-zero"
        )

        assert result["unpriced"]["actual"] == [
            {"call_type": "video", "provider": "custom-1", "provider_name": "custom-1", "model": "vid", "count": 2}
        ]


class TestImageBatchEstimate:
    """整批图片预估与结算同一个目录查询与计算器：用量由调用通道按请求事实推出。"""

    async def test_openai_output_tokens_estimated_from_size_and_quality(self, db_factory, monkeypatch):
        from lib.catalog import query
        from server.services.admission.cost_estimation import estimate_image_batch_cost
        from tests.catalog_support import install_catalog, with_entry_facts

        bases = {"low": 16, "medium": 48, "high": 96}
        install_catalog(
            monkeypatch, with_entry_facts(query.factory_snapshot(), "openai", "gpt-image-2", output_token_bases=bases)
        )

        project = {
            "title": "T",
            "content_mode": "narration",
            "image_provider_t2i": "openai/gpt-image-2",
            "model_settings": {"openai/gpt-image-2": {"resolution": "1K"}},
        }

        estimated = await estimate_image_batch_cost(
            project, ["t2i", "t2i"], aspect_ratio="1:1", resolver=ConfigResolver(db_factory), session_factory=db_factory
        )

        assert estimated.total == {"USD": pytest.approx(2 * 1756 * 30 / 1_000_000)}
        assert estimated.unpriced_count == 0

    async def test_openai_scaled_output_tokens_flow_into_the_batch_estimate(self, db_factory, monkeypatch):
        from arcreel_catalog_core import ScaledOutputTokenBase
        from lib.catalog import query
        from server.services.admission.cost_estimation import estimate_image_batch_cost
        from tests.catalog_support import install_catalog, with_entry_facts

        install_catalog(
            monkeypatch,
            with_entry_facts(
                query.factory_snapshot(),
                "openai",
                "gpt-image-2",
                output_token_bases={"high": 48, "xhigh": 64, "max": 96},
                output_token_scaled_bases={
                    "low": ScaledOutputTokenBase(base=16, multiplier=4.2),
                    "medium": ScaledOutputTokenBase(base=24, multiplier=3.3),
                },
            ),
        )
        project = {
            "title": "T",
            "content_mode": "narration",
            "image_provider_t2i": "openai/gpt-image-2",
            "model_settings": {"openai/gpt-image-2": {"resolution": "1K"}},
        }

        estimated = await estimate_image_batch_cost(
            project, ["t2i", "t2i"], aspect_ratio="1:1", resolver=ConfigResolver(db_factory), session_factory=db_factory
        )

        assert estimated.total == {"USD": pytest.approx(2 * 1449 * 30 / 1_000_000)}
        assert estimated.unpriced_count == 0

    async def test_openai_quality_without_any_base_stays_unpriced(self, db_factory, monkeypatch):
        """旧实例看到的 2.6 条目只有 high/xhigh/max 基数：1K（medium）记为未定价，不按 0 估。"""
        from lib.catalog import query
        from server.services.admission.cost_estimation import estimate_image_batch_cost
        from tests.catalog_support import install_catalog, with_entry_facts

        install_catalog(
            monkeypatch,
            with_entry_facts(
                query.factory_snapshot(),
                "openai",
                "gpt-image-2",
                output_token_bases={"high": 48, "xhigh": 64, "max": 96},
            ),
        )
        project = {
            "title": "T",
            "content_mode": "narration",
            "image_provider_t2i": "openai/gpt-image-2",
            "model_settings": {"openai/gpt-image-2": {"resolution": "1K"}},
        }

        estimated = await estimate_image_batch_cost(
            project, ["t2i", "t2i"], aspect_ratio="1:1", resolver=ConfigResolver(db_factory), session_factory=db_factory
        )

        assert estimated.total == {}
        assert estimated.unpriced_count == 2

    async def test_unknown_reference_count_is_unpriced_when_references_are_billed(self, db_factory):
        from server.services.admission.cost_estimation import estimate_image_batch_cost

        project = {
            "title": "T",
            "content_mode": "narration",
            "image_provider_t2i": "agnes/agnes-image-2.5-flash",
            "image_provider_i2i": "agnes/agnes-image-2.5-flash",
        }
        resolver = ConfigResolver(db_factory)

        t2i = await estimate_image_batch_cost(
            project, ["t2i"], aspect_ratio="9:16", resolver=resolver, session_factory=db_factory
        )
        assert (t2i.total, t2i.unpriced_count) == ({"USD": pytest.approx(0.01)}, 0)
        i2i = await estimate_image_batch_cost(
            project, ["i2i"], aspect_ratio="9:16", resolver=resolver, session_factory=db_factory
        )
        assert (i2i.total, i2i.unpriced_count) == ({}, 1)
        assert i2i.to_payload() == {"estimated_cost": None, "unpriced_count": 1}

    async def test_batch_totals_the_priced_images_and_counts_the_unpriced_ones(self, db_factory):
        """一批里文生图能定价、图生图算不出价：合计只含文生图，图生图的张数列入未定价。"""
        from server.services.admission.cost_estimation import estimate_image_batch_cost

        project = {
            "title": "T",
            "content_mode": "narration",
            "image_provider_t2i": "agnes/agnes-image-2.5-flash",
            "image_provider_i2i": "agnes/agnes-image-2.5-flash",
        }

        estimated = await estimate_image_batch_cost(
            project,
            ["t2i", "i2i", "t2i", "i2i", "i2i"],
            aspect_ratio="9:16",
            resolver=ConfigResolver(db_factory),
            session_factory=db_factory,
        )

        assert estimated.total == {"USD": pytest.approx(0.02)}
        assert estimated.unpriced_count == 3
        assert estimated.to_payload() == {"estimated_cost": {"USD": pytest.approx(0.02)}, "unpriced_count": 3}

    async def test_lane_whose_provider_cannot_be_resolved_counts_all_its_images_as_unpriced(
        self, db_factory, monkeypatch
    ):
        from lib.video_runtime.image_resolution import ImageRuntime
        from server.services.admission.cost_estimation import estimate_image_batch_cost
        from tests.fakes import use_image_read_identity

        real = ImageRuntime.read_identity

        async def resolve(self, project, bucket, *, payload=None):
            if bucket == "i2i":
                raise ValueError("没有配置图片供应商")
            return await real(self, project, bucket, payload=payload)

        use_image_read_identity(monkeypatch, resolve)
        project = {
            "title": "T",
            "content_mode": "narration",
            "image_provider_t2i": "agnes/agnes-image-2.5-flash",
        }

        estimated = await estimate_image_batch_cost(
            project,
            ["t2i", "i2i", "i2i"],
            aspect_ratio="9:16",
            resolver=ConfigResolver(db_factory),
            session_factory=db_factory,
        )

        assert estimated.total == {"USD": pytest.approx(0.01)}
        assert estimated.unpriced_count == 2

    async def test_empty_batch_has_nothing_to_price(self, db_factory):
        from server.services.admission.cost_estimation import estimate_image_batch_cost

        estimated = await estimate_image_batch_cost(
            {"title": "T"}, [], aspect_ratio="9:16", resolver=ConfigResolver(db_factory), session_factory=db_factory
        )

        assert (estimated.total, estimated.unpriced_count) == ({}, 0)


_QUALITY_TOKEN_BASES = {"low": 16, "medium": 48, "high": 96}


class TestSelectedImageQuality:
    """预估与执行取同一个生效的画质：项目存了画质、模型有画质选项时按它估输出 token（docs/adr/0104）。"""

    def _install(self, monkeypatch, *, qualities: tuple[str, ...]) -> None:
        from tests.catalog_support import with_entry_facts

        install_catalog(
            monkeypatch,
            with_entry_facts(
                catalog.factory_snapshot(),
                "openai",
                "gpt-image-2",
                output_token_bases=_QUALITY_TOKEN_BASES,
                qualities=qualities,
            ),
        )

    @staticmethod
    def _usd(tokens: int) -> float:
        return tokens * 30 / 1_000_000

    @pytest.mark.parametrize(
        ("resolution", "quality", "qualities", "tokens"),
        [
            ("1K", "low", ("low", "medium", "high"), 138),
            ("2K", "low", ("low", "medium", "high"), 205),
            ("1K", None, ("low", "medium", "high"), 1234),
            ("1K", "low", (), 1234),
        ],
    )
    async def test_batch_estimate_uses_the_effective_quality(
        self, db_factory, monkeypatch, resolution, quality, qualities, tokens
    ):
        from server.services.admission.cost_estimation import estimate_image_batch_cost

        self._install(monkeypatch, qualities=qualities)
        settings: dict[str, str] = {"resolution": resolution}
        if quality is not None:
            settings["quality"] = quality
        project = {
            "title": "T",
            "content_mode": "narration",
            "image_provider_t2i": "openai/gpt-image-2",
            "model_settings": {"openai/gpt-image-2": settings},
        }

        estimated = await estimate_image_batch_cost(
            project, ["t2i"], aspect_ratio="9:16", resolver=ConfigResolver(db_factory), session_factory=db_factory
        )

        assert estimated.total == {"USD": pytest.approx(self._usd(tokens))}
        assert estimated.unpriced_count == 0

    @pytest.mark.parametrize("endpoint", ["openai-images", "openrouter-images"])
    async def test_custom_provider_estimate_follows_the_endpoint_channel_fact(self, db_factory, monkeypatch, endpoint):
        """自定义供应商按模型行的端点求有效画质可选值：OpenAI Images 端点按存值估，OpenRouter 端点忽略存值。"""
        from lib.db.repositories.custom_provider_repo import CustomProviderRepository
        from server.services.admission.cost_estimation import estimate_image_batch_cost

        self._install(monkeypatch, qualities=("low", "medium", "high"))
        async with db_factory() as session:
            await CustomProviderRepository(session).create_provider(
                display_name="Relay",
                discovery_format="openai",
                base_url="https://api.example.com",
                api_key="k",
                models=[{"model_id": "gpt-image-2", "display_name": "GPT Image 2", "endpoint": endpoint}],
            )
            await session.commit()

        async def _estimate(settings: dict[str, str]):
            project = {
                "title": "T",
                "content_mode": "narration",
                "image_provider_t2i": "custom-1/gpt-image-2",
                "model_settings": {"custom-1/gpt-image-2": settings},
            }
            return await estimate_image_batch_cost(
                project, ["t2i"], aspect_ratio="9:16", resolver=ConfigResolver(db_factory), session_factory=db_factory
            )

        selected = await _estimate({"resolution": "1K", "quality": "low"})
        unselected = await _estimate({"resolution": "1K"})
        if endpoint == "openai-images":
            assert selected.total == {"USD": pytest.approx(self._usd(138))}
            assert unselected.total == {"USD": pytest.approx(self._usd(1234))}
        else:
            assert (selected.total, selected.unpriced_count) == (unselected.total, unselected.unpriced_count)

    async def test_case_differing_quality_is_sent_but_has_no_output_estimate(self, db_factory, monkeypatch):
        from server.services.admission.cost_estimation import estimate_image_batch_cost

        self._install(monkeypatch, qualities=("low", "medium", "high"))
        project = {
            "title": "T",
            "content_mode": "narration",
            "image_provider_t2i": "openai/gpt-image-2",
            "model_settings": {"openai/gpt-image-2": {"resolution": "1K", "quality": "LOW"}},
        }

        estimated = await estimate_image_batch_cost(
            project, ["t2i"], aspect_ratio="9:16", resolver=ConfigResolver(db_factory), session_factory=db_factory
        )

        assert (estimated.total, estimated.unpriced_count) == ({}, 1)

    @pytest.mark.parametrize("grid", [False, True])
    async def test_storyboard_and_grid_estimates_use_the_effective_quality(self, db_factory, monkeypatch, grid):
        self._install(monkeypatch, qualities=("low", "medium", "high"))
        seg_ids = [f"E1S{i:03d}" for i in range(1, 10)]
        scripts = {"ep1.json": _make_script(1, seg_ids, [6] * 9)}

        async def _episode_image_usd(settings: dict[str, str]) -> float:
            project_data = {
                "title": "Test",
                "content_mode": "narration",
                "generation_mode": "storyboard",
                "grid_storyboard": grid,
                "image_provider_t2i": "openai/gpt-image-2",
                "model_settings": {"openai/gpt-image-2": settings},
                "episodes": [{"episode": 1, "title": "Ep1", "script_file": "ep1.json"}],
            }
            service = CostEstimationService(ConfigResolver(db_factory), db_factory)
            result = await service.compute(project_data, scripts, project_name="proj")
            return result["episodes"][0]["totals"]["estimate"]["image"]["USD"]

        images = 1 if grid else 9
        assert await _episode_image_usd({"resolution": "1K", "quality": "low"}) == pytest.approx(
            images * self._usd(138), abs=1e-5
        )
        assert await _episode_image_usd({"resolution": "2K", "quality": "low"}) == pytest.approx(
            images * self._usd(205), abs=1e-5
        )
        assert await _episode_image_usd({"resolution": "1K"}) == pytest.approx(images * self._usd(1234), abs=1e-5)
