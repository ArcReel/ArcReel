"""tasks 路由集成测试（真实 GenerationQueue + 真实 SQLite + 真实 ProjectManager）。"""

from fastapi import FastAPI, Request
from httpx2 import ASGITransport, AsyncClient

from lib.edit_timeline.errors import EditTimelineError
from lib.final_cut.errors import FinalCutError
from lib.generation.generation_queue import GenerationQueue
from lib.generation.generation_result import (
    GenerationAction,
    GenerationProblem,
    encode_generation_problem,
    problem_from_task_failure,
)
from lib.generation.generation_worker import GenerationWorker
from lib.generation.task_failure import encode_failure
from lib.generation.task_failure_encoding import encode_task_failure_message
from lib.i18n import _
from lib.i18n.display_names import DisplayNames
from lib.jianying_draft.errors import JianyingDraftError
from lib.project.project_manager import ProjectManager
from lib.script.reference_video.duration_slots import resolve_duration_slot
from lib.script.reference_video.script_preview import build_script_preview
from lib.script.reference_video.voice_settings import VoiceRenderSettings
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.http.i18n import get_display_names, get_locale
from server.routers.generation import tasks as tasks_router
from server.services.tasks.render_tasks import render_problem
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import make_display_names, make_video_request_facts
from tests.fakes import bind_session_factory, use_generation_queue, use_project_manager

_NO_SCRIPT = {"item_position": None, "item_excerpt": "", "item_thumbnail": None}


def _display_names(request: Request) -> DisplayNames:
    """两个供应商使用同一模型 ID，显示名按供应商区分。"""
    return make_display_names(
        get_locale(request),
        providers={"custom-2": "我的中转站", "custom-3": "另一家中转站"},
        models={("custom-2", "I2V_H3"): "图生视频 H3", ("custom-3", "I2V_H3"): "另一家视频模型"},
    )


def _build_app(
    monkeypatch, queue: GenerationQueue, db_factory, *, pm: ProjectManager | None = None, worker=None
) -> FastAPI:
    bind_session_factory(monkeypatch, db_factory)
    use_generation_queue(monkeypatch, queue)
    monkeypatch.setattr(tasks_router, "get_task_queue", lambda: queue)
    if pm is not None:
        use_project_manager(monkeypatch, pm)
        monkeypatch.setattr(tasks_router, "get_project_manager", lambda: pm)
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
    error_message: str | None = None,
    project_name: str = "demo",
    media_type: str = "image",
    result: dict | None = None,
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
    if result is not None:
        await queue.mark_task_succeeded(task_id, result=result)
    elif error_message is not None:
        await queue.mark_task_failed(task_id, error_message)
    else:
        await queue.mark_task_succeeded(task_id, result={})
    return task_id


class TestTasksRouter:
    async def test_get_task_not_found(self, monkeypatch, db_factory):
        queue = GenerationQueue(session_factory=db_factory)
        app = _build_app(monkeypatch, queue, db_factory)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/v1/tasks/missing-task")
        assert resp.status_code == 404
        assert "不存在" in resp.json()["detail"]

    async def test_task_router_endpoints_after_enqueue_claim_fail(self, monkeypatch, db_factory):
        queue = GenerationQueue(session_factory=db_factory)
        task_id = await _seed_failed_task(queue, resource_id="E1S01", error_message="mock fail")
        app = _build_app(monkeypatch, queue, db_factory)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            task_resp = await client.get(f"/api/v1/tasks/{task_id}")
            assert task_resp.status_code == 200
            assert task_resp.json()["task"]["status"] == "failed"

            list_resp = await client.get("/api/v1/tasks?project_name=demo")
            assert list_resp.status_code == 200
            assert list_resp.json()["total"] == 1

            stats_resp = await client.get("/api/v1/tasks/stats?project_name=demo")
            assert stats_resp.status_code == 200
            assert stats_resp.json()["stats"]["failed"] == 1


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
    async def test_video_warnings_use_the_selected_providers_model_name(self, monkeypatch, db_factory):
        queue = GenerationQueue(session_factory=db_factory)
        facts = make_video_request_facts(provider_id="custom-2", model_id="I2V_H3", voice_consistency="none")
        preview = build_script_preview(
            "@[角色]{你好}", {"characters": {"角色": {}}}, VoiceRenderSettings.from_request_facts(facts)
        )
        warnings = [
            resolve_duration_slot(7, [5, 10]).warning(provider=facts.provider_id, model=facts.model_id),
            *preview.warnings,
        ]
        await _seed_failed_task(queue, resource_id="E1U1", result={"warnings": warnings})
        app = _build_app(monkeypatch, queue, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for locale in ("zh", "en", "vi"):
                rendered = (await client.get("/api/v1/tasks", headers={"Accept-Language": locale})).json()["items"][0][
                    "result"
                ]["warnings"]
                assert len(rendered) == 2
                for message in rendered:
                    assert "图生视频 H3" in message
                    assert "I2V_H3" not in message
                    assert "另一家视频模型" not in message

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

    async def test_render_and_edit_timeline_problems_localize_without_mutating_sqlite(self, monkeypatch, db_factory):
        bind_session_factory(monkeypatch, db_factory)
        queue = GenerationQueue(session_factory=db_factory)
        corrupted = {"unit_id": "E1U2", "resource_type": "audio", "version": 3}
        render_cases = [
            ("jianying_draft_presentation_unavailable", {"unit_id": "E1U2"}),
            ("jianying_draft_hold_frame_unavailable", {"clip_id": "c1"}),
            ("jianying_draft_acceptance_failed", {}),
            ("jianying_draft_blocked", {"issues": [{"unit_id": "E1U2", "code": "video_missing"}]}),
            ("final_cut_video_version_corrupted", {**corrupted, "resource_type": "reference_videos"}),
            ("final_cut_narration_version_corrupted", corrupted),
        ]
        edit_cases = [
            ("timeline_invalid", {"file": "tl-1.json"}, "edit_timeline_invalid", {"file": "tl-1.json"}),
            ("project_not_found", {"project": "demo"}, "project_not_found", {"name": "demo"}),
        ]
        raw_envelopes: dict[str, str] = {}
        render_ids: list[tuple[str, str, dict]] = []
        for idx, (code, params) in enumerate(render_cases):
            envelope = encode_generation_problem(
                render_problem(
                    (FinalCutError if code.startswith("final_cut_") else JianyingDraftError)(code, "诊断原文", **params)
                )
            )
            tid = await _seed_failed_task(queue, project_name="", resource_id=f"RC{idx}", error_message=envelope)
            raw_envelopes[tid] = envelope
            render_ids.append((tid, code, params))

        edit_ids: list[tuple[str, str, dict, str, dict]] = []
        for idx, (code, params, key, values) in enumerate(edit_cases):
            envelope = encode_generation_problem(render_problem(EditTimelineError(code, "诊断原文", **params)))
            tid = await _seed_failed_task(queue, project_name="", resource_id=f"EC{idx}", error_message=envelope)
            raw_envelopes[tid] = envelope
            edit_ids.append((tid, code, params, key, values))

        app = _build_app(monkeypatch, queue, db_factory)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for locale in ("zh", "en", "vi"):
                by_id = {
                    row["task_id"]: row
                    for row in (await client.get("/api/v1/tasks", headers={"Accept-Language": locale})).json()["items"]
                }
                for tid, code, params in render_ids:
                    row = by_id[tid]
                    translated_params = {**params, "units": "E1U2"} if "issues" in params else params
                    assert row["error_message"] == _(code, locale=locale, **translated_params)
                    assert row["error_message"] not in {code, "诊断原文"}
                    assert (row["error_code"], row["error_params"]) == (code, params)
                for tid, code, params, key, values in edit_ids:
                    row = by_id[tid]
                    assert row["error_message"] == _(key, locale=locale, **values)
                    assert "{" not in row["error_message"]
                    assert (row["error_code"], row["error_params"]) == (code, params)

        for tid, expected_raw in raw_envelopes.items():
            assert (await queue.get_task(tid))["error_message"] == expected_raw

    async def test_text_provider_deleted_provider_and_passthrough_errors(self, monkeypatch, db_factory):
        from lib.config.resolver import NoAvailableProviderError

        queue = GenerationQueue(session_factory=db_factory)
        encoded_no_text = encode_task_failure_message(NoAvailableProviderError("固定中文诊断", media_type="text"))
        t_direct = await _seed_failed_task(queue, resource_id="T1", error_message=encoded_no_text)
        t_queued = await _seed_failed_task(
            queue,
            resource_id="T2",
            error_message=encode_generation_problem(problem_from_task_failure(encoded_no_text)),
        )
        t_plan = await _seed_failed_task(
            queue,
            resource_id="T3",
            error_message=encode_generation_problem(
                GenerationProblem(
                    code="episode_planning_failed",
                    detail="源文件不存在：source/a.txt",
                    action=GenerationAction.RETRY,
                )
            ),
        )
        params = {"provider": "custom-2", "model": "I2V_H3"}
        t_model = await _seed_failed_task(
            queue,
            resource_id="T4",
            error_message=encode_generation_problem(
                GenerationProblem(
                    code="video_capability_missing_r2v",
                    detail="❌ 服务端原文",
                    action=GenerationAction.CONFIGURE_PROVIDER,
                    params=params,
                )
            ),
        )
        encoded_deleted = encode_failure("video_capability_missing_r2v", provider="custom-9", model="I2V_H3")
        t_deleted = await _seed_failed_task(queue, resource_id="T5", error_message=encoded_deleted)
        t_db = await _seed_failed_task(
            queue,
            resource_id="T6",
            error_message=encode_generation_problem(
                GenerationProblem(
                    code="internal_server_error",
                    detail="internal_server_error",
                    action=GenerationAction.RETRY,
                )
            ),
        )
        t_raw = await _seed_failed_task(queue, resource_id="T7", error_message="RuntimeError: provider 500")
        t_legacy = await _seed_failed_task(
            queue,
            resource_id="T8",
            error_message="[restart_lost] image 任务无法接续，需手动重试以避免重复计费",
        )
        t_refused = await _seed_failed_task(
            queue,
            resource_id="T9",
            error_message=encode_generation_problem(
                GenerationProblem(
                    code="generation_refused", detail="❌ 源文读取失败", action=GenerationAction.FIX_INPUT
                )
            ),
        )
        t_ok = await _seed_failed_task(queue, resource_id="T10", error_message=None)

        app = _build_app(monkeypatch, queue, db_factory)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for locale in ("zh", "en", "vi", "ru"):
                by_id = {
                    row["task_id"]: row
                    for row in (await client.get("/api/v1/tasks", headers={"Accept-Language": locale})).json()["items"]
                }
                for tid in (t_direct, t_queued):
                    assert by_id[tid]["error_code"] == "text_default_model_not_set"
                    assert by_id[tid]["error_params"] == {"media_type": "text"}
                    assert by_id[tid]["error_message"] == _("text_default_model_not_set", locale=locale)
                    assert "固定中文诊断" not in by_id[tid]["error_message"]
                assert by_id[t_db]["error_message"] == _("internal_server_error", locale=locale)
                assert by_id[t_db]["error_detail"] == "internal_server_error"

            for locale in ("zh", "en", "vi"):
                by_id = {
                    row["task_id"]: row
                    for row in (await client.get("/api/v1/tasks", headers={"Accept-Language": locale})).json()["items"]
                }
                assert by_id[t_model]["error_message"] == _(
                    "video_capability_missing_r2v", locale=locale, provider="我的中转站", model="图生视频 H3"
                )
                assert (
                    by_id[t_model]["error_code"],
                    by_id[t_model]["error_params"],
                    by_id[t_model]["error_detail"],
                ) == (
                    "video_capability_missing_r2v",
                    params,
                    "❌ 服务端原文",
                )
                assert _("deleted_provider_display_name", locale=locale) in by_id[t_deleted]["error_message"]
                assert "custom-9" not in by_id[t_deleted]["error_message"]
                assert by_id[t_deleted]["error_params"] == {"provider": "custom-9", "model": "I2V_H3"}
                assert by_id[t_deleted]["error_detail"] == encoded_deleted

            plan_msgs = {
                locale: next(
                    row["error_message"]
                    for row in (await client.get("/api/v1/tasks", headers={"Accept-Language": locale})).json()["items"]
                    if row["task_id"] == t_plan
                )
                for locale in ("zh", "en", "vi")
            }
            assert plan_msgs == {
                "zh": "出现错误，请重试；反复失败时，可以交给 Agent 排查",
                "en": "An error occurred. Try again, or hand it to the Agent if it keeps failing",
                "vi": "Đã xảy ra lỗi. Hãy thử lại, hoặc giao cho Agent nếu vẫn thất bại",
            }

            en_by_id = {
                row["task_id"]: row
                for row in (await client.get("/api/v1/tasks", headers={"Accept-Language": "en"})).json()["items"]
            }
            assert en_by_id[t_raw]["error_message"] == "RuntimeError: provider 500"
            assert en_by_id[t_legacy]["error_message"] == "[restart_lost] image 任务无法接续，需手动重试以避免重复计费"
            assert en_by_id[t_refused]["error_message"] == "❌ 源文读取失败"
            assert en_by_id[t_ok]["error_message"] is None
            for tid in (t_raw, t_legacy, t_refused, t_ok):
                assert "error_detail" not in en_by_id[tid]


class TestTaskResourceRefs:
    """任务的条目 ID 带集 ID：列表与取消预览附上所属集的标题、播出位置与集内 ID。"""

    async def test_list_and_cancel_preview_carry_the_episode_title_and_position(
        self, monkeypatch, tmp_path, db_factory
    ):
        projects = ProjectManager(tmp_path / "projects")
        projects.create_project("demo")
        projects.create_project_metadata("demo", "Demo")
        projects.add_character("demo", "张三", "角色")
        projects.update_project(
            "demo",
            lambda project: project.update(
                episodes=[
                    {"episode": 7, "title": "山门", "script_file": "scripts/episode_7.json"},
                    {"episode": 3, "title": "下山", "script_file": "scripts/episode_3.json"},
                ]
            ),
        )
        queue = GenerationQueue(session_factory=db_factory, project_manager=projects)
        bind_session_factory(monkeypatch, db_factory)

        t_a = (
            await queue.enqueue_task(
                project_name="demo", task_type="storyboard", media_type="image", resource_id="E3S02"
            )
        )["task_id"]
        t_b = (
            await queue.enqueue_task(project_name="demo", task_type="character", media_type="image", resource_id="张三")
        )["task_id"]
        t_c = (
            await queue.enqueue_task(
                project_name="missing", task_type="storyboard", media_type="image", resource_id="E3S02"
            )
        )["task_id"]
        await queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="E7U01",
            dependency_task_id=t_a,
        )

        app = _build_app(monkeypatch, queue, db_factory, pm=projects)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            listed = (await client.get("/api/v1/tasks")).json()["items"]
            preview = (await client.get(f"/api/v1/tasks/{t_a}/cancel-preview")).json()

        by_id = {task["task_id"]: task["resource_ref"] for task in listed}
        assert by_id[t_a] == {"episode_title": "下山", "episode_position": 2, "item_id": "S02", **_NO_SCRIPT}
        assert by_id[t_b] is None
        assert by_id[t_c] is None
        assert preview["task"]["resource_ref"] == {
            "episode_title": "下山",
            "episode_position": 2,
            "item_id": "S02",
            **_NO_SCRIPT,
        }
        assert [task["resource_ref"] for task in preview["cascaded"]] == [
            {"episode_title": "山门", "episode_position": 1, "item_id": "U01", **_NO_SCRIPT}
        ]
