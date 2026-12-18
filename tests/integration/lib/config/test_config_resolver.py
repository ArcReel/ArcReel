import pytest

from lib.catalog.errors import ModelNotInCatalogError
from lib.config.recommended_models import FROZEN_SETTING_KEY
from lib.config.resolver import (
    ConfigResolver,
    VideoBucketCapabilityError,
)
from lib.config.service import (
    ConfigService,
)
from lib.generation.spec import resolve_target_settings
from lib.video_runtime.image_resolution import ImageRuntime
from lib.video_runtime.resolution import VideoRuntime


class TestSessionReuse:
    """验证 session() 上下文管理器的 session 复用行为。"""

    async def test_session_context_manager_reuses_single_session(self, db_factory):
        """resolver.session() 下多次调用只创建 1 个 session。"""
        call_count = 0
        real_call = db_factory.__call__

        def counting_factory():
            nonlocal call_count
            call_count += 1
            return real_call()

        resolver = ConfigResolver(counting_factory)

        call_count = 0
        await resolver.video_generate_audio()
        await resolver.narration_defaults()
        assert call_count == 2, f"不使用 session() 应创建 2 个 session，实际 {call_count}"

        call_count = 0
        async with resolver.session() as r:
            await r.video_generate_audio()
            await r.narration_defaults()
            await r.provider_config("gemini-aistudio")
        assert call_count == 1, f"使用 session() 应只创建 1 个 session，实际 {call_count}"


class TestLayeredBackendSkeleton:
    """「默认 + 任务类型桶」四级解析优先级：项目桶 > 项目默认 > 全局桶 > 全局默认 > 未配置。"""

    @pytest.mark.parametrize("p_bucket", [False, True])
    @pytest.mark.parametrize("p_def", [False, True])
    @pytest.mark.parametrize("g_bucket", [False, True])
    @pytest.mark.parametrize("g_def", [False, True])
    async def test_four_level_priority_all_combinations(self, db_factory, p_bucket, p_def, g_bucket, g_def):
        from lib.config.resolver import NoAvailableProviderError

        async with db_factory() as session:
            svc = ConfigService(session)
            await svc.set_setting(FROZEN_SETTING_KEY, "[]")
            if g_bucket:
                await svc.set_setting("default_image_backend_t2i", "ark/doubao-seedream-4-0-250828")
            if g_def:
                await svc.set_setting("default_image_backend", "ark/doubao-seedream-4-5-251128")
            await session.commit()

        project = {}
        if p_bucket:
            project["image_provider_t2i"] = "openai/gpt-image-1.5"
        if p_def:
            project["default_image_backend"] = "grok/grok-imagine-image"

        runtime = ImageRuntime(ConfigResolver(db_factory))
        if not (p_bucket or p_def or g_bucket or g_def):
            with pytest.raises(NoAvailableProviderError):
                await runtime.read_identity(project, "t2i")
            return

        resolved, _ = await runtime.read_identity(project, "t2i")
        if p_bucket:
            assert (resolved.provider_id, resolved.model_id) == ("openai", "gpt-image-1.5")
        elif p_def:
            assert (resolved.provider_id, resolved.model_id) == ("grok", "grok-imagine-image")
        elif g_bucket:
            assert (resolved.provider_id, resolved.model_id) == ("ark", "doubao-seedream-4-0-250828")
        else:
            assert (resolved.provider_id, resolved.model_id) == ("ark", "doubao-seedream-4-5-251128")

    async def test_empty_global_bucket_follows_default(self, db_factory):
        """全局桶键存在但为空字符串 → 回退全局默认层。"""
        async with db_factory() as session:
            svc = ConfigService(session)
            await svc.set_setting("default_image_backend_t2i", "")
            await svc.set_setting("default_image_backend", "ark/doubao-seedream-4-5-251128")
            await session.commit()
        resolved, _ = await ImageRuntime(ConfigResolver(db_factory)).read_identity(None, "t2i")
        assert (resolved.provider_id, resolved.model_id) == ("ark", "doubao-seedream-4-5-251128")

    async def test_project_bare_provider_is_rejected(self, db_factory):
        """项目层的裸内置供应商报错，不按目录推荐补模型，也不回退全局默认（ADR 0013）。"""
        async with db_factory() as session:
            await ConfigService(session).set_setting("default_image_backend", "ark/doubao-seedream-4-5-251128")
            await session.commit()
        with pytest.raises(ModelNotInCatalogError):
            await ImageRuntime(ConfigResolver(db_factory)).read_identity({"image_provider_t2i": "openai"}, "t2i")

    @pytest.mark.parametrize(
        "chosen",
        [
            pytest.param(None, id="deleted"),
            pytest.param({"endpoint": "openai-video"}, id="wrong-media"),
            pytest.param({"endpoint": "openai-images-generations", "is_enabled": False}, id="disabled"),
        ],
    )
    async def test_unavailable_shot_image_model_does_not_switch_to_provider_default(self, db_factory, chosen):
        from lib.db.repositories.custom_provider_repo import CustomProviderRepository

        models = [
            {"model_id": "spare", "display_name": "Spare", "endpoint": "openai-images-generations", "is_default": True}
        ]
        if chosen is not None:
            models.append({"model_id": "chosen", "display_name": "Chosen", **chosen})
        async with db_factory() as session:
            provider = await CustomProviderRepository(session).create_provider(
                display_name="Relay",
                discovery_format="openai",
                base_url="https://example.com",
                api_key="k",
                models=models,
            )
            await session.commit()

        project = resolve_target_settings({}, {"image_model": f"{provider.provider_id}/chosen"})
        with pytest.raises(ModelNotInCatalogError) as exc:
            await ImageRuntime(ConfigResolver(db_factory)).resolve(project, None, bucket="t2i")
        assert exc.value.params == {"provider": provider.provider_id, "model": "chosen"}


class TestPayloadPinnedVideoModel:
    """入队锁进 payload 任务类型桶键的执行身份：优先级最高，且不承诺桶的调用方（resume）也读得到。"""

    async def test_pinned_bucket_key_wins_over_project(self, db_factory):
        project = {"video_provider_i2v": "vidu/viduq3-pro", "video_backend": "grok/grok-imagine-video"}
        payload = {"video_provider_i2v": "ark/doubao-seedance-2-0-260128"}
        read = await VideoRuntime(ConfigResolver(db_factory)).read_bucket(project, "i2v", payload=payload)
        assert (read.snapshot.provider_id, read.snapshot.model_id) == ("ark", "doubao-seedance-2-0-260128")

    async def test_pinned_bucket_key_skips_capability_gate(self, db_factory):
        """锁定身份只过身份可用性、不过能力闸：已入队任务按 payload 照常执行，不回头补校验。"""
        payload = {"video_provider_r2v": "vidu/viduq3-pro"}
        read = await VideoRuntime(ConfigResolver(db_factory)).read_bucket(None, "r2v", payload=payload)
        assert (read.snapshot.provider_id, read.snapshot.model_id) == ("vidu", "viduq3-pro")

    async def test_pinned_bucket_key_hit_without_capability(self, db_factory):
        """resume 口径（generation_type=None）：入队只写一个桶键，按固定桶序取到即命中。"""
        project = {"video_backend": "grok/grok-imagine-video"}
        payload = {"video_provider_r2v": "ark/doubao-seedance-2-0-260128"}
        read = await VideoRuntime(ConfigResolver(db_factory)).read_bucket(project, None, payload=payload)
        assert (read.snapshot.provider_id, read.snapshot.model_id) == ("ark", "doubao-seedance-2-0-260128")

    async def test_pin_of_other_bucket_ignored_when_capability_given(self, db_factory):
        """generation_type 明确时只认该桶的键，另一个桶的锁不越桶生效。"""
        project = {"video_backend": "grok/grok-imagine-video"}
        payload = {"video_provider_r2v": "ark/doubao-seedance-2-0-260128"}
        read = await VideoRuntime(ConfigResolver(db_factory)).read_bucket(project, "i2v", payload=payload)
        assert (read.snapshot.provider_id, read.snapshot.model_id) == ("grok", "grok-imagine-video")

    async def test_pin_of_unavailable_provider_raises_instead_of_falling_back(self, db_factory):
        """锁定的供应商已下线：报错，不回退配置层。"""
        project = {"video_backend": "grok/grok-imagine-video"}
        payload = {"video_provider_i2v": "seedance/legacy"}
        with pytest.raises(ModelNotInCatalogError) as excinfo:
            await VideoRuntime(ConfigResolver(db_factory)).read_bucket(project, "i2v", payload=payload)
        assert excinfo.value.provider_id == "seedance"

    async def test_pin_of_deleted_builtin_model_raises(self, db_factory):
        """锁定的内置 model 被注册表升级删除：报错，不带着悬空身份继续执行。"""
        project = {"video_backend": "grok/grok-imagine-video"}
        payload = {"video_provider_i2v": "ark/retired-model"}
        with pytest.raises(ModelNotInCatalogError) as excinfo:
            await VideoRuntime(ConfigResolver(db_factory)).read_bucket(project, "i2v", payload=payload)
        assert excinfo.value.model_id == "retired-model"

    async def test_pin_of_non_video_builtin_model_raises(self, db_factory):
        """锁定的内置 model 不是视频模型：同样报错，不静默改用配置层的视频模型。"""
        project = {"video_backend": "grok/grok-imagine-video"}
        payload = {"video_provider_i2v": "ark/doubao-seedream-4-0-250828"}
        with pytest.raises(ModelNotInCatalogError):
            await VideoRuntime(ConfigResolver(db_factory)).read_bucket(project, "i2v", payload=payload)

    async def test_malformed_pin_falls_through_to_config(self, db_factory):
        """非复合形态（缺 model）的桶键按未锁定处理，回退配置层。"""
        project = {"video_backend": "grok/grok-imagine-video"}
        read = await VideoRuntime(ConfigResolver(db_factory)).read_bucket(
            project, None, payload={"video_provider_i2v": "ark"}
        )
        assert (read.snapshot.provider_id, read.snapshot.model_id) == ("grok", "grok-imagine-video")

    async def test_custom_provider_pin_survives_resume_resolution(self, db_factory):
        """自定义供应商的视频任务中断续跑：沿用 checkpoint 回放的 model，不回落项目配置换模型。"""
        from lib.db.models.custom_provider import CustomProvider, CustomProviderModel

        async with db_factory() as session:
            provider = CustomProvider(
                display_name="Custom Pinned",
                discovery_format="openai",
                base_url="https://example.com",
                api_key="xxx",
            )
            session.add(provider)
            await session.flush()
            session.add(
                CustomProviderModel(
                    provider_id=provider.id,
                    model_id="pinned-model",
                    display_name="Pinned",
                    endpoint="openai-video",
                    is_enabled=True,
                    is_default=True,
                )
            )
            await session.commit()
            provider_id = f"custom-{provider.id}"

        read = await VideoRuntime(ConfigResolver(db_factory)).read_bucket(
            {"video_backend": "grok/grok-imagine-video"},
            None,
            payload={"video_provider_i2v": f"{provider_id}/pinned-model"},
        )
        assert (read.snapshot.provider_id, read.snapshot.model_id) == (provider_id, "pinned-model")

    async def test_disabled_pinned_custom_model_raises_instead_of_switching(self, db_factory):
        """checkpoint 锁定的自定义 model 在 resume 前被禁用：报错，不收敛到默认 model。"""
        from lib.db.models.custom_provider import CustomProvider, CustomProviderModel

        async with db_factory() as session:
            provider = CustomProvider(
                display_name="Custom Pinned",
                discovery_format="openai",
                base_url="https://example.com",
                api_key="xxx",
            )
            session.add(provider)
            await session.flush()
            session.add_all(
                [
                    CustomProviderModel(
                        provider_id=provider.id,
                        model_id="pinned-model",
                        display_name="Pinned",
                        endpoint="openai-video",
                        is_enabled=False,
                        is_default=False,
                    ),
                    CustomProviderModel(
                        provider_id=provider.id,
                        model_id="other-model",
                        display_name="Other",
                        endpoint="openai-video",
                        is_enabled=True,
                        is_default=True,
                    ),
                ]
            )
            await session.commit()
            provider_id = f"custom-{provider.id}"

        with pytest.raises(VideoBucketCapabilityError) as excinfo:
            await VideoRuntime(ConfigResolver(db_factory)).read_bucket(
                {"video_backend": "grok/grok-imagine-video"},
                None,
                payload={"video_provider_i2v": f"{provider_id}/pinned-model"},
            )
        assert excinfo.value.model_id == "pinned-model"
        assert excinfo.value.generation_type == "i2v"
