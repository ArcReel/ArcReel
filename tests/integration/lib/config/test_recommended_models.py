"""推荐模型写进用户设置、升级固化与推荐变化的提示（ADR 0013）。

升级固化的期望值按升级前版本的解析规则写出：没有默认模型设置时，按注册顺序取第一个有凭证、默认模型可用（在清单里、
不低于最低应用版本、未下线、未被停用）的内置供应商，都没有再落到自定义供应商的默认模型；目录数据取旧出厂快照与
同步数据中数据集版本较新的那份，叠上用户修改过的条目副本。
"""

import asyncio
from datetime import date

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.dml import Insert

from arcreel_catalog_core import CatalogData
from lib.catalog import query as catalog
from lib.config import pre_upgrade_recommendations, recommended_models
from lib.config.recommended_models import (
    FROZEN_SETTING_KEY,
    SEEN_KEY_PREFIX,
    RecommendationChange,
    StaleRecommendationError,
    acknowledge_recommendation,
    freeze_effective_defaults,
    recommendation_changes,
    seed_default_model_if_empty,
    seed_provider_recommendations,
)
from lib.config.resolver import ConfigResolver, NoAvailableProviderError, ProviderModel
from lib.config.service import ConfigService
from lib.db import upgrade_source
from lib.db.models.builtin_provider_model import BuiltinProviderModelState
from lib.db.models.custom_provider import CustomProvider, CustomProviderModel
from lib.db.repositories.credential_repository import CredentialRepository
from lib.video_runtime.image_resolution import ImageRuntime
from lib.video_runtime.resolution import VideoRuntime
from tests.catalog_support import (
    install_catalog,
    with_dataset_version,
    with_entry_changes,
    with_recommendation,
)


def install_synced_catalog(request: pytest.FixtureRequest, data: CatalogData) -> None:
    """让目录查询在本用例内把 ``data`` 当作已装入的官方同步数据（与出厂快照取数据集版本较新的那份）。"""
    catalog.install_synced_data(data)
    request.addfinalizer(lambda: catalog.install_synced_data(None))


Sessions = async_sessionmaker[AsyncSession]

REVISION_0_36 = "f6d2a8c4b931"
NEWER_THAN_ALL_SNAPSHOTS = "2026-11-08T00:00:00Z"
NEXT_IMAGE = "doubao-seedream-5-0-flash-260915"
NEW_RELEASE = date(2026, 11, 4)


async def _configure(sessions: Sessions, provider_id: str) -> None:
    async with sessions() as session:
        await CredentialRepository(session).create(provider=provider_id, name="主 Key", api_key=f"TEST-{provider_id}")
        await session.commit()


async def _settings(sessions: Sessions) -> dict[str, str]:
    async with sessions() as session:
        return await ConfigService(session).get_all_settings()


async def _seen(sessions: Sessions) -> dict[str, str]:
    return {
        key.removeprefix(SEEN_KEY_PREFIX): value
        for key, value in (await _settings(sessions)).items()
        if key.startswith(SEEN_KEY_PREFIX)
    }


async def _mark_frozen(sessions: Sessions) -> None:
    """全新安装的实例：首次启动的固化没有可固化的，只写下完成标记。"""
    await _upgrade(sessions, None)


async def _seed(sessions: Sessions, provider_id: str) -> None:
    async with sessions() as session:
        await seed_provider_recommendations(session, provider_id)
        await session.commit()


async def _changes(sessions: Sessions) -> list[RecommendationChange]:
    async with sessions() as session:
        return await recommendation_changes(session)


async def _capture(
    sessions: Sessions, previous_revision: str | None
) -> pre_upgrade_recommendations.RecommendationTable:
    """升级后首次启动：迁移环境在改写 revision 前记下升级前的 revision，迁移后算定升级前的选择。"""
    async with sessions() as session:
        await session.run_sync(lambda sync: upgrade_source.record(sync.connection(), previous_revision))
        await session.commit()
    async with sessions() as session:
        return await pre_upgrade_recommendations.capture(session)


async def _upgrade(sessions: Sessions, previous_revision: str | None) -> None:
    """升级后首次启动：记下升级前的选择，再固化。"""
    await _capture(sessions, previous_revision)
    async with sessions() as session:
        await freeze_effective_defaults(session)


async def _add_custom_image_default(sessions: Sessions) -> str:
    """自定义供应商上设为默认的图片模型；返回它的供应商 id。"""
    async with sessions() as session:
        provider = CustomProvider(
            display_name="Relay", discovery_format="openai", base_url="https://example.com", api_key="k"
        )
        session.add(provider)
        await session.flush()
        session.add(
            CustomProviderModel(
                provider_id=provider.id,
                model_id="image-m",
                display_name="Image",
                endpoint="openai-images-generations",
                is_default=True,
                is_enabled=True,
            )
        )
        await session.commit()
        return provider.provider_id


async def _resolve_image(sessions: Sessions) -> ProviderModel:
    return (await ImageRuntime(ConfigResolver(sessions)).read_identity(None, "t2i"))[0]


def _sessions_like(sessions: Sessions, session_class: type[AsyncSession]) -> Sessions:
    """同一个库上、换了会话类的 session factory：在数据库边界上插入握手或故障。"""
    return async_sessionmaker(sessions.kw["bind"], class_=session_class, expire_on_commit=False)


class _WritesFail(AsyncSession):
    """写语句一律失败的会话：模拟固化写库时的一次故障。"""

    async def execute(self, statement, *args, **kwargs):
        if isinstance(statement, Insert):
            raise RuntimeError("write failed")
        return await super().execute(statement, *args, **kwargs)


def _recommended(provider_id: str, media_type: str) -> str:
    model = catalog.default_model(provider_id, media_type)
    assert model is not None
    return model


def _synced(data=None, *, dataset_version: str = NEWER_THAN_ALL_SNAPSHOTS):
    return with_dataset_version(data or catalog.factory_snapshot(), dataset_version)


class TestSeedDefaultModelIfEmpty:
    async def test_waits_for_freeze_then_keeps_the_first_choice(self, session_factory):
        async with session_factory() as session:
            assert not await seed_default_model_if_empty(session, "image", "custom-1", "early")
            assert not await ConfigService(session).get_setting("default_image_backend")
        await _mark_frozen(session_factory)
        async with session_factory() as session:
            assert await seed_default_model_if_empty(session, "image", "custom-1", "art/v1")
            assert not await seed_default_model_if_empty(session, "image", "custom-2", "other")
            assert await ConfigService(session).get_setting("default_image_backend") == "custom-1/art/v1"

    @pytest.mark.parametrize(("media", "first", "second"), [("image", "t2i", "i2i"), ("video", "i2v", "r2v")])
    async def test_only_fills_a_default_when_a_purpose_is_uncovered(self, session_factory, media, first, second):
        await _mark_frozen(session_factory)
        key = f"default_{media}_backend"
        async with session_factory() as session:
            svc = ConfigService(session)
            await svc.set_setting(f"{key}_{first}", "a/first")
            await svc.set_setting(f"{key}_{second}", "b/second")
            assert not await seed_default_model_if_empty(session, media, "custom-1", "both")
            assert not await svc.get_setting(key)
            await svc.set_setting(f"{key}_{second}", "")
            assert await seed_default_model_if_empty(session, media, "custom-1", "both")
            assert await svc.get_setting(key) == "custom-1/both"
            assert await svc.get_setting(f"{key}_{first}") == "a/first"

    async def test_bucket_seed_fills_empty_purpose_without_overwriting_main_or_existing_bucket(self, session_factory):
        await _mark_frozen(session_factory)
        async with session_factory() as session:
            svc = ConfigService(session)
            assert await seed_default_model_if_empty(session, "image", "custom-1", "gen", bucket="t2i")
            assert not await seed_default_model_if_empty(session, "image", "custom-2", "other", bucket="t2i")
            assert await seed_default_model_if_empty(session, "image", "custom-1", "edit", bucket="i2i")
            assert not await svc.get_setting("default_image_backend")
            assert await svc.get_setting("default_image_backend_t2i") == "custom-1/gen"
            assert await svc.get_setting("default_image_backend_i2i") == "custom-1/edit"
            await svc.set_setting("default_video_backend", "custom-1/all-video")
            assert not await seed_default_model_if_empty(session, "video", "custom-2", "i2v-only", bucket="i2v")
            assert not await svc.get_setting("default_video_backend_i2v")

    async def test_audio_never_carries_an_orphan_voice_or_overwrites_a_saved_one(self, session_factory):
        await _mark_frozen(session_factory)
        async with session_factory() as session:
            svc = ConfigService(session)
            await svc.set_setting("narration_voice", "orphan")
            assert await seed_default_model_if_empty(session, "audio", "custom-1", "reader")
            assert not await svc.get_setting("narration_voice")
            await svc.set_setting("narration_voice", "personal")
            assert not await seed_default_model_if_empty(session, "audio", "dashscope", "qwen3-tts-flash")
            assert await svc.get_setting("default_audio_backend") == "custom-1/reader"
            assert await svc.get_setting("narration_voice") == "personal"


class TestSeedProviderRecommendations:
    async def test_incomplete_pair_is_unconfigured(self, session_factory):
        await _mark_frozen(session_factory)
        async with session_factory() as session:
            await ConfigService(session).set_setting("default_image_backend", "openai/")
            await session.commit()
        await _seed(session_factory, "ark")
        assert (await _settings(session_factory))["default_image_backend"] == f"ark/{_recommended('ark', 'image')}"

    async def test_first_configuration_preserves_defaults_committed_before_its_first_write(
        self, concurrent_session_factory
    ):
        sessions = concurrent_session_factory
        await _mark_frozen(sessions)

        class InterleavedSession(AsyncSession):
            started = False

            async def execute(self, statement, *args, **kwargs):
                if isinstance(statement, Insert) and not self.started:
                    self.started = True
                    await _seed(sessions, "ark")
                return await super().execute(statement, *args, **kwargs)

        await _seed(_sessions_like(sessions, InterleavedSession), "dashscope")
        settings = await _settings(sessions)
        for media in ("image", "video"):
            assert settings[f"default_{media}_backend"] == f"ark/{_recommended('ark', media)}"

    async def test_first_configuration_writes_recommendations_into_empty_defaults(self, session_factory):
        await _mark_frozen(session_factory)
        async with session_factory() as session:
            await ConfigService(session).set_setting("default_image_backend", "openai/gpt-image-2")
            await session.commit()

        await _seed(session_factory, "ark")

        settings = await _settings(session_factory)
        assert settings["default_image_backend"] == "openai/gpt-image-2"
        assert "default_text_backend" not in settings
        assert settings["default_video_backend"] == f"ark/{_recommended('ark', 'video')}"
        assert "default_audio_backend" not in settings
        assert await _seen(session_factory) == {
            f"ark:{media}": _recommended("ark", media) for media in ("image", "video")
        }

    async def test_a_second_provider_only_fills_what_is_still_empty(self, session_factory):
        await _mark_frozen(session_factory)
        await _seed(session_factory, "ark")
        await _seed(session_factory, "dashscope")

        settings = await _settings(session_factory)
        assert settings["default_video_backend"].startswith("ark/")
        assert settings["default_audio_backend"] == f"dashscope/{_recommended('dashscope', 'audio')}"
        assert settings["narration_voice"] == "Cherry"


def _install_new_ark_recommendation(monkeypatch: pytest.MonkeyPatch) -> None:
    install_catalog(
        monkeypatch, with_entry_changes(catalog.factory_snapshot(), "ark", NEXT_IMAGE, release_date=NEW_RELEASE)
    )


class TestRecommendationChangesKeepGenerationModels:
    @pytest.fixture(autouse=True)
    async def ark_configured(self, session_factory):
        await _mark_frozen(session_factory)
        await _configure(session_factory, "ark")
        await _seed(session_factory, "ark")

    async def test_changed_recommendation_does_not_change_the_configured_model(self, session_factory, monkeypatch):
        """已配置的用户：目录推荐变化后生成用的模型不变，推荐变化以提示呈现，由用户决定是否切换。"""
        before = _recommended("ark", "image")
        resolver = ConfigResolver(session_factory)
        assert (await ImageRuntime(resolver).read_identity(None, "t2i"))[0] == ProviderModel("ark", before)
        assert await _changes(session_factory) == []

        _install_new_ark_recommendation(monkeypatch)

        assert (await ImageRuntime(resolver).read_identity(None, "t2i"))[0] == ProviderModel("ark", before)
        assert await _changes(session_factory) == [RecommendationChange("image", "ark", NEXT_IMAGE, f"ark/{before}")]

    async def test_keeping_the_current_model_dismisses_the_notice(self, session_factory, monkeypatch):
        before = _recommended("ark", "image")
        _install_new_ark_recommendation(monkeypatch)

        async with session_factory() as session:
            await acknowledge_recommendation(session, "ark", "image", NEXT_IMAGE, apply=False)
            await session.commit()

        assert await _changes(session_factory) == []
        assert (await _settings(session_factory))["default_image_backend"] == f"ark/{before}"

    async def test_switching_sets_the_global_default(self, session_factory, monkeypatch):
        _install_new_ark_recommendation(monkeypatch)

        async with session_factory() as session:
            await acknowledge_recommendation(session, "ark", "image", NEXT_IMAGE, apply=True)
            await session.commit()

        assert await _changes(session_factory) == []
        resolved = (await ImageRuntime(ConfigResolver(session_factory)).read_identity(None, "t2i"))[0]
        assert resolved == ProviderModel("ark", NEXT_IMAGE)

    async def test_acknowledging_a_stale_recommendation_changes_nothing(self, session_factory):
        before = await _settings(session_factory)
        async with session_factory() as session:
            with pytest.raises(StaleRecommendationError):
                await acknowledge_recommendation(session, "ark", "image", NEXT_IMAGE, apply=True)
        assert await _settings(session_factory) == before


async def test_concurrent_acknowledgements_of_two_media_types_are_both_kept(concurrent_session_factory, monkeypatch):
    """同一供应商两个媒体类型的推荐同时变化、各自确认：两次确认都在对方读完之后才写，两条都记下。

    每次确认用独立的连接与事务，握手放在数据库边界（第一条写语句之前）；SQLite 文件库与 PostgreSQL 下都成立，
    不靠进程内的锁。
    """
    sessions = concurrent_session_factory
    await _mark_frozen(sessions)
    await _configure(sessions, "ark")
    await _seed(sessions, "ark")
    next_video = "doubao-seedance-2-5-260628"
    changed = with_entry_changes(catalog.factory_snapshot(), "ark", NEXT_IMAGE, release_date=NEW_RELEASE)
    install_catalog(monkeypatch, with_entry_changes(changed, "ark", next_video, release_date=NEW_RELEASE))
    assert len(await _changes(sessions)) == 2

    both_read = asyncio.Barrier(2)

    class _ReadsBeforeWrites(AsyncSession):
        """执行第一条写语句前等另一个会话也走到这里：两次确认都在对方读完之后才写。"""

        waited = False

        async def execute(self, statement, *args, **kwargs):
            if isinstance(statement, Insert) and not self.waited:
                self.waited = True
                await asyncio.wait_for(both_read.wait(), 5)
            return await super().execute(statement, *args, **kwargs)

    racing = _sessions_like(sessions, _ReadsBeforeWrites)

    async def acknowledge(media_type: str, model: str) -> None:
        async with racing() as session:
            await acknowledge_recommendation(session, "ark", media_type, model, apply=False)
            await session.commit()

    await asyncio.gather(acknowledge("image", NEXT_IMAGE), acknowledge("video", next_video))

    assert await _changes(sessions) == []
    seen = await _seen(sessions)
    assert (seen["ark:image"], seen["ark:video"]) == (NEXT_IMAGE, next_video)


async def test_a_new_recommendation_is_suggested_when_the_default_is_empty(session_factory, monkeypatch):
    """供应商配置时还没有这个媒体类型的推荐，之后才有：全局默认模型为空时提示设为默认。"""
    snapshot = catalog.factory_snapshot()
    for model_id, model in catalog.list_models("ark").items():
        if model.media_type == "image":
            snapshot = with_entry_changes(snapshot, "ark", model_id, discontinued=True)
    install_catalog(monkeypatch, snapshot)
    await _mark_frozen(session_factory)
    await _configure(session_factory, "ark")
    await _seed(session_factory, "ark")
    assert "default_image_backend" not in await _settings(session_factory)

    install_catalog(monkeypatch, with_entry_changes(snapshot, "ark", NEXT_IMAGE, discontinued=False))

    assert await _changes(session_factory) == [RecommendationChange("image", "ark", NEXT_IMAGE, None)]


class TestFreezeEffectiveDefaults:
    @pytest.mark.parametrize(
        ("configured", "voice", "expected"),
        [(True, "my-clone", "my-clone"), (True, "", "Cherry"), (False, "orphan", "")],
    )
    async def test_audio_freeze_precedes_orphan_cleanup(self, session_factory, configured, voice, expected):
        if configured:
            await _configure(session_factory, "dashscope")
        async with session_factory() as session:
            svc = ConfigService(session)
            await svc.set_setting("narration_voice", voice)
            await svc.set_setting("narration_speed", "1.2")
            await session.commit()
        await _upgrade(session_factory, REVISION_0_36)
        saved = await _settings(session_factory)
        assert saved.get("narration_voice", "") == expected
        assert saved.get("narration_speed", "") == ("1.2" if configured else "")

    async def test_the_old_factory_snapshot_is_used_when_no_newer_data_was_synced(
        self, session_factory, monkeypatch, request
    ):
        """没有比旧出厂快照更新的同步数据：旧版读的是自己的出厂快照，不是新镜像带来的快照。"""
        install_catalog(monkeypatch, with_recommendation(catalog.factory_snapshot(), "ark", "image", NEXT_IMAGE))
        install_synced_catalog(request, _synced(dataset_version="2026-11-01T00:00:00Z"))
        await _configure(session_factory, "ark")

        await _upgrade(session_factory, REVISION_0_36)

        assert (await _settings(session_factory))["default_image_backend"] == "ark/doubao-seedream-5-0-pro-260628"

    async def test_frozen_models_no_longer_follow_the_catalog(self, session_factory, request):
        expected = ProviderModel("gemini-vertex", "veo-3.1-fast-generate-001")
        initial = with_entry_changes(_synced(), "gemini-vertex", expected.model_id, release_date=date(2026, 10, 1))
        install_synced_catalog(request, initial)
        await _configure(session_factory, "gemini-vertex")
        await _upgrade(session_factory, REVISION_0_36)
        before = await _changes(session_factory)
        assert all(change.media_type != "video" for change in before)

        install_synced_catalog(
            request, with_entry_changes(initial, "gemini-vertex", "veo-3.1-generate-001", release_date=NEW_RELEASE)
        )

        assert (lambda s: ProviderModel(s.provider_id, s.model_id))(
            (await VideoRuntime(ConfigResolver(session_factory)).read_bucket(None, "i2v")).snapshot
        ) == expected
        after = await _changes(session_factory)
        assert [change for change in after if change.media_type != "video"] == before
        assert [change for change in after if change.media_type == "video"] == [
            RecommendationChange("video", "gemini-vertex", "veo-3.1-generate-001", expected.pair_key)
        ]

    async def test_a_failed_freeze_is_retried_and_a_provider_added_meanwhile_does_not_take_over(
        self, session_factory, request
    ):
        """升级前只有 DashScope 有凭证，旧版本选 DashScope。首次固化写库失败，之后用户加了排在前面的 Ark：

        期间首次配置不写推荐，没有默认模型的生成报错，也不落到自定义默认；下次启动重试只应用首次算定的结果，
        固化 DashScope，不重新读凭证。
        """
        install_synced_catalog(request, _synced())
        await _configure(session_factory, "dashscope")
        await _add_custom_image_default(session_factory)
        await _capture(session_factory, REVISION_0_36)

        async with _sessions_like(session_factory, _WritesFail)() as session:
            with pytest.raises(RuntimeError):
                await freeze_effective_defaults(session)
        assert FROZEN_SETTING_KEY not in await _settings(session_factory)

        await _configure(session_factory, "ark")
        await _seed(session_factory, "ark")
        settings = await _settings(session_factory)
        assert not any(settings.get(key) for key in recommended_models.GLOBAL_DEFAULT_KEYS.values())
        with pytest.raises(NoAvailableProviderError):
            await _resolve_image(session_factory)

        async with session_factory() as session:
            await freeze_effective_defaults(session)

        assert await _resolve_image(session_factory) == ProviderModel("dashscope", "qwen-image-2.0")
        settings = await _settings(session_factory)
        assert settings["default_video_backend"] == "dashscope/happyhorse-1.1-i2v"
        assert not any(key.startswith(f"{SEEN_KEY_PREFIX}ark:") for key in settings)


async def test_a_fresh_install_has_nothing_to_freeze_and_seeds_on_first_configuration(session_factory):
    """全新的库（升级前没有 revision）：首次启动只写完成标记，之后首次配置供应商写入推荐。"""
    await _upgrade(session_factory, None)
    settings = await _settings(session_factory)
    assert settings[FROZEN_SETTING_KEY]
    assert not any(settings.get(key) for key in recommended_models.GLOBAL_DEFAULT_KEYS.values())

    await _configure(session_factory, "ark")
    await _seed(session_factory, "ark")

    assert (await _settings(session_factory))["default_video_backend"] == f"ark/{_recommended('ark', 'video')}"


async def test_import_time_recommendations_skip_models_disabled_by_the_user(session_factory):
    """归档导入按此刻的推荐补全裸供应商：被停用的推荐不算，裸供应商原样保留，与运行时报错的口径一致。"""
    disabled = _recommended("ark", "video")
    async with session_factory() as session:
        session.add(BuiltinProviderModelState(provider_id="ark", model_id=disabled, enabled=False))
        await session.commit()
        table = await pre_upgrade_recommendations.current_recommendations(session)

    assert table.model("ark", "video") is None
    assert table.model("ark", "image") == _recommended("ark", "image")
