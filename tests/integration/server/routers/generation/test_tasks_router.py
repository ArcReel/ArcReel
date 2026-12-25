"""tasks 路由集成测试（真实 GenerationQueue + 真实 SQLite + 真实 ProjectManager）。"""

from fastapi import FastAPI, Request
from httpx2 import ASGITransport, AsyncClient

from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_worker import GenerationWorker
from lib.generation.task_failure import encode_failure
from lib.i18n.display_names import DisplayNames
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.http.i18n import get_display_names, get_locale
from server.routers.generation import tasks as tasks_router
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import make_display_names
from tests.fakes import bind_session_factory, use_generation_queue


def _display_names(request: Request) -> DisplayNames:
    return make_display_names(get_locale(request))


def _build_app(monkeypatch, queue: GenerationQueue, db_factory, *, worker=None) -> FastAPI:
    bind_session_factory(monkeypatch, db_factory)
    use_generation_queue(monkeypatch, queue)
    app = FastAPI()
    app.state.generation_worker = worker
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.dependency_overrides[get_display_names] = _display_names
    app.include_router(tasks_router.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    return app


async def _seed_failed_task(
    queue: GenerationQueue,
    *,
    resource_id: str,
    error_message: str,
    project_name: str = "demo",
    media_type: str = "image",
) -> str:
    enqueued = await queue.enqueue_task(
        project_name=project_name,
        task_type="storyboard",
        media_type=media_type,
        resource_id=resource_id,
    )
    task_id = enqueued["task_id"]
    claimed = await queue.claim_next_task(media_type=media_type)
    assert claimed is not None
    assert claimed["task_id"] == task_id
    await queue.mark_task_failed(task_id, error_message)
    return task_id


class TestRetryArtifactDownload:
    async def test_retry_download_guard_and_reopen_paths(self, monkeypatch, db_factory):
        queue = GenerationQueue(session_factory=db_factory)
        task_id = await _seed_failed_task(queue, resource_id="E1S01", error_message="download failed")

        # 1) Unavailable worker -> 400, SQLite task unchanged
        app_none = _build_app(monkeypatch, queue, db_factory, worker=None)
        async with AsyncClient(transport=ASGITransport(app=app_none), base_url="http://test") as client:
            resp = await client.post(f"/api/v1/tasks/{task_id}/retry-download")
        assert resp.status_code == 400
        assert (await queue.get_task(task_id))["status"] == "failed"

        # 2) Worker stopping -> 503, SQLite task unchanged
        stopping_worker = GenerationWorker(queue=queue, executor=None, resume_executor=None)
        stopping_worker.stop_admission()
        app_stopping = _build_app(monkeypatch, queue, db_factory, worker=stopping_worker)
        async with AsyncClient(transport=ASGITransport(app=app_stopping), base_url="http://test") as client:
            resp = await client.post(f"/api/v1/tasks/{task_id}/retry-download")
        assert resp.status_code == 503
        assert "停机" in resp.json()["detail"]
        assert task_id not in resp.json()["detail"]
        assert (await queue.get_task(task_id))["status"] == "failed"

        # 3) Unresolvable poll timeout -> 500, SQLite task remains failed
        async def unavailable():
            raise RuntimeError("config database unavailable")

        monkeypatch.setattr("lib.generation.generation_worker.read_video_poll_timeout_seconds", unavailable)
        worker = GenerationWorker(queue=queue, executor=None, resume_executor=None)
        app_err = _build_app(monkeypatch, queue, db_factory, worker=worker)
        async with AsyncClient(
            transport=ASGITransport(app=app_err, raise_app_exceptions=False), base_url="http://test"
        ) as client:
            resp = await client.post(f"/api/v1/tasks/{task_id}/retry-download")
        assert resp.status_code == 500
        assert (await queue.get_task(task_id))["status"] == "failed"

        # 4) Reopen succeeds through worker boundary
        class _ReopeningWorker:
            async def retry_artifact_download(self, tid: str):
                return {"task_id": tid, "status": "running", "error_message": None}

        app_ok = _build_app(monkeypatch, queue, db_factory, worker=_ReopeningWorker())
        async with AsyncClient(transport=ASGITransport(app=app_ok), base_url="http://test") as client:
            resp = await client.post(f"/api/v1/tasks/{task_id}/retry-download")
        assert resp.status_code == 200
        assert resp.json()["task"]["task_id"] == task_id
        assert resp.json()["task"]["status"] == "running"


class TestTaskErrorLocalization:
    async def test_list_get_and_project_tasks_render_known_codes_per_locale(self, monkeypatch, db_factory):
        queue = GenerationQueue(session_factory=db_factory)
        t_media = await _seed_failed_task(
            queue,
            resource_id="R1",
            error_message=encode_failure("provider_unsupported_media", provider_id="grok", media_type="image"),
        )
        t_restart = await _seed_failed_task(
            queue,
            resource_id="R2",
            error_message=encode_failure("restart_lost_image"),
        )
        t_resume = await _seed_failed_task(
            queue,
            resource_id="R3",
            error_message=encode_failure("resume_unsupported_provider", provider_id="vidu"),
        )
        t_audio = await _seed_failed_task(
            queue,
            resource_id="R4",
            project_name="proj-audio",
            error_message=encode_failure("restart_lost_audio"),
        )
        app = _build_app(monkeypatch, queue, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            en_by_id = {
                t["task_id"]: t
                for t in (await client.get("/api/v1/tasks", headers={"Accept-Language": "en"})).json()["items"]
            }
            assert en_by_id[t_media]["error_message"] == "Provider Grok does not support image generation"

            zh_by_id = {
                t["task_id"]: t
                for t in (await client.get("/api/v1/tasks", headers={"Accept-Language": "zh"})).json()["items"]
            }
            assert zh_by_id[t_media]["error_message"] == "供应商 Grok 不支持 image 生成"

            vi_by_id = {
                t["task_id"]: t
                for t in (await client.get("/api/v1/tasks", headers={"Accept-Language": "vi"})).json()["items"]
            }
            assert "Grok" in vi_by_id[t_media]["error_message"]
            assert vi_by_id[t_media]["error_message"] != en_by_id[t_media]["error_message"]

            default_zh = {t["task_id"]: t for t in (await client.get("/api/v1/tasks")).json()["items"]}
            assert default_zh[t_restart]["error_message"].startswith("图片任务")

            single = (await client.get(f"/api/v1/tasks/{t_resume}", headers={"Accept-Language": "en"})).json()["task"]
            assert single["error_message"] == (
                "Provider Vidu does not support task resumption; please retry manually to avoid duplicate billing"
            )

            proj = (await client.get("/api/v1/projects/proj-audio/tasks", headers={"Accept-Language": "en"})).json()[
                "items"
            ]
            assert [row["task_id"] for row in proj] == [t_audio]
            assert proj[0]["error_message"].startswith("The audio task was interrupted")


class TestTaskPollingEtag:
    async def test_tasks_endpoints_return_etag_and_304_until_mutated(self, monkeypatch, db_factory):
        queue = GenerationQueue(session_factory=db_factory)
        await queue.enqueue_task(
            project_name="demo",
            task_type="storyboard",
            media_type="image",
            resource_id="E1S01",
            user_id="default",
        )
        app = _build_app(monkeypatch, queue, db_factory)

        endpoints = [
            "/api/v1/tasks?project_name=demo&page_size=200",
            "/api/v1/tasks/active?project_name=demo",
            "/api/v1/projects/demo/tasks?page_size=200",
            "/api/v1/projects/demo/tasks/active",
            "/api/v1/tasks/stats?project_name=demo",
        ]

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            etags: dict[str, str] = {}
            for url in endpoints:
                r1 = await client.get(url)
                assert r1.status_code == 200
                etag = r1.headers.get("etag")
                assert etag is not None, f"missing ETag on {url}"
                assert r1.headers.get("cache-control") == "no-cache"
                etags[url] = etag

                r304 = await client.get(url, headers={"If-None-Match": etag})
                assert r304.status_code == 304, f"expected 304 on {url}"
                assert r304.content == b""

            # Enqueue a second task -> every endpoint must return 200 with a fresh ETag
            await queue.enqueue_task(
                project_name="demo",
                task_type="storyboard",
                media_type="image",
                resource_id="E1S02",
                user_id="default",
            )
            for url in endpoints:
                r_after = await client.get(url, headers={"If-None-Match": etags[url]})
                assert r_after.status_code == 200, f"expected 200 after mutation on {url}"
                assert r_after.headers["etag"] != etags[url]
