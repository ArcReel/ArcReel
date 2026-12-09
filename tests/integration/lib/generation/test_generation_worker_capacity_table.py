"""容量表：provider × media_type → 上限的三个装载路径（env / 声明默认 / DB）与三态 get。

与 ``test_generation_worker_module`` 同属生成 worker，但被测对象是 ``CapacityTable`` 自身——
调度、租约与孤儿扫描不经过它，故单独成文件。
"""

import pytest

from lib.catalog import query as catalog
from lib.generation.generation_worker import CapacityTable
from tests.fakes import bind_session_factory


class TestCapacityTable:
    """容量表：provider × media_type → 上限，三态 get + reload 只换数字。"""

    def test_get_three_states(self):
        table = CapacityTable(
            _limits={"known": {"image": 4, "video": 0}},
            _defaults={"image": 5, "video": 3},
        )
        assert table.get("known", "image") == 4
        assert table.get("known", "video") == 0
        assert table.get("known", "audio") == 0
        assert table.get("unknown", "image") == 5
        assert table.get("unknown", "video") == 3
        assert "unknown" not in table._limits

    def test_replace_only_swaps_numbers(self):
        table = CapacityTable(_limits={"p": {"image": 3, "video": 3}}, _defaults={"image": 5, "video": 3})
        table.replace({"p": {"image": 9, "video": 1}})
        assert table.get("p", "image") == 9
        assert table.get("p", "video") == 1
        assert table.get("unknown", "image") == 5

    def test_from_env_derives_support_and_defaults(self, monkeypatch):
        from lib.config.registry import PROVIDER_REGISTRY

        monkeypatch.delenv("IMAGE_MAX_WORKERS", raising=False)
        monkeypatch.delenv("VIDEO_MAX_WORKERS", raising=False)
        monkeypatch.delenv("AUDIO_MAX_WORKERS", raising=False)
        table = CapacityTable.from_env()
        for pid, meta in PROVIDER_REGISTRY.items():
            assert pid in table._limits
            for lane, global_default in (("image", 5), ("video", 3), ("audio", 10)):
                if lane not in catalog.provider_media_types(pid):
                    assert table.get(pid, lane) == 0
                elif lane not in meta.default_concurrency:
                    assert table.get(pid, lane) == global_default

    def test_from_env_reads_env(self, monkeypatch):
        monkeypatch.setenv("IMAGE_MAX_WORKERS", "7")
        monkeypatch.setenv("VIDEO_MAX_WORKERS", "2")
        table = CapacityTable.from_env()
        assert table.get("unknown", "image") == 7
        assert table.get("unknown", "video") == 2

    @pytest.mark.usefixtures("worker_db")
    async def test_from_db_known_providers_and_unsupported_lanes_zero(self):
        """from_db：所有 registry provider 已知，不支持的 lane 强制 0。

        只断言与 config 数值无关的确定不变量（已知 + 不支持→0），避免本地 dev DB
        的 config 覆盖导致 env 耦合。
        """
        from lib.config.registry import PROVIDER_REGISTRY

        table = await CapacityTable.from_db()
        for pid in PROVIDER_REGISTRY:
            assert pid in table._limits
            if "image" not in catalog.provider_media_types(pid):
                assert table.get(pid, "image") == 0
            if "video" not in catalog.provider_media_types(pid):
                assert table.get(pid, "video") == 0

    @staticmethod
    async def _seed_from_db_sources(
        db_factory,
        monkeypatch,
        configs: dict[str, dict[str, str]],
        custom_providers=None,
        custom_endpoints=None,
    ) -> None:
        """向真实 SQLite 写入 provider config / 自定义供应商 / 自定义端点并绑定运行期会话工厂。"""
        from lib.db.models.config import ProviderConfig
        from lib.db.models.custom_endpoint import CustomEndpoint
        from lib.db.models.custom_provider import CustomProvider, CustomProviderModel

        for env in ("IMAGE_MAX_WORKERS", "VIDEO_MAX_WORKERS", "AUDIO_MAX_WORKERS"):
            monkeypatch.delenv(env, raising=False)

        async with db_factory() as session:
            for provider, kv in configs.items():
                for key, value in kv.items():
                    session.add(ProviderConfig(provider=provider, key=key, value=value, is_secret=False))
            for ep_id, definition in (custom_endpoints or {}).items():
                session.add(
                    CustomEndpoint(
                        id=ep_id,
                        definition=definition,
                        kind=definition.get("kind", "http"),
                        schema_version=definition["schema_version"],
                        media_type=definition.get("media_type", "video"),
                        display_name=f"endpoint-{ep_id}",
                    )
                )
            for spec in custom_providers or []:
                numeric_id = int(spec["provider_id"].removeprefix("custom-"))
                session.add(
                    CustomProvider(
                        id=numeric_id,
                        display_name=spec["provider_id"],
                        discovery_format=spec["discovery_format"],
                        base_url="http://custom.invalid",
                        api_key="",
                        image_max_workers=spec["image"],
                        video_max_workers=spec["video"],
                        audio_max_workers=spec["audio"],
                    )
                )
                for idx, endpoint in enumerate(spec["endpoints"]):
                    session.add(
                        CustomProviderModel(
                            provider_id=numeric_id,
                            model_id=f"model-{idx}",
                            display_name=f"model-{idx}",
                            endpoint=endpoint,
                            is_enabled=True,
                        )
                    )
            await session.commit()
        bind_session_factory(monkeypatch, db_factory)

    @staticmethod
    def _custom_provider_spec(
        pid: str,
        *,
        image=None,
        video=None,
        audio=None,
        endpoints=("openai-images",),
        discovery_format="openai",
    ) -> dict:
        return {
            "provider_id": pid,
            "discovery_format": discovery_format,
            "image": image,
            "video": video,
            "audio": audio,
            "endpoints": endpoints,
        }

    async def test_from_db_custom_provider_columns_used(self, db_factory, monkeypatch):
        """自定义供应商：列有值 → 取列值（投影到其支持的 lane）。"""
        await self._seed_from_db_sources(
            db_factory,
            monkeypatch,
            {},
            custom_providers=[
                self._custom_provider_spec(
                    "custom-1",
                    image=2,
                    video=7,
                    endpoints=("openai-images", "newapi-video"),
                )
            ],
        )

        table = await CapacityTable.from_db()

        assert table.get("custom-1", "image") == 2
        assert table.get("custom-1", "video") == 7
        assert table.get("custom-1", "audio") == 0

    async def test_from_db_custom_endpoint_model_takes_its_lane_from_the_definition(self, db_factory, monkeypatch):
        """模型行挂 ce- 端点：lane 由解析出的端点 spec 的媒体类型决定，键前缀不蕴含媒体类型。"""
        from tests.factories import custom_endpoint_definition

        await self._seed_from_db_sources(
            db_factory,
            monkeypatch,
            {},
            custom_providers=[
                self._custom_provider_spec(
                    "custom-2",
                    image=None,
                    video=4,
                    endpoints=("ce-7",),
                )
            ],
            custom_endpoints={7: custom_endpoint_definition()},
        )

        table = await CapacityTable.from_db()

        assert table.get("custom-2", "video") == 4
        assert table.get("custom-2", "image") == 0

    async def test_from_db_reads_the_endpoint_lane_through_the_real_repositories(self, monkeypatch, file_db_factory):
        """ce- 端点的 lane 投影走真实库与真实仓储跑一遍。

        同组其余用例把三个数据源换成内存值，跑得快但碰不到真实的 SQL 与行形状——这条用例落真行、
        用真仓储，端点解析那一路上的查询或列名走样时它会失败。
        """
        from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
        from lib.db.repositories.custom_provider_repo import CustomProviderRepository
        from tests.factories import comfyui_endpoint_definition

        for env in ("IMAGE_MAX_WORKERS", "VIDEO_MAX_WORKERS", "AUDIO_MAX_WORKERS"):
            monkeypatch.delenv(env, raising=False)
        definition = comfyui_endpoint_definition(media_type="image")
        async with file_db_factory() as session:
            endpoint = await CustomEndpointRepository(session).create(
                definition=definition,
                kind="comfyui",
                schema_version=definition["schema_version"],
                media_type="image",
                display_name="我的画图 workflow",
            )
            await CustomProviderRepository(session).create_provider(
                display_name="我的 ComfyUI",
                discovery_format="comfyui",
                base_url="http://comfy.invalid:8188",
                api_key="",
                models=[
                    {
                        "model_id": "wan-i2i",
                        "display_name": "wan-i2i",
                        "endpoint": f"ce-{endpoint.id}",
                    }
                ],
                image_max_workers=6,
            )
            await session.commit()
        bind_session_factory(monkeypatch, file_db_factory)

        table = await CapacityTable.from_db()

        assert table.get("custom-1", "image") == 6
        assert table.get("custom-1", "video") == 0

    async def test_from_db_comfyui_provider_defaults_each_lane_to_one(self, db_factory, monkeypatch):
        """comfyui 协议、并发列为 NULL：图像与视频各 1，而不是全局默认的 5 / 3。

        一台 ComfyUI 后面通常只有一张显卡，多开只是在远端排队。
        """
        from tests.factories import comfyui_endpoint_definition

        image_definition = comfyui_endpoint_definition(media_type="image")
        await self._seed_from_db_sources(
            db_factory,
            monkeypatch,
            {},
            custom_providers=[
                self._custom_provider_spec(
                    "custom-9",
                    endpoints=("ce-1", "ce-2"),
                    discovery_format="comfyui",
                )
            ],
            custom_endpoints={
                1: comfyui_endpoint_definition(),
                2: image_definition,
            },
        )

        table = await CapacityTable.from_db()

        assert table.get("custom-9", "video") == 1
        assert table.get("custom-9", "image") == 1

    async def test_from_db_comfyui_provider_keeps_an_explicit_column(self, db_factory, monkeypatch):
        """用户显式调高的列值优先于协议默认——默认只是列为 NULL 时的回退。"""
        from tests.factories import comfyui_endpoint_definition

        await self._seed_from_db_sources(
            db_factory,
            monkeypatch,
            {},
            custom_providers=[
                self._custom_provider_spec(
                    "custom-9",
                    video=3,
                    endpoints=("ce-1",),
                    discovery_format="comfyui",
                )
            ],
            custom_endpoints={1: comfyui_endpoint_definition()},
        )

        table = await CapacityTable.from_db()

        assert table.get("custom-9", "video") == 3

    async def test_from_db_other_protocols_keep_the_global_default(self, db_factory, monkeypatch):
        """协议默认只属于 comfyui：别的自定义供应商列为 NULL 时仍走全局默认。"""
        await self._seed_from_db_sources(
            db_factory,
            monkeypatch,
            {},
            custom_providers=[self._custom_provider_spec("custom-4", endpoints=("newapi-video",))],
        )

        table = await CapacityTable.from_db()

        assert table.get("custom-4", "video") == 3

    async def test_from_db_skips_a_model_row_whose_endpoint_is_gone(self, db_factory, monkeypatch):
        """端点解析不出来：不凭该行开 lane，其余供应商的容量照常刷新。"""
        await self._seed_from_db_sources(
            db_factory,
            monkeypatch,
            {},
            custom_providers=[
                self._custom_provider_spec("custom-2", image=None, video=4, endpoints=("ce-7",)),
                self._custom_provider_spec("custom-3", image=None, video=5, endpoints=("newapi-video",)),
            ],
            custom_endpoints={},
        )

        table = await CapacityTable.from_db()

        assert table.get("custom-2", "video") == 0
        assert table.get("custom-3", "video") == 5

    async def test_from_db_custom_provider_null_falls_back_to_global_default(self, db_factory, monkeypatch):
        """自定义供应商：列为 None → 回退全局默认（两层回退，无声明默认层）。"""
        await self._seed_from_db_sources(
            db_factory,
            monkeypatch,
            {},
            custom_providers=[
                self._custom_provider_spec(
                    "custom-9",
                    image=None,
                    video=None,
                    endpoints=("openai-images", "newapi-video"),
                )
            ],
        )

        table = await CapacityTable.from_db()

        assert table.get("custom-9", "image") == 5
        assert table.get("custom-9", "video") == 3

    @pytest.mark.parametrize("dirty", ["", "3.7", "abc"])
    async def test_from_db_dirty_value_falls_back_per_key(self, db_factory, monkeypatch, caplog, dirty):
        """单个 key 的存量脏值只回退该 key 默认值并告警，不拖垮整表加载。"""
        import logging

        await self._seed_from_db_sources(
            db_factory,
            monkeypatch,
            {
                "ark": {"image_max_workers": dirty, "video_max_workers": "2"},
                "gemini-aistudio": {"image_max_workers": "7"},
            },
        )

        with caplog.at_level(logging.WARNING, logger="lib.generation.generation_worker"):
            table = await CapacityTable.from_db()

        assert table.get("ark", "image") == 5
        assert "image_max_workers" in caplog.text
        assert table.get("ark", "video") == 2
        assert table.get("gemini-aistudio", "image") == 7

    async def test_from_db_negative_value_clamps_to_zero(self, db_factory, monkeypatch, caplog):
        """可解析的负数沿用 clamp 语义（→0），不视为脏值回退默认，但留告警可观测。"""
        import logging

        await self._seed_from_db_sources(db_factory, monkeypatch, {"ark": {"video_max_workers": "-1"}})

        with caplog.at_level(logging.WARNING, logger="lib.generation.generation_worker"):
            table = await CapacityTable.from_db()

        assert table.get("ark", "video") == 0
        assert "video_max_workers" in caplog.text

    @staticmethod
    def _registry_with_declared_defaults(monkeypatch) -> None:
        """注入带 per-lane 默认并发声明的合成注册表，避免耦合任何真实供应商真值。

        - ``declared-video``：支持 image+video，声明 video 默认 1（声明默认 < 全局默认 3）。
        - ``declared-audio``：支持 audio，声明 audio 默认 12（声明默认 > 全局默认 10），覆盖
          audio lane 的正向回退（声明默认胜过全局默认）。
        - ``plain-video``：支持 video，无声明 → 走全局默认。
        - ``declared-unsupported``：仅支持 video，却声明 image 默认 → 该 lane 仍投影为 0。
        """
        from arcreel_catalog_core import AudioFacts, CatalogEntry, ImageFacts, VideoFacts
        from lib.config.registry import ProviderMeta
        from tests.catalog_support import catalog_of, install_catalog

        def _meta(**kwargs) -> ProviderMeta:
            return ProviderMeta(display_name="t", required_keys=[], **kwargs)

        registry = {
            "declared-video": _meta(default_concurrency={"video": 1}),
            "declared-audio": _meta(default_concurrency={"audio": 12}),
            "plain-video": _meta(),
            "declared-unsupported": _meta(default_concurrency={"image": 2}),
        }
        entries = (
            CatalogEntry(maker="t", name="img", media_type="image", display_name="M", facts=ImageFacts()),
            CatalogEntry(maker="t", name="vid", media_type="video", display_name="M", facts=VideoFacts(durations=(5,))),
            CatalogEntry(maker="t", name="aud", media_type="audio", display_name="M", facts=AudioFacts()),
        )
        providers = {
            "declared-video": ("t/img", "t/vid"),
            "declared-audio": ("t/aud",),
            "plain-video": ("t/vid",),
            "declared-unsupported": ("t/vid",),
        }
        monkeypatch.setattr("lib.generation.generation_worker.PROVIDER_REGISTRY", registry)
        install_catalog(monkeypatch, catalog_of(entries, providers))

    def test_from_env_uses_registry_declared_default(self, monkeypatch):
        self._registry_with_declared_defaults(monkeypatch)
        monkeypatch.delenv("IMAGE_MAX_WORKERS", raising=False)
        monkeypatch.delenv("VIDEO_MAX_WORKERS", raising=False)
        monkeypatch.delenv("AUDIO_MAX_WORKERS", raising=False)

        table = CapacityTable.from_env()

        assert table.get("declared-video", "video") == 1
        assert table.get("declared-video", "image") == 5
        assert table.get("declared-audio", "audio") == 12
        assert table.get("plain-video", "video") == 3
        assert table.get("declared-unsupported", "image") == 0

    async def test_from_db_declared_default_when_user_unconfigured(self, db_factory, monkeypatch):
        """用户未配 → 取注册表声明默认（而非全局默认）；未声明 provider 仍走全局默认。"""
        self._registry_with_declared_defaults(monkeypatch)
        await self._seed_from_db_sources(db_factory, monkeypatch, {})

        table = await CapacityTable.from_db()

        assert table.get("declared-video", "video") == 1
        assert table.get("declared-video", "image") == 5
        assert table.get("declared-audio", "audio") == 12
        assert table.get("plain-video", "video") == 3
        assert table.get("declared-unsupported", "image") == 0

    async def test_from_db_user_value_overrides_declared_default(self, db_factory, monkeypatch):
        """用户配了值 → 覆盖注册表声明默认。"""
        self._registry_with_declared_defaults(monkeypatch)
        await self._seed_from_db_sources(db_factory, monkeypatch, {"declared-video": {"video_max_workers": "4"}})

        table = await CapacityTable.from_db()

        assert table.get("declared-video", "video") == 4

    async def test_from_db_and_from_env_consistent_fallback(self, db_factory, monkeypatch):
        """两条装载路径对同一回退语义（用户未配）逐 lane 结果一致。"""
        self._registry_with_declared_defaults(monkeypatch)
        await self._seed_from_db_sources(db_factory, monkeypatch, {})

        db_table = await CapacityTable.from_db()
        env_table = CapacityTable.from_env()

        for pid in ("declared-video", "declared-audio", "plain-video", "declared-unsupported"):
            for lane in ("image", "video", "audio"):
                assert db_table.get(pid, lane) == env_table.get(pid, lane)

    def test_agnes_video_default_one_outranks_active_global_env(self, monkeypatch):
        """真实注册表：Agnes 视频 lane 出厂钉死 1，即便部署把全局 VIDEO_MAX_WORKERS 调高也不解除。

        这是本切片要的 503 规避保证——声明默认压过「活跃的」全局 env（而非仅压过缺省值）。
        顺带验证两条隔离性质：声明只作用于 video lane（image 仍随全局默认）；钉死是 Agnes 专属，
        未声明默认的视频供应商（ark）仍跟随全局 env。机制本身（声明默认 > 全局、用户值 > 声明默认、
        跨 from_env/from_db 一致）已由上面的合成 declared-* 测试覆盖，此处只钉真实条目的接线。
        """
        monkeypatch.delenv("IMAGE_MAX_WORKERS", raising=False)
        monkeypatch.setenv("VIDEO_MAX_WORKERS", "5")

        table = CapacityTable.from_env()

        assert table.get("agnes", "video") == 1
        assert table.get("agnes", "image") == 5
        assert table.get("ark", "video") == 5


async def test_worker_start_loads_stored_builtin_and_custom_concurrency(monkeypatch, file_db_factory):
    from lib.config.service import ConfigService
    from lib.db.repositories.custom_provider_repo import CustomProviderRepository
    from lib.generation.generation_worker import GenerationWorker
    from tests.integration.lib.generation.worker_support import stub_executors

    monkeypatch.setenv("IMAGE_MAX_WORKERS", "5")
    async with file_db_factory() as session:
        await ConfigService(session).set_provider_config("openai", "image_max_workers", "1")
        provider = await CustomProviderRepository(session).create_provider(
            display_name="Relay",
            discovery_format="openai",
            base_url="https://relay.invalid/v1",
            api_key="",
            image_max_workers=2,
            models=[{"model_id": "image", "display_name": "Image", "endpoint": "openai-images"}],
        )
        provider_id = provider.provider_id
        await session.commit()
    bind_session_factory(monkeypatch, file_db_factory)
    worker = GenerationWorker(executor=stub_executors.execute, resume_executor=stub_executors.execute_resume)
    await worker.start()
    try:
        assert worker._capacity.get("openai", "image") == 1
        assert worker._capacity.get(provider_id, "image") == 2
        assert worker._capacity.get(provider_id, "video") == 0
    finally:
        await worker.stop()


async def test_worker_start_keeps_env_capacity_and_warns_when_db_unavailable(monkeypatch, caplog):
    from lib.generation.generation_worker import GenerationWorker
    from tests.integration.lib.generation.worker_support import stub_executors

    def unavailable():
        raise RuntimeError("database unavailable")

    bind_session_factory(monkeypatch, unavailable)
    monkeypatch.setenv("IMAGE_MAX_WORKERS", "7")
    worker = GenerationWorker(executor=stub_executors.execute, resume_executor=stub_executors.execute_resume)
    expected = dict(worker._capacity._limits)
    await worker.start()
    try:
        assert worker._capacity._limits == expected
        assert worker._capacity.get("openai", "image") == 7
        assert "保持当前配置" in caplog.text
        assert "database unavailable" in caplog.text
    finally:
        await worker.stop()


async def test_concurrent_reload_limits_keeps_latest_db_value(monkeypatch, file_db_factory):
    """并发两次 reload_limits 时读库与替换整体串行，结束后容量表反映最新数据库状态。"""
    import asyncio
    import itertools

    from lib.config.service import ConfigService
    from lib.generation.generation_worker import GenerationWorker
    from tests.integration.lib.generation.worker_support import stub_executors

    async with file_db_factory() as session:
        await ConfigService(session).set_provider_config("openai", "image_max_workers", "1")
        await session.commit()

    first_read_done = asyncio.Event()
    second_entered = asyncio.Event()
    release_first = asyncio.Event()
    call_counter = itertools.count(1)

    class _GatedSessionCtx:
        def __init__(self, index: int) -> None:
            self._index = index
            self._ctx = file_db_factory()

        async def __aenter__(self):
            if self._index == 2:
                second_entered.set()
            return await self._ctx.__aenter__()

        async def __aexit__(self, *exc_info):
            result = await self._ctx.__aexit__(*exc_info)
            if self._index == 1:
                first_read_done.set()
                await release_first.wait()
            return result

    bind_session_factory(monkeypatch, lambda: _GatedSessionCtx(next(call_counter)))
    capacity = CapacityTable.from_env()
    worker = GenerationWorker(
        capacity=capacity,
        executor=stub_executors.execute,
        resume_executor=stub_executors.execute_resume,
    )

    first_reload = asyncio.create_task(worker.reload_limits())
    await first_read_done.wait()

    async with file_db_factory() as session:
        await ConfigService(session).set_provider_config("openai", "image_max_workers", "2")
        await session.commit()

    second_reload = asyncio.create_task(worker.reload_limits())
    second_reload.add_done_callback(lambda _task: release_first.set())
    # 前提：from_db 进入会话前没有 await，让出一次调度即可判别——不串行时第二次重载已进入会话，
    # 串行时它停在锁上、尚未进入会话。from_db 若在开会话前加了 await，须改这里的判别，否则用例会在去锁后仍通过。
    await asyncio.sleep(0)
    if not second_entered.is_set():
        release_first.set()

    await asyncio.gather(first_reload, second_reload)
    assert capacity.get("openai", "image") == 2


async def test_reload_limits_failure_keeps_capacity_and_allows_next_reload(monkeypatch, file_db_factory, caplog):
    """reload_limits 读库失败时保留当前容量表并记录告警，后续重载照常生效。"""
    import itertools
    import logging

    from lib.config.service import ConfigService
    from lib.generation.generation_worker import GenerationWorker
    from tests.integration.lib.generation.worker_support import stub_executors

    async with file_db_factory() as session:
        await ConfigService(session).set_provider_config("openai", "image_max_workers", "2")
        await session.commit()

    monkeypatch.setenv("IMAGE_MAX_WORKERS", "7")
    capacity = CapacityTable.from_env()
    worker = GenerationWorker(
        capacity=capacity,
        executor=stub_executors.execute,
        resume_executor=stub_executors.execute_resume,
    )

    call_counter = itertools.count(1)

    def flaky_session_factory():
        if next(call_counter) == 1:
            raise RuntimeError("database unavailable")
        return file_db_factory()

    bind_session_factory(monkeypatch, flaky_session_factory)

    with caplog.at_level(logging.WARNING, logger="lib.generation.generation_worker"):
        await worker.reload_limits()

    assert capacity.get("openai", "image") == 7
    assert "保持当前配置" in caplog.text
    assert "database unavailable" in caplog.text

    await worker.reload_limits()
    assert capacity.get("openai", "image") == 2
