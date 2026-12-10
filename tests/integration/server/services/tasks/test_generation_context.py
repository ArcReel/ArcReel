"""resolve_generation_context 公开接口测试：lane 声明与跳过 / fail-loud property /
按实际身份查 resolution 与视频请求事实 / 原子失败 / backend 缓存与失效。

按 ADR 0049 的测试口径：真实内存 DB + tmp_path 真 ProjectManager + fake backend
（仅替换 assemble_backend 构造缝），不 mock ConfigResolver / ProjectManager，不断言私有属性。
"""

from pathlib import Path

import pytest
from PIL import Image

from arcreel_market_core.video_backend_contract import VideoCapabilityError
from lib.catalog import query as catalog
from lib.config.service import ConfigService
from lib.generation.video_request_facts import (
    VideoRequestFacts,
)
from lib.project.project_manager import ProjectManager
from server.services.tasks import generation_context
from server.services.tasks.generation_context import (
    VideoLaneRequest,
    resolve_generation_context,
)
from tests.fakes import bind_session_factory, use_project_manager
from tests.http_capture import capture_http


@pytest.fixture
async def patched_session_factory(db_factory, monkeypatch):
    """真实内存 DB：建全部 ORM 表，并把 lib.db.async_session_factory 指向它。"""
    bind_session_factory(monkeypatch, db_factory)
    return db_factory


@pytest.fixture
def project_env(monkeypatch, tmp_path: Path):
    """tmp_path 下的真 ProjectManager + 已存在的项目目录。"""
    pm = ProjectManager(tmp_path)
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    use_project_manager(monkeypatch, pm)
    return pm


@pytest.fixture(autouse=True)
def clean_backend_cache():
    """每个用例使用独立的 BackendCache 容器，隔离实例与每事件循环的 per-key 锁。"""
    with generation_context.bind_backend_cache():
        yield


SEEDREAM_LITE = "doubao-seedream-5-0-lite-260128"


async def test_video_execution_reads_one_configuration_through_provider_submission(
    db_engine, patched_session_factory, project_env, tmp_path, monkeypatch
):
    from unittest.mock import AsyncMock, Mock

    from sqlalchemy import event

    async with patched_session_factory() as session:
        await ConfigService(session).set_provider_config("grok", "api_key", "local")
        await ConfigService(session).set_setting("default_video_backend", "grok/grok-imagine-video")
        await ConfigService(session).set_setting("video_generate_audio", "false")
        await session.commit()

    model = "grok-imagine-video"
    asset = tmp_path / "frame.png"
    Image.new("RGB", (64, 64)).save(asset)
    from xai_sdk.proto import deferred_pb2, video_pb2

    client = Mock()
    client.video.start = AsyncMock(return_value=deferred_pb2.StartDeferredResponse(request_id="req-ctx-1"))
    client.video.get = AsyncMock(
        return_value=video_pb2.GetDeferredVideoResponse(
            status=deferred_pb2.DeferredStatus.DONE,
            response=video_pb2.VideoResponse(
                video=video_pb2.GeneratedVideo(url="https://local.test/video.mp4", duration=5)
            ),
        )
    )
    monkeypatch.setattr("xai_sdk.AsyncClient", lambda **kwargs: client)

    sql_statements: list[str] = []
    views: list[tuple[str, str]] = []
    read_view = catalog.callable_model_view

    def _record_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
        sql_statements.append(statement)

    def view(provider, model_id, *args, **kwargs):
        views.append((provider, model_id))
        return read_view(provider, model_id, *args, **kwargs)

    def unexpected(*args, **kwargs):
        raise AssertionError("execution queried an already resolved video capability or preference")

    monkeypatch.setattr(catalog, "callable_model_view", view)
    monkeypatch.setattr("lib.backends.backend_assembly.specs.builtin_request_video_capabilities", unexpected)
    project = {
        "model_settings": {f"grok/{model}": {"resolution": "720p"}},
    }
    event.listen(db_engine.sync_engine, "before_cursor_execute", _record_sql)
    try:
        ctx = await resolve_generation_context(
            "demo", None, project=project, video=VideoLaneRequest(route="storyboard")
        )
        resolve_sql = list(sql_statements)
        sql_statements.clear()
        facts = ctx.video.request_facts
        assert isinstance(facts, VideoRequestFacts)
        assert facts.resolution == "720p"
        assert not facts.requested_generate_audio
        with capture_http() as http:
            http.get("https://local.test/video.mp4").respond(content=b"finished")
            path, *_ = await ctx.generator.generate_video_async(
                "p",
                "videos",
                "E1S01",
                start_image=asset,
                duration_seconds=5,
                resolution=facts.resolution,
                generate_audio=facts.requested_generate_audio,
            )
        execution_sql = list(sql_statements)
    finally:
        event.remove(db_engine.sync_engine, "before_cursor_execute", _record_sql)
    assert path.read_bytes() == b"finished"
    sent = client.video.start.await_args.kwargs
    assert sent["resolution"] == "720p"
    assert sent["generate_audio"] is False

    assert sum("FROM system_setting" in stmt for stmt in resolve_sql) == 1
    assert sum("FROM provider_config" in stmt for stmt in resolve_sql) == 1
    assert sum("FROM builtin_provider_model" in stmt for stmt in resolve_sql) == 1
    assert not any("FROM system_setting" in stmt or "FROM builtin_provider_model" in stmt for stmt in execution_sql)
    # 仅允许计费落账在 INSERT api_calls 前读一次 provider_config（倍率），不得重查能力/偏好。
    assert sum("FROM provider_config" in stmt for stmt in execution_sql) == 1
    assert views == [("grok", model)]

    with pytest.raises(VideoCapabilityError, match="video_reference_images_with_frames_unsupported"):
        await ctx.generator.generate_video_async("p", "videos", "E1S02", start_image=asset, reference_images=[asset])
    with pytest.raises(VideoCapabilityError, match="video_reference_images_unsupported"):
        await ctx.generator.generate_video_async("p", "videos", "E1S02", resolution="1080p", reference_images=[asset])
    client.video.start.assert_awaited_once()


@pytest.mark.parametrize(("provider", "endpoint"), [("openai", "openai-video"), ("agnes", "agnes-video-2-5")])
async def test_unlisted_model_keeps_frozen_entry_through_video_submission(
    patched_session_factory, project_env, monkeypatch, provider, endpoint
):
    import httpx2
    from openai import BadRequestError

    model = "unlisted-video"
    catalog.install_user_added_models(
        (catalog.UserAddedModel(provider, model, "video", endpoint=endpoint, fallback_durations=(4,)),)
    )
    try:
        async with patched_session_factory.begin() as session:
            await ConfigService(session).set_provider_config(provider, "api_key", "local")
        ctx = await resolve_generation_context(
            "demo", None, project={"video_backend": f"{provider}/{model}"}, video=VideoLaneRequest(route="storyboard")
        )
        assert isinstance(ctx.video.request_facts, VideoRequestFacts)

        def unexpected(*args, **kwargs):
            pytest.fail("provider adapter queried a frozen missing catalog entry")

        monkeypatch.setattr(catalog, "find_entry", unexpected)
        with capture_http() as http:
            submit = http.post(path="/v1/videos").respond(400, json={"error": {"message": "mock rejection"}})
            with pytest.raises((httpx2.HTTPStatusError, BadRequestError)):
                await ctx.generator.generate_video_async(
                    "prompt", "videos", "E1S01", duration_seconds=4, generate_audio=True
                )
            assert submit.call_count == 1
    finally:
        catalog.install_user_added_models(())
