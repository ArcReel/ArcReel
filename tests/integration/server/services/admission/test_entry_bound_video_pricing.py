"""绑定模型目录条目的不透明模型 ID：预估、报价、结算计量与同条目的官方模型一致，请求里仍是原 API 模型 ID。

走生产配置路径：真实数据库里的自定义供应商与凭证、``ConfigResolver`` 求出的请求事实与音频计价参数、
``assemble_backend``（自定义供应商经 ``create_custom_backend``）装配的调用通道、``quote_video_request`` 读库报价。
不替换请求事实，不发出网络请求。
"""

from dataclasses import replace
from pathlib import Path

import pytest

from arcreel_market_core.video_backend_contract import (
    VideoAudioMode,
    VideoCapabilities,
    VideoGenerationRequest,
    VideoGenerationResult,
)
from lib.backends.video_backends.registry import backend_metered_usage
from lib.catalog import query as catalog
from lib.config.resolver import ConfigResolver, ProviderModel
from lib.custom_provider import make_provider_id
from lib.custom_provider.metering import load_custom_price_source
from lib.db.repositories.credential_repository import CredentialRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.generation.video_request_facts import (
    VideoRequestCostFacts,
    VideoRequestFacts,
)
from lib.video_runtime.assembly import assemble_video
from lib.video_runtime.builtin import builtin_video_metered_usage
from lib.video_runtime.resolution import VideoRuntime, read_video_request_facts
from server.services.admission.cost_estimation import quote_video_request
from tests.fakes import bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_form_fields

OPAQUE = "ep-20261103-opaque"
SEEDANCE_2 = "doubao-seedance-2-0-260128"
SEEDANCE_2_ENTRY = "bytedance/doubao-seedance-2.0"


@pytest.fixture(autouse=True)
def _reset_user_added_models():
    yield
    catalog.install_user_added_models(())


async def _custom_provider(db_factory, endpoint: str, models: list[dict]) -> str:
    async with db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转",
            discovery_format="openai",
            base_url="https://relay.example.test",
            api_key="TEST-relay-key-0001",
            models=[{"display_name": m["model_id"], "endpoint": endpoint, **m} for m in models],
        )
        await session.commit()
        return make_provider_id(provider.id)


async def _facts(resolver: ConfigResolver, provider_id: str, model_id: str) -> VideoRequestFacts:
    project = {"generation_mode": "storyboard", "video_provider_i2v": f"{provider_id}/{model_id}"}
    facts = await read_video_request_facts(
        project,
        route="storyboard",
        generation_type="i2v",
        resolver=resolver,
    )
    assert isinstance(facts, VideoRequestFacts), facts
    return facts


def _sent_request(facts: VideoRequestFacts, **fields: object) -> VideoGenerationRequest:
    base: dict[str, object] = {
        "prompt": "p",
        "output_path": Path("out.mp4"),
        "aspect_ratio": "16:9",
        "duration_seconds": 5,
        "resolution": facts.resolution,
        "start_image": Path("storyboard.png"),
        "generate_audio": facts.requested_generate_audio,
    }
    base.update(fields)
    return VideoGenerationRequest(**base)


async def _quote_and_usage(db_factory, provider_id: str, model_id: str):
    """一个模型的报价与执行时调用通道上报的预估、结算计量，全部按生产配置求得。"""
    resolver = ConfigResolver(db_factory)
    facts = await _facts(resolver, provider_id, model_id)
    quote = await quote_video_request(
        VideoRequestCostFacts(facts, 5, aspect_ratio="16:9", has_first_frame=True), db_factory
    )
    target = await VideoRuntime(resolver).materialized(ProviderModel(provider_id, model_id))
    backend = await assemble_video(target.spec)
    request = _sent_request(facts)
    result = VideoGenerationResult(
        video_path=Path("out.mp4"), provider=provider_id, model=model_id, duration_seconds=5, usage_tokens=108_000
    )
    return quote, backend, backend_metered_usage(backend, request), backend_metered_usage(backend, request, result)


async def test_custom_opaque_seedance_id_is_quoted_and_metered_like_the_official_model(db_factory):
    """自定义供应商的不透明 ID 绑定 Seedance 2.0：按 2.0 像素表估算视频 token，不上报服务档，报价与官方 ID 相同。"""
    provider_id = await _custom_provider(
        db_factory,
        "ark-seedance-2",
        [
            {"model_id": OPAQUE, "is_default": True, "entry_binding": SEEDANCE_2_ENTRY},
            {"model_id": SEEDANCE_2},
        ],
    )

    opaque_quote, backend, opaque_estimate, opaque_settled = await _quote_and_usage(db_factory, provider_id, OPAQUE)
    official_quote, _, official_estimate, official_settled = await _quote_and_usage(db_factory, provider_id, SEEDANCE_2)

    assert backend.model == OPAQUE
    assert opaque_estimate.quantities["video_tokens"] == pytest.approx(108_000)
    assert "service_tier" not in opaque_estimate.dimensions
    assert opaque_estimate == official_estimate
    assert opaque_settled == official_settled
    assert opaque_quote.unpriced_reason is None
    assert (opaque_quote.amount, opaque_quote.currency) == (official_quote.amount, official_quote.currency)


async def test_custom_opaque_id_on_the_seedance_1_endpoint_keeps_the_conservative_metering(db_factory):
    """未绑定条目的不透明 ID 挂 1.x 端点（迁移按拆分前的认定回填）：没有视频 token 估算，按请求带的服务档上报，报价记为未定价。"""
    provider_id = await _custom_provider(db_factory, "ark-seedance-1", [{"model_id": OPAQUE, "is_default": True}])

    quote, _, estimate, _ = await _quote_and_usage(db_factory, provider_id, OPAQUE)

    assert "video_tokens" not in estimate.quantities
    assert estimate.dimensions["service_tier"] == "standard"
    assert quote.amount is None


async def test_builtin_user_added_seedance_id_is_quoted_and_metered_like_the_official_model(db_factory):
    """内置方舟下用户添加的不透明 ID 绑定 Seedance 2.0：报价与结算计量与清单里的官方模型相同。"""
    async with db_factory() as session:
        await CredentialRepository(session).create(provider="ark", name="主 Key", api_key="TEST-ark-inference-key-0001")
        await session.commit()
    catalog.install_user_added_models([catalog.UserAddedModel("ark", OPAQUE, "video", entry_binding=SEEDANCE_2_ENTRY)])

    opaque_quote, backend, opaque_estimate, opaque_settled = await _quote_and_usage(db_factory, "ark", OPAQUE)
    official_quote, _, official_estimate, official_settled = await _quote_and_usage(db_factory, "ark", SEEDANCE_2)

    assert backend.model == OPAQUE
    assert "service_tier" not in opaque_estimate.dimensions
    assert opaque_estimate == official_estimate
    assert opaque_settled == official_settled
    assert opaque_quote.unpriced_reason is None
    assert (opaque_quote.amount, opaque_quote.currency) == (official_quote.amount, official_quote.currency)


@pytest.mark.parametrize(("official", "generates_audio"), [("kling-v3", True), ("kling-v2-6", False)])
async def test_builtin_user_added_kling_id_takes_the_entry_audio_pricing_parameter(
    db_factory, official: str, generates_audio: bool
):
    """内置可灵下用户添加的不透明 ID：选择与官方模型相同的端点、绑定相同的条目后，默认执行档的音频计价参数一致。

    v3 有声不受分辨率约束，默认档按有声计价；v2-6 有声只支持 1080P，没有档位上下文时保守按无声计价。
    """
    catalog.install_user_added_models(
        [
            catalog.UserAddedModel(
                "kling",
                OPAQUE,
                "video",
                entry_binding=f"kuaishou/{official}",
                endpoint=catalog.provider_model_endpoint("kling", official, "video"),
            )
        ]
    )
    resolver = ConfigResolver(db_factory)

    opaque = await _facts(resolver, "kling", OPAQUE)
    expected = await _facts(resolver, "kling", official)

    assert opaque.generate_audio is expected.generate_audio is generates_audio


@pytest.mark.parametrize("model", [OPAQUE, "kling-v2-6"])
async def test_custom_kling_id_bound_to_v2_6_meters_720p_as_silent(db_factory, model: str):
    """自定义可灵端点上绑定 v2-6 的不透明 ID：720P 档请求档位收窄为无声，结算计量按无声上报，与官方 ID 一致。"""
    provider_id = await _custom_provider(
        db_factory,
        "kling-video-pro-audio",
        [{"model_id": model, "is_default": True, "entry_binding": "kuaishou/kling-v2-6" if model == OPAQUE else None}],
    )
    resolver = ConfigResolver(db_factory)
    facts = await _facts(resolver, provider_id, model)
    target = await VideoRuntime(resolver).materialized(ProviderModel(provider_id, model))
    backend = await assemble_video(target.spec)
    request = _sent_request(
        facts, resolution="720p", generate_audio=True, video_capabilities=backend.video_capabilities_for_tier("std")
    )

    usage = backend_metered_usage(backend, request)

    assert backend.model == model
    assert usage is not None
    assert usage.dimensions["audio"] is False
    assert usage.dimensions["resolution"] == "720p"


@pytest.mark.parametrize("custom", [True, False], ids=["custom", "builtin"])
async def test_openai_size_override_drives_submission_estimate_and_resume(db_factory, tmp_path, custom):
    overrides = {"resolutions": ["704x1280", "1280x704"]}
    if custom:
        provider_id = await _custom_provider(
            db_factory,
            "openai-video",
            [
                {
                    "model_id": OPAQUE,
                    "is_default": True,
                    "entry_binding": SEEDANCE_2_ENTRY,
                    "capability_overrides": overrides,
                }
            ],
        )
    else:
        provider_id = "openai"
        async with db_factory() as session:
            await CredentialRepository(session).create(provider=provider_id, name="Key", api_key="TEST-openai-key-0001")
            await session.commit()
        catalog.install_user_added_models(
            [
                catalog.UserAddedModel(
                    provider_id, OPAQUE, "video", entry_binding=SEEDANCE_2_ENTRY, capability_overrides=overrides
                )
            ]
        )

    target = await VideoRuntime(ConfigResolver(db_factory)).materialized(ProviderModel(provider_id, OPAQUE))
    backend = await assemble_video(target.spec)
    request = VideoGenerationRequest(
        prompt="p", output_path=tmp_path / "out.mp4", aspect_ratio="16:9", resolution="720p", duration_seconds=4
    )
    resumed = replace(request, video_capabilities=VideoCapabilities(audio_track=VideoAudioMode.ALWAYS_OFF))
    if custom:
        async with db_factory() as session:
            source = await load_custom_price_source(session, provider_id, OPAQUE)
        assert source is not None
        estimates = [source.video_usage(OPAQUE, req) for req in (request, resumed)]
    else:
        estimates = [builtin_video_metered_usage(provider_id, OPAQUE, req) for req in (request, resumed)]

    with capture_http() as router, bounded_poll_clock():
        job = {"id": "vid", "model": OPAQUE, "seconds": "4", "status": "completed"}
        create = router.post(url__regex=r"/v1/videos$").respond(200, json=job)
        router.get(url__regex=r"/v1/videos/vid$").respond(200, json=job)
        router.get(url__regex=r"/v1/videos/vid/content$").respond(200, content=b"video")
        result = await backend.generate(request)
        resumed_result = await backend.resume_video("vid", resumed)
    assert request_form_fields(only_request(create))["size"] == "1280x704"
    settled = backend_metered_usage(backend, request, result)
    resume_usage = backend_metered_usage(backend, resumed, resumed_result)
    for usage in [*estimates, settled, resume_usage]:
        assert usage is not None
        assert usage.dimensions["resolution"] == "704p"
    assert resume_usage is not None
    assert estimates[1].dimensions["audio"] is resume_usage.dimensions["audio"] is False
