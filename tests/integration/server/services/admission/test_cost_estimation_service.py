"""图片与视频报价和结算口径。"""

from pathlib import Path

import pytest

from arcreel_market_core.video_backend_contract import VideoGenerationRequest, VideoGenerationResult
from lib.backends.video_backends.ark import Seedance2VideoBackend
from lib.billing.usage_summary import aggregate_usage
from lib.catalog import query as catalog
from lib.config.resolver import ConfigResolver
from lib.db.repositories.usage_repo import SettlementInput, UsageFilters, UsageRepository
from lib.generation.video_request_facts import (
    VideoRequestCostFacts,
    VideoRequestFacts,
)
from lib.video_runtime.builtin import builtin_video_metered_usage
from lib.video_runtime.resolution import read_video_request_facts
from server.services.admission.cost_estimation import quote_video_request
from tests.catalog_support import install_catalog, with_entry_changes
from tests.factories import make_video_request_facts

pytestmark = pytest.mark.usefixtures("bound_db_factory")


@pytest.fixture(autouse=True)
def active_video_pricing_models(monkeypatch):
    """费用用例验证请求与计量，关停行为由生命周期用例验证。"""
    data = catalog.factory_snapshot()
    for model in ("veo-3.1-generate-preview", "veo-3.1-fast-generate-preview", "veo-3.1-lite-generate-preview"):
        data = with_entry_changes(data, "gemini-aistudio", model, discontinued=False, shutdown_date=None)
    install_catalog(monkeypatch, data)


class TestVideoQuote:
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
        executed = await read_video_request_facts(
            project,
            route=generation_mode,
            generation_type="i2v",
            resolver=ConfigResolver(db_factory),
        )
        assert isinstance(executed, VideoRequestFacts)
        quote = await quote_video_request(
            VideoRequestCostFacts(executed, duration, "9:16", has_first_frame=generation_mode == "storyboard"),
            db_factory,
        )
        assert quote is not None
        assert quote.amount is not None
        assert quote.amount > 0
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
            rows = await usage.fetch_summary_rows(filters=UsageFilters(project_name="test-pricing-source"))
        assert aggregate_usage(rows).to_dict()["cost"] == {quote.currency: quote.amount}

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
    """预估与执行取同一个生效的画质：项目存了画质、模型有画质选项时按它估输出 token（ADR 0015）。"""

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
