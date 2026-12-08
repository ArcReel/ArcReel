"""端点测试 API：预览请求、验证响应、测试连接三个端点。

三者共用保存接口那一个校验器，因此错误码集一致——本文件用同一份非法定义打四个入口来锁住这一点。
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Generator
from io import BytesIO
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from lib.billing.ledger import Ledger
from lib.config.resolver import ConfigResolver
from lib.config.service import ConfigService
from lib.custom_provider import make_endpoint_key, make_provider_id
from lib.custom_provider.endpoint_test import TrialRunManager
from lib.db import get_async_session
from lib.db.models.api_call import ApiCall
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from server.auth import CurrentUserInfo, get_current_user
from server.error_handlers import register_error_handlers
from server.routers import custom_endpoints
from server.routers.endpoint_tests import get_config_resolver, get_trial_run_manager
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import comfyui_endpoint_definition, custom_endpoint_definition, image_bytes
from tests.fakes import MP4_BYTES, PNG_BYTES, bind_session_factory, bounded_poll_clock
from tests.http_capture import capture_http, only_request, request_json

PARAMETERS = {"model": "video-x", "prompt": "纸船顺流而下", "duration_seconds": 5}
INLINE_CREDENTIALS = {"base_url": "https://relay.test", "api_key": "sk-secret-key-1234"}
COMFYUI_CREDENTIALS = {"base_url": "https://comfy.test", "api_key": ""}


@pytest.fixture
def file_db_engine(file_db_factory: async_sessionmaker[AsyncSession]) -> AsyncEngine:
    """本文件各夹具共用的文件库 engine，每个连接独立。

    ``TestClient`` 在响应体发完即返回，请求依赖的 session 收尾与后台 trial run 的落账并发写库；
    独立连接让两边的事务互不连带。
    """
    return file_db_factory.kw["bind"]


@pytest.fixture
def trial_runs(tmp_path, file_db_engine) -> TrialRunManager:
    """隔离到 tmp_path 与文件库的登记处，经依赖覆盖注入。"""
    return TrialRunManager(
        root=tmp_path / "trial_runs",
        ledger=Ledger(session_factory=async_sessionmaker(file_db_engine, expire_on_commit=False)),
        read_poll_timeout=_fixed_timeout,
    )


@pytest.fixture
def endpoint_tests_app(file_db_engine, trial_runs: TrialRunManager, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    bind_session_factory(monkeypatch, session_factory)
    app = FastAPI()

    async def _override_session():
        async with session_factory() as db_session:
            yield db_session

    app.dependency_overrides[get_async_session] = _override_session
    app.dependency_overrides[get_trial_run_manager] = lambda: trial_runs
    app.dependency_overrides[get_config_resolver] = lambda: ConfigResolver(session_factory)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="test", sub="test", role="admin")
    app.include_router(custom_endpoints.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    register_error_handlers(app)
    return app


@pytest.fixture
def client(endpoint_tests_app: FastAPI) -> Generator[TestClient, None, None]:
    with TestClient(endpoint_tests_app) as test_client:
        yield test_client


async def _fixed_timeout() -> int:
    return 600


def _mock_successful_run(router) -> None:
    router.post("https://relay.test/v1/video/create").mock(
        return_value=httpx2.Response(200, json={"task_id": "job-42"})
    )
    router.get("https://relay.test/v1/video/fetch/job-42").mock(
        return_value=httpx2.Response(
            200, json={"status": "completed", "video_url": "https://relay.test/files/job-42.mp4"}
        )
    )
    router.get("https://relay.test/files/job-42.mp4").mock(return_value=httpx2.Response(200, content=b"video"))


def _mock_successful_comfyui_run(router) -> None:
    """一台跑得通的假 ComfyUI：提交给 prompt_id，第二次查 history 出终态，产物经 /view 取回。

    ``/queue`` 一并给出：history 还空着的那一轮要据这张表判任务是不是丢了，队列里有这一笔才
    说明它还在排。
    """
    router.post("https://comfy.test/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
    router.get("https://comfy.test/queue").mock(
        return_value=httpx2.Response(200, json={"queue_running": [[0, "p-1", {}, [], {}]], "queue_pending": []})
    )
    router.get("https://comfy.test/history/p-1").mock(
        side_effect=[
            httpx2.Response(200, json={}),
            httpx2.Response(
                200,
                json={
                    "p-1": {
                        "status": {"completed": True, "status_str": "success"},
                        "outputs": {"9": {"gifs": [{"filename": "final.mp4", "subfolder": "", "type": "output"}]}},
                    }
                },
            ),
        ]
    )
    router.get("https://comfy.test/view").mock(return_value=httpx2.Response(200, content=MP4_BYTES))


def _mock_successful_comfyui_image_run(router) -> None:
    """同上，但产物是一张图：产物挂在 ``images`` 键上，取回的字节带 PNG 文件头。"""
    router.post("https://comfy.test/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
    router.get("https://comfy.test/queue").mock(
        return_value=httpx2.Response(200, json={"queue_running": [[0, "p-1", {}, [], {}]], "queue_pending": []})
    )
    router.get("https://comfy.test/history/p-1").mock(
        return_value=httpx2.Response(
            200,
            json={
                "p-1": {
                    "status": {"completed": True, "status_str": "success"},
                    "outputs": {
                        "9": {"images": [{"filename": "ArcReel_00001_.png", "subfolder": "", "type": "output"}]}
                    },
                }
            },
        )
    )
    router.get("https://comfy.test/view").mock(return_value=httpx2.Response(200, content=PNG_BYTES))


def _comfyui_image_definition() -> dict[str, Any]:
    """一份图像 ComfyUI 端点定义：图像端点没有帧率与负向入口这两个语义键。"""
    definition = comfyui_endpoint_definition(media_type="image")
    definition["bindings"] = {
        key: value for key, value in definition["bindings"].items() if key not in ("fps", "negative_prompt")
    }
    return definition


def _mock_comfyui_run_stuck_in_polling(router) -> asyncio.Event:
    """一台提交得了、却永远查不出终态的假 ComfyUI；返回的事件在第一次查 history 时置位。

    等这次握手等到的正是「远端已经有一笔在跑、本地也已进了轮询」，即取消要叫停的那个局面，
    不必去猜事件循环要让步多少次。
    """
    polling = asyncio.Event()
    gate = asyncio.Event()

    async def _never_settles(_request: httpx2.Request) -> httpx2.Response:
        polling.set()
        await gate.wait()
        raise AssertionError("闸口只由取消解除，不该走到这里")

    router.post("https://comfy.test/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
    router.get("https://comfy.test/history/p-1").mock(side_effect=_never_settles)
    router.get("https://comfy.test/system_stats").mock(
        return_value=httpx2.Response(200, json={"system": {"comfyui_version": "0.26.1"}})
    )
    return polling


def _post(client: TestClient, path: str, payload: dict[str, Any]):
    return client.post(f"/api/v1/custom-endpoints/{path}", json=payload)


def _hold_submit(router) -> asyncio.Queue[None]:
    """让提交请求停在一道只由取消解除的闸口上，run 在测试说停之前一定还在进行。

    「仍在进行」若靠 ``status: processing`` 的轮询维持，就成了一场竞速：假表下的一轮轮询几乎
    不耗真实时间，后台任务能在两次断言之间跑满 ``poll_timeout`` 撞进终态、把名额让出去。闸口
    把这段生命周期交给测试，机器负载再高结论也不变。

    每个提交请求到达闸口时往返回的队列里放一项。取消前先经 ``client.portal.call(queue.get)``
    等它：``create`` 返回时后台任务可能还在提交之前的记账插入里，取消落在那里会让 SQLAlchemy
    作废连接，内存库随唯一的连接一起丢掉表，下一笔 run 插账即失败、自行结束，取消它得到 404。
    """
    arrived: asyncio.Queue[None] = asyncio.Queue()
    gate = asyncio.Event()

    async def _never_responds(_request: httpx2.Request) -> httpx2.Response:
        arrived.put_nowait(None)
        await gate.wait()
        raise AssertionError("闸口只由取消解除，不该走到这里")

    router.post("https://relay.test/v1/video/create").mock(side_effect=_never_responds)
    return arrived


class TestPreviewRequest:
    def test_returns_the_rendered_submit_and_poll_requests(self, client: TestClient):
        resp = _post(
            client,
            "preview-request",
            {
                "definition": custom_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": INLINE_CREDENTIALS,
            },
        )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["submit"]["url"] == "https://relay.test/v1/video/create"
        assert body["submit"]["headers"]["Authorization"] == "Bearer ****1234"
        assert body["poll"]["url"].endswith("{{ task_id }}")
        assert body["result"] is None

    def test_a_fixed_url_definition_previews_with_only_an_api_key(self, client: TestClient):
        """三节 URL 都写死绝对地址时，只带 api_key 的凭证不得被丢弃成占位符。"""
        definition = custom_endpoint_definition()
        definition["submit"] = {**definition["submit"], "url": "https://fixed.test/v1/video/create"}
        definition["poll"] = {**definition["poll"], "url": "https://fixed.test/v1/video/fetch/{{ task_id }}"}

        resp = _post(
            client,
            "preview-request",
            {
                "definition": definition,
                "parameters": PARAMETERS,
                "credentials": {"api_key": "sk-secret-key-1234"},
            },
        )

        assert resp.status_code == 200, resp.text
        assert resp.json()["submit"]["headers"]["Authorization"] == "Bearer ****1234"

    def test_reads_credentials_from_a_stored_provider(self, client: TestClient, stored_provider):
        resp = _post(
            client,
            "preview-request",
            {
                "definition": custom_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": {"provider_id": stored_provider["provider_id"]},
            },
        )

        assert resp.status_code == 200, resp.text
        assert resp.json()["submit"]["url"].startswith("https://api.example.com/")

    def test_an_uploaded_asset_becomes_a_size_summary(self, client: TestClient):
        resp = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {
                        "definition": custom_endpoint_definition(),
                        "parameters": PARAMETERS,
                        "credentials": INLINE_CREDENTIALS,
                    }
                )
            },
            files={"start_image": ("frame.png", b"x" * 1024, "image/png")},
        )

        assert resp.status_code == 200, resp.text
        assert resp.json()["submit"]["body"]["image"] == "<data:image/png;base64, 1024 bytes>"


class TestComfyuiPreviewAudio:
    def test_image_workflow_refuses_an_uploaded_reference_without_a_slot(self, client: TestClient):
        response = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {
                        "definition": _comfyui_image_definition(),
                        "parameters": PARAMETERS,
                        "credentials": COMFYUI_CREDENTIALS,
                    }
                )
            },
            files={"reference_images": ("ref.png", image_bytes(), "image/png")},
        )
        assert response.status_code == 400, response.text
        assert "最多接受 0 张参考图" in response.text
        assert "#1" in response.text

    def test_audio_the_workflow_cannot_take_is_a_400(self, client: TestClient):
        resp = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {
                        "definition": comfyui_endpoint_definition(),
                        "parameters": PARAMETERS,
                        "credentials": COMFYUI_CREDENTIALS,
                    }
                )
            },
            files={"reference_audio_files": ("voice.wav", b"x", "audio/wav")},
        )

        assert resp.status_code == 400, resp.text


class TestAssetLimits:
    def test_more_files_than_the_cap_are_rejected(self, client: TestClient):
        files = [("reference_images", (f"r{i}.png", b"x", "image/png")) for i in range(17)]
        resp = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {
                        "definition": custom_endpoint_definition(),
                        "parameters": PARAMETERS,
                        "credentials": INLINE_CREDENTIALS,
                    }
                )
            },
            files=files,
        )

        assert resp.status_code == 400
        assert "16" in resp.json()["detail"]

    def test_files_under_unknown_field_names_still_count(self, client: TestClient):
        """换个字段名的文件同样已被解析缓冲；不数进去，上限就是换个 key 即可绕开的摆设。"""
        files = [(f"junk_{i}", (f"r{i}.png", b"x", "image/png")) for i in range(17)]
        resp = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {
                        "definition": custom_endpoint_definition(),
                        "parameters": PARAMETERS,
                        "credentials": INLINE_CREDENTIALS,
                    }
                )
            },
            files=files,
        )

        assert resp.status_code == 400
        assert "16" in resp.json()["detail"]


class TestCheckResponse:
    def test_reports_hits_misses_and_the_mapped_status(self, client: TestClient):
        definition = custom_endpoint_definition()
        definition["poll"]["extract"]["video_url"] = ["$.data.url", "$.video_url"]

        resp = _post(
            client,
            "check-response",
            {
                "definition": definition,
                "stage": "poll",
                "response_body": {"status": "completed", "video_url": "https://cdn/v.mp4"},
            },
        )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "succeeded"
        video = next(field for field in body["fields"] if field["key"] == "video_url")
        assert [attempt["matched"] for attempt in video["attempts"]] == [False, True]

    def test_accepts_a_pasted_response_string(self, client: TestClient):
        resp = _post(
            client,
            "check-response",
            {"definition": custom_endpoint_definition(), "stage": "poll", "response_body": '{"status": "pending"}'},
        )

        assert resp.json()["status"] == "queued"


class TestSharedValidation:
    """非法定义在三个测试端点与保存接口报出同一错误码集。"""

    @staticmethod
    def _codes(payload: dict[str, Any]) -> set[str]:
        return {error["code"] for error in payload["diagnostic"]["errors"]}

    def test_the_same_definition_yields_the_same_codes_everywhere(self, client: TestClient):
        broken = custom_endpoint_definition()
        broken["submit"]["body"]["key"] = "{{ api_key }}"

        saved = client.post("/api/v1/custom-endpoints", json=broken)
        previewed = _post(
            client,
            "preview-request",
            {"definition": broken, "parameters": PARAMETERS, "credentials": INLINE_CREDENTIALS},
        )
        checked = _post(client, "check-response", {"definition": broken, "stage": "poll", "response_body": {}})
        tried = _post(
            client,
            "trial-runs",
            {"definition": broken, "parameters": PARAMETERS, "credentials": INLINE_CREDENTIALS},
        )

        assert [saved.status_code, previewed.status_code, checked.status_code, tried.status_code] == [422] * 4
        assert [self._codes(resp.json()) for resp in (saved, previewed, checked, tried)] == [
            {"api_key_outside_auth"}
        ] * 4

    def test_a_render_failure_reports_the_shared_diagnostic_shape(self, client: TestClient):
        definition = custom_endpoint_definition()
        definition["enum_maps"] = {"duration": {"10": 10}}

        resp = client.post(
            "/api/v1/custom-endpoints/preview-request",
            json={"definition": definition, "parameters": PARAMETERS, "credentials": INLINE_CREDENTIALS},
            headers={"Accept-Language": "en"},
        )

        assert resp.status_code == 422
        assert resp.json()["diagnostic"]["errors"][0] == {
            "path": "submit",
            "code": "enum_map_value_missing",
            "message": "enum_maps.duration has no entry for '5'",
        }


class TestTrialRuns:
    def test_unreadable_start_image_reports_the_uploaded_basename(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        with capture_http() as outbound:
            created = client.post(
                "/api/v1/custom-endpoints/trial-runs",
                data={
                    "payload": json.dumps(
                        {
                            "definition": custom_endpoint_definition(),
                            "parameters": PARAMETERS,
                            "credentials": INLINE_CREDENTIALS,
                        }
                    )
                },
                files={"start_image": ("upload/坏图.png", b"invalid png", "image/png")},
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["error_code"] == "video_start_image_unreadable"
        assert "坏图.png" in fetched["error"]
        assert "upload/" not in fetched["error"]
        assert not outbound.calls

    def test_comfyui_overflow_reports_only_the_excess_upload(self, client: TestClient, trial_runs: TrialRunManager):
        definition = _comfyui_image_definition()
        definition["workflow"]["20"] = {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}}
        definition["bindings"]["reference_images"] = [{"node": "20", "input": "image", "class_type": "LoadImage"}]
        with capture_http() as outbound:
            created = client.post(
                "/api/v1/custom-endpoints/trial-runs",
                data={
                    "payload": json.dumps(
                        {
                            "definition": definition,
                            "parameters": PARAMETERS,
                            "credentials": COMFYUI_CREDENTIALS,
                        }
                    )
                },
                files=[
                    ("reference_images", ("accepted.png", PNG_BYTES, "image/png")),
                    ("reference_images", ("excess.png", PNG_BYTES, "image/png")),
                ],
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["error_code"] == "image_reference_images_exceeded"
        assert "excess.png" in fetched["error"]
        assert "accepted.png" not in fetched["error"]
        assert not outbound.calls

    def test_runs_to_a_terminal_state_and_serves_the_artifact(self, client: TestClient, trial_runs: TrialRunManager):
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": custom_endpoint_definition(),
                    "parameters": PARAMETERS,
                    "credentials": INLINE_CREDENTIALS,
                },
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}")
        assert fetched.json()["status"] == "succeeded"
        assert fetched.json()["request"]["url"] == "https://relay.test/v1/video/create"
        artifact = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}/artifact")
        assert artifact.status_code == 200
        assert artifact.content == b"video"

    def test_failed_run_diagnostic_is_rendered_in_the_read_request_locale(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        definition = custom_endpoint_definition()
        definition["submit"]["extract"]["task_id"] = ["$[?@.a == 1e400]"]
        with capture_http() as router:
            router.post("https://relay.test/v1/video/create").mock(return_value=httpx2.Response(200, json={"a": 1}))
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": definition,
                    "parameters": PARAMETERS,
                    "credentials": INLINE_CREDENTIALS,
                },
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        en = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}", headers={"Accept-Language": "en"}).json()
        vi = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}", headers={"Accept-Language": "vi"}).json()
        assert en["error"] == (
            "Endpoint response extraction failed: Could not evaluate extraction path: $[?@.a == 1e400]"
        )
        assert vi["error"] == (
            "Không thể trích xuất phản hồi endpoint: Không thể đánh giá đường dẫn trích xuất: $[?@.a == 1e400]"
        )

    def test_a_second_concurrent_run_is_refused(self, client: TestClient, trial_runs: TrialRunManager):
        with capture_http() as router:
            submits = _hold_submit(router)
            payload = {
                "definition": custom_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": INLINE_CREDENTIALS,
            }
            first = _post(client, "trial-runs", payload)
            second = _post(client, "trial-runs", payload)

            assert first.status_code == 201
            assert second.status_code == 409

            run_id = first.json()["id"]
            client.portal.call(submits.get)
            cancelled = client.post(f"/api/v1/custom-endpoints/trial-runs/{run_id}/cancel")
            assert cancelled.status_code == 204
            third = _post(client, "trial-runs", payload)
            assert third.status_code == 201
            # 这一笔也要在离开 http 替身之前停掉，否则它会挂在闸口上直到事件循环消亡。
            third_id = third.json()["id"]
            client.portal.call(submits.get)
            assert client.post(f"/api/v1/custom-endpoints/trial-runs/{third_id}/cancel").status_code == 204

    def test_allows_three_different_targets_concurrently_and_refuses_fourth_until_cancel(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        with capture_http() as router:
            submits = _hold_submit(router)

            def payload_for(name: str, *, model: str = "video-x") -> dict[str, object]:
                base = custom_endpoint_definition()
                return {
                    "definition": {**base, "meta": {**base["meta"], "name": name}},
                    "parameters": {**PARAMETERS, "model": model},
                    "credentials": INLINE_CREDENTIALS,
                }

            started_ids = []
            for idx in range(3):
                resp = _post(client, "trial-runs", payload_for(f"endpoint-{idx}"))
                assert resp.status_code == 201
                started_ids.append(resp.json()["id"])
                client.portal.call(submits.get)

            dup = _post(client, "trial-runs", payload_for("endpoint-0", model="other-model"))
            assert dup.status_code == 409

            fourth = _post(client, "trial-runs", payload_for("endpoint-3"))
            assert fourth.status_code == 409
            assert "3" in fourth.json()["detail"]
            assert fourth.json()["detail"] != dup.json()["detail"]

            assert client.post(f"/api/v1/custom-endpoints/trial-runs/{started_ids[0]}/cancel").status_code == 204
            retried = _post(client, "trial-runs", payload_for("endpoint-3"))
            assert retried.status_code == 201
            client.portal.call(submits.get)
            for run_id in [*started_ids[1:], retried.json()["id"]]:
                assert client.post(f"/api/v1/custom-endpoints/trial-runs/{run_id}/cancel").status_code == 204

    def test_a_cancelled_run_leaves_nothing_to_read(self, client: TestClient, trial_runs: TrialRunManager):
        with capture_http() as router:
            submits = _hold_submit(router)
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": custom_endpoint_definition(),
                    "parameters": PARAMETERS,
                    "credentials": INLINE_CREDENTIALS,
                },
            )
            run_id = created.json()["id"]
            client.portal.call(submits.get)
            assert client.post(f"/api/v1/custom-endpoints/trial-runs/{run_id}/cancel").status_code == 204

        assert client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").status_code == 404

    def test_requires_credentials(self, client: TestClient, trial_runs: TrialRunManager):
        resp = _post(client, "trial-runs", {"definition": custom_endpoint_definition(), "parameters": PARAMETERS})

        assert resp.status_code == 400

    def test_a_definition_with_fixed_urls_runs_without_a_base_url(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        """三节 URL 都写死绝对地址的定义没有一处会用到接口地址，不必逼调用方编一个假地址。"""
        definition = custom_endpoint_definition()
        definition["submit"] = {**definition["submit"], "url": "https://fixed.test/v1/video/create"}
        definition["poll"] = {**definition["poll"], "url": "https://fixed.test/v1/video/fetch/{{ task_id }}"}

        with capture_http() as router, bounded_poll_clock():
            router.post("https://fixed.test/v1/video/create").mock(
                return_value=httpx2.Response(200, json={"task_id": "job-42"})
            )
            router.get("https://fixed.test/v1/video/fetch/job-42").mock(
                return_value=httpx2.Response(200, json={"status": "processing"})
            )
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": definition,
                    "parameters": PARAMETERS,
                    "credentials": {"api_key": "sk-secret-key-1234"},
                },
            )
            assert created.status_code == 201, created.text
            assert created.json()["provider"] == "fixed.test"
            client.post(f"/api/v1/custom-endpoints/trial-runs/{created.json()['id']}/cancel")

    def test_a_credential_free_definition_runs_without_credentials(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        """auth 为空且三节 URL 全写死绝对地址的定义没有一处用得上凭证，不带凭证即可发起。"""
        definition = custom_endpoint_definition(auth={})
        definition["submit"] = {**definition["submit"], "url": "https://fixed.test/v1/video/create"}
        definition["poll"] = {**definition["poll"], "url": "https://fixed.test/v1/video/fetch/{{ task_id }}"}

        with capture_http() as router, bounded_poll_clock():
            router.post("https://fixed.test/v1/video/create").mock(
                return_value=httpx2.Response(200, json={"task_id": "job-42"})
            )
            router.get("https://fixed.test/v1/video/fetch/job-42").mock(
                return_value=httpx2.Response(200, json={"status": "processing"})
            )
            created = _post(client, "trial-runs", {"definition": definition, "parameters": PARAMETERS})
            assert created.status_code == 201, created.text
            client.post(f"/api/v1/custom-endpoints/trial-runs/{created.json()['id']}/cancel")

    def test_a_model_ref_to_a_builtin_declarative_endpoint_reports_diagnostics(
        self, client: TestClient, trial_runs: TrialRunManager, stored_builtin_endpoint_model_row: dict[str, Any]
    ):
        """定义随版发布不该让结果体缺渲染请求与逐阶段提取——与 ce-* 走同一条诊断路。"""
        with capture_http() as router, bounded_poll_clock():
            router.post("https://relay.test/v1/video/generations").mock(
                return_value=httpx2.Response(200, json={"task_id": "job-42"})
            )
            router.get("https://relay.test/v1/video/generations/job-42").mock(
                return_value=httpx2.Response(
                    200, json={"status": "succeeded", "url": "https://relay.test/files/job-42.mp4"}
                )
            )
            router.get("https://relay.test/files/job-42.mp4").mock(return_value=httpx2.Response(200, content=b"video"))
            created = _post(
                client,
                "trial-runs",
                {
                    "model_ref": {
                        "provider_id": stored_builtin_endpoint_model_row["provider_id"],
                        "model_id": stored_builtin_endpoint_model_row["model_id"],
                    },
                    "parameters": PARAMETERS,
                },
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded"
        assert fetched["request"]["url"] == "https://relay.test/v1/video/generations"
        assert fetched["extractions"]["submit"]["task_id"] == "job-42"

    def test_a_builtin_minimax_model_ref_reports_declarative_diagnostics(
        self, client: TestClient, trial_runs: TrialRunManager, stored_minimax_config: None
    ):
        """内置模型行走声明式装配：结果体同样给出渲染请求与逐阶段提取，不因定义随版发布而缺段。"""
        with capture_http() as router, bounded_poll_clock():
            router.post("https://api.minimaxi.com/v2/video_generation").mock(
                return_value=httpx2.Response(200, json={"task_id": "t-1"})
            )
            router.get("https://api.minimaxi.com/v2/query/video_generation/t-1").mock(
                return_value=httpx2.Response(
                    200, json={"task": {"status": "succeeded", "content": {"url": "https://cdn.test/mm/h3.mp4"}}}
                )
            )
            router.get("https://cdn.test/mm/h3.mp4").mock(return_value=httpx2.Response(200, content=b"video"))
            created = _post(
                client,
                "trial-runs",
                {"model_ref": {"provider_id": "minimax", "model_id": "MiniMax-H3"}, "parameters": PARAMETERS},
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded", fetched["error"]
        assert fetched["request"]["url"] == "https://api.minimaxi.com/v2/video_generation"
        assert fetched["request"]["body"]["resolution"] == "768P"
        assert fetched["extractions"]["submit"]["task_id"] == "t-1"

    def test_requires_a_definition_or_a_model_ref(self, client: TestClient, trial_runs: TrialRunManager):
        resp = _post(client, "trial-runs", {"parameters": PARAMETERS, "credentials": INLINE_CREDENTIALS})

        assert resp.status_code == 400

    def test_a_model_ref_to_an_unknown_provider_is_not_found(self, client: TestClient, trial_runs: TrialRunManager):
        resp = _post(
            client,
            "trial-runs",
            {"model_ref": {"provider_id": "custom-999", "model_id": "video-x"}, "parameters": PARAMETERS},
        )

        assert resp.status_code == 404

    def test_a_model_ref_to_an_unknown_model_is_not_found(
        self, client: TestClient, trial_runs: TrialRunManager, stored_provider
    ):
        resp = _post(
            client,
            "trial-runs",
            {
                "model_ref": {"provider_id": stored_provider["provider_id"], "model_id": "no-such-model"},
                "parameters": PARAMETERS,
            },
        )

        assert resp.status_code == 404

    def test_mixed_credential_sources_are_rejected(self, client: TestClient, stored_provider):
        """provider_id 与内联字段并存时不静默取库里那份——付费目标必须是调用方明确选的。"""
        resp = _post(
            client,
            "preview-request",
            {
                "definition": custom_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": {"provider_id": stored_provider["provider_id"], "api_key": "sk-inline"},
            },
        )

        assert resp.status_code == 400

    def test_a_model_ref_run_records_the_referenced_model(
        self, client: TestClient, trial_runs: TrialRunManager, stored_model_row: dict[str, Any]
    ):
        """parameters.model 与 model_ref 不一致时以模型行为准：结果体记录的就是实际执行、记账的那个。"""
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            created = _post(
                client,
                "trial-runs",
                {
                    "model_ref": {
                        "provider_id": stored_model_row["provider_id"],
                        "model_id": stored_model_row["model_id"],
                    },
                    "parameters": {**PARAMETERS, "model": "some-other-model"},
                },
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded", fetched["error"]
        assert fetched["request"]["body"]["model"] == stored_model_row["model_id"]

    def test_supplying_both_definition_and_model_ref_is_rejected(
        self, client: TestClient, trial_runs: TrialRunManager, stored_model_row: dict[str, Any]
    ):
        """两种目标形态并存时不静默取其一——付费请求不能打到调用方没选中的目标上。"""
        resp = _post(
            client,
            "trial-runs",
            {
                "definition": custom_endpoint_definition(),
                "credentials": INLINE_CREDENTIALS,
                "model_ref": {
                    "provider_id": stored_model_row["provider_id"],
                    "model_id": stored_model_row["model_id"],
                },
                "parameters": PARAMETERS,
            },
        )

        assert resp.status_code == 400

    def test_a_model_ref_to_a_disabled_model_is_rejected(
        self, client: TestClient, trial_runs: TrialRunManager, stored_disabled_model_row: dict[str, Any]
    ):
        """只查存在不够：禁用行会让装配层回退默认模型，付费测试打到并计费给另一个模型。"""
        resp = _post(
            client,
            "trial-runs",
            {
                "model_ref": {
                    "provider_id": stored_disabled_model_row["provider_id"],
                    "model_id": stored_disabled_model_row["model_id"],
                },
                "parameters": PARAMETERS,
            },
        )

        assert resp.status_code == 400

    def test_a_model_ref_without_a_provider_base_url_is_rejected(
        self, client: TestClient, trial_runs: TrialRunManager, stored_model_row_without_base_url: dict[str, Any]
    ):
        """装配层缺 base_url 只抛一句不可翻译的中文，且落在脱离请求的后台任务里；请求线程先拒。"""
        resp = _post(
            client,
            "trial-runs",
            {
                "model_ref": {
                    "provider_id": stored_model_row_without_base_url["provider_id"],
                    "model_id": stored_model_row_without_base_url["model_id"],
                },
                "parameters": PARAMETERS,
            },
        )

        assert resp.status_code == 400
        assert "base_url" in resp.json()["detail"]

    def test_stored_provider_credentials_missing_the_required_api_key_are_rejected(
        self, client: TestClient, trial_runs: TrialRunManager, stored_provider_without_api_key: dict[str, Any]
    ):
        """provider_id 读出的空 api_key 与内联缺字段同判：请求线程上 400，不进后台任务。"""
        resp = _post(
            client,
            "trial-runs",
            {
                "definition": custom_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": {"provider_id": stored_provider_without_api_key["provider_id"]},
            },
        )

        assert resp.status_code == 400

    def test_a_model_ref_to_a_provider_without_an_api_key_is_rejected(
        self, client: TestClient, trial_runs: TrialRunManager, stored_model_row_without_api_key: dict[str, Any]
    ):
        """定义的 auth 节非空而供应商没存 api_key：放行会带着空鉴权头付费打一个注定被拒的调用。"""
        resp = _post(
            client,
            "trial-runs",
            {
                "model_ref": {
                    "provider_id": stored_model_row_without_api_key["provider_id"],
                    "model_id": stored_model_row_without_api_key["model_id"],
                },
                "parameters": PARAMETERS,
            },
        )

        assert resp.status_code == 400

    def test_a_builtin_model_ref_to_a_non_video_model_is_rejected(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        """内置供应商的文本档若放行，会被派发到视频端点，付费打给另一个模型。"""
        resp = _post(
            client,
            "trial-runs",
            {"model_ref": {"provider_id": "minimax", "model_id": "MiniMax-M3"}, "parameters": PARAMETERS},
        )

        assert resp.status_code == 400

    def test_a_builtin_model_ref_to_an_unregistered_model_is_not_found(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        """未登记的 model 会让装配层落到该供应商的默认视频模型，同样是付费打给另一个模型。"""
        resp = _post(
            client,
            "trial-runs",
            {"model_ref": {"provider_id": "minimax", "model_id": "no-such-model"}, "parameters": PARAMETERS},
        )

        assert resp.status_code == 404

    def test_a_builtin_model_ref_without_credentials_is_rejected(self, client: TestClient, trial_runs: TrialRunManager):
        """装配层缺凭证时抛的是 backend 自己写的中文句子，且落在后台任务里；请求线程先拒。"""
        resp = _post(
            client,
            "trial-runs",
            {"model_ref": {"provider_id": "minimax", "model_id": "MiniMax-H3"}, "parameters": PARAMETERS},
        )

        assert resp.status_code == 400

    def test_an_unknown_run_is_not_found(self, client: TestClient, trial_runs: TrialRunManager):
        assert client.get("/api/v1/custom-endpoints/trial-runs/nope").status_code == 404
        assert client.post("/api/v1/custom-endpoints/trial-runs/nope/cancel").status_code == 404

    def test_a_model_ref_runs_the_stored_row_to_a_terminal_state(
        self, client: TestClient, trial_runs: TrialRunManager, stored_model_row: dict[str, Any]
    ):
        """模型行这条入口装的是生产那道构造缝装出来的 backend，不是另一个只在测试里存在的对象。"""
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_run(router)
            created = _post(
                client,
                "trial-runs",
                {
                    "model_ref": {
                        "provider_id": stored_model_row["provider_id"],
                        "model_id": stored_model_row["model_id"],
                    },
                    "parameters": PARAMETERS,
                },
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded", fetched["error"]
        assert fetched["video_url"] == "https://relay.test/files/job-42.mp4"
        assert (fetched["provider"], fetched["model"]) == (
            stored_model_row["provider_id"],
            stored_model_row["model_id"],
        )
        assert fetched["request"]["url"] == "https://relay.test/v1/video/create"
        assert fetched["extractions"]["submit"]["task_id"] == "job-42"

    def test_a_model_ref_run_sends_and_records_the_overridden_path(
        self, client: TestClient, trial_runs: TrialRunManager, stored_model_row_with_submit_override: dict[str, Any]
    ):
        row = stored_model_row_with_submit_override
        with capture_http() as router, bounded_poll_clock():
            submit = router.post("https://relay.test/v2/create").mock(
                return_value=httpx2.Response(200, json={"task_id": "job-42"})
            )
            _mock_successful_run(router)
            created = _post(
                client,
                "trial-runs",
                {
                    "model_ref": {"provider_id": row["provider_id"], "model_id": row["model_id"]},
                    "parameters": PARAMETERS,
                },
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded", fetched["error"]
        assert submit.call_count == 1
        assert fetched["request"]["url"] == "https://relay.test/v2/create"


@pytest.fixture
async def stored_model_row(file_db_engine) -> dict[str, Any]:
    """一条挂着自定义调用端点的视频模型行，供 ``model_ref`` 用例引用。"""
    return await _store_model_row(file_db_engine)


@pytest.fixture
async def stored_model_row_with_submit_override(file_db_engine) -> dict[str, Any]:
    """同 ``stored_model_row``，提交请求的路径被覆盖为 ``/v2/create``。"""
    return await _store_model_row(file_db_engine, path_overrides={"submit": "/v2/create"})


async def _store_model_row(file_db_engine, *, path_overrides: dict[str, str] | None = None) -> dict[str, Any]:
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        endpoint = await CustomEndpointRepository(session).create(
            definition=custom_endpoint_definition(),
            kind="declarative",
            schema_version="1.0.0",
            media_type="video",
            display_name="示例端点",
        )
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.test",
            api_key="sk-secret-key-1234",
            models=[
                {
                    "model_id": "video-x",
                    "display_name": "video-x",
                    "endpoint": make_endpoint_key(endpoint.id),
                    "is_enabled": True,
                    "is_default": True,
                    "path_overrides": path_overrides,
                }
            ],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id), "model_id": "video-x"}


@pytest.fixture
async def stored_minimax_config(file_db_engine) -> None:
    """内置 minimax 的凭证配置，供内置直连 ``model_ref`` 用例引用。"""
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        await ConfigService(session).set_provider_config("minimax", "api_key", "sk-minimax-key-0001")
        await session.commit()


@pytest.fixture
async def stored_provider_without_api_key(file_db_engine) -> dict[str, Any]:
    """一条没存 api_key 的供应商行，供「凭证读库缺字段」用例引用。"""
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.test",
            api_key="",
            models=[],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id)}


@pytest.fixture
async def stored_model_row_without_api_key(file_db_engine) -> dict[str, Any]:
    """同样的模型行，但供应商没存 api_key——定义的 auth 节非空，空凭证发不出合法请求。"""
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        endpoint = await CustomEndpointRepository(session).create(
            definition=custom_endpoint_definition(),
            kind="declarative",
            schema_version="1.0.0",
            media_type="video",
            display_name="示例端点",
        )
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.test",
            api_key="",
            models=[
                {
                    "model_id": "video-x",
                    "display_name": "video-x",
                    "endpoint": make_endpoint_key(endpoint.id),
                    "is_enabled": True,
                    "is_default": True,
                }
            ],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id), "model_id": "video-x"}


@pytest.fixture
async def stored_builtin_endpoint_model_row(file_db_engine) -> dict[str, Any]:
    """挂内置声明式端点（newapi-video）的模型行：定义随版发布，不落 custom_endpoint 表。"""
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.test",
            api_key="sk-secret-key-1234",
            models=[
                {
                    "model_id": "video-nv",
                    "display_name": "video-nv",
                    "endpoint": "newapi-video",
                    "is_enabled": True,
                    "is_default": True,
                }
            ],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id), "model_id": "video-nv"}


@pytest.fixture
async def stored_model_row_without_base_url(file_db_engine) -> dict[str, Any]:
    """同样的模型行，但供应商没填接口地址——声明式端点的提交 URL 需要它。"""
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        endpoint = await CustomEndpointRepository(session).create(
            definition=custom_endpoint_definition(),
            kind="declarative",
            schema_version="1.0.0",
            media_type="video",
            display_name="示例端点",
        )
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="",
            api_key="sk-secret-key-1234",
            models=[
                {
                    "model_id": "video-x",
                    "display_name": "video-x",
                    "endpoint": make_endpoint_key(endpoint.id),
                    "is_enabled": True,
                    "is_default": True,
                }
            ],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id), "model_id": "video-x"}


@pytest.fixture
async def stored_disabled_model_row(file_db_engine) -> dict[str, Any]:
    """一条已禁用的视频模型行，供拒绝用例引用。"""
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        endpoint = await CustomEndpointRepository(session).create(
            definition=custom_endpoint_definition(),
            kind="declarative",
            schema_version="1.0.0",
            media_type="video",
            display_name="示例端点",
        )
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://relay.test",
            api_key="sk-secret-key-1234",
            models=[
                {
                    "model_id": "video-x",
                    "display_name": "video-x",
                    "endpoint": make_endpoint_key(endpoint.id),
                    "is_enabled": False,
                    "is_default": False,
                }
            ],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id), "model_id": "video-x"}


class TestComfyuiEndpoints:
    """ComfyUI 端点在三个入口上的分派：预览有、测试连接有、验证响应结构化不支持。"""

    def test_checking_a_response_is_refused_as_unsupported(self, client: TestClient):
        resp = _post(
            client,
            "check-response",
            {"definition": comfyui_endpoint_definition(), "stage": "poll", "response_body": {}},
        )

        assert resp.status_code == 400
        assert "comfyui" in resp.json()["detail"]

    def test_previewing_returns_the_prompt_body_and_the_conversions(self, client: TestClient):
        resp = _post(
            client,
            "preview-request",
            {
                "definition": comfyui_endpoint_definition(),
                "parameters": {**PARAMETERS, "resolution": "720p"},
                "credentials": COMFYUI_CREDENTIALS,
            },
        )

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["submit"]["url"] == "https://comfy.test/prompt"
        assert body["submit"]["body"]["prompt"]["6"]["inputs"]["text"] == "纸船顺流而下"
        assert body["conversions"]["width"] == 720
        assert body["result"] is None

    def test_previewing_a_declarative_endpoint_has_nothing_to_convert(self, client: TestClient):
        resp = _post(
            client,
            "preview-request",
            {
                "definition": custom_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": INLINE_CREDENTIALS,
            },
        )

        assert resp.json()["conversions"] is None

    def test_an_empty_api_key_is_enough_to_preview(self, client: TestClient):
        """ComfyUI 原生无鉴权：``auth`` 节缺席的定义不该被拦在「请先填 API Key」上。"""
        resp = _post(
            client,
            "preview-request",
            {
                "definition": comfyui_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": COMFYUI_CREDENTIALS,
            },
        )

        assert resp.status_code == 200, resp.text
        assert resp.json()["submit"]["headers"] == {}

    def test_a_workflow_that_cannot_be_edited_down_is_refused_with_its_failure_text(self, client: TestClient):
        """改图的级联触到产物节点：这不是定义有错，而是这份定义配上这组素材渲染不出请求。"""
        definition = comfyui_endpoint_definition()
        workflow = definition["workflow"]
        workflow["20"] = {"class_type": "LoadImage", "inputs": {"image": "a.png"}}
        workflow["21"] = {"class_type": "LoadImage", "inputs": {"image": "b.png"}}
        workflow["23"] = {"class_type": "LoadImage", "inputs": {"image": "c.png"}}
        workflow["22"] = {"class_type": "ImageBatch", "inputs": {"image1": ["21", 0], "image2": ["23", 0]}}
        workflow["30"] = {
            "class_type": "WanVaceToVideo",
            "inputs": {"positive": ["6", 0], "reference_image": ["20", 0]},
        }
        workflow["3"]["inputs"]["latent_image"] = ["30", 0]
        workflow["9"]["inputs"]["images"] = ["22", 0]
        definition["bindings"]["reference_images"] = [
            {
                "node": "20",
                "input": "image",
                "class_type": "LoadImage",
                "consumer": {"node": "30", "input": "reference_image", "class_type": "WanVaceToVideo"},
            },
            {
                "node": "21",
                "input": "image",
                "class_type": "LoadImage",
                "consumer": {"node": "22", "input": "image1", "class_type": "ImageBatch"},
            },
            {
                "node": "23",
                "input": "image",
                "class_type": "LoadImage",
                "consumer": {"node": "22", "input": "image2", "class_type": "ImageBatch"},
            },
        ]

        resp = client.post(
            "/api/v1/custom-endpoints/preview-request",
            data={
                "payload": json.dumps(
                    {"definition": definition, "parameters": PARAMETERS, "credentials": COMFYUI_CREDENTIALS}
                )
            },
            files={"reference_images": ("ref.png", b"x" * 16, "image/png")},
        )

        assert resp.status_code == 400
        assert "无法改图" in resp.json()["detail"]

    def test_a_trial_run_reports_the_prompt_id_stages_and_artifact(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_comfyui_run(router)
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": comfyui_endpoint_definition(),
                    "parameters": PARAMETERS,
                    "credentials": COMFYUI_CREDENTIALS,
                },
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded", fetched["error"]
        assert fetched["error_code"] is None
        assert fetched["error_action"] is None
        assert fetched["provider_job_id"] == "p-1"
        assert fetched["stages"] == {"submit": "done", "poll": "done", "result": "done", "artifact": "done"}
        assert fetched["request"] is None
        assert fetched["extractions"] == {}
        artifact = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}/artifact")
        assert artifact.content == MP4_BYTES
        assert artifact.headers["content-type"] == "video/mp4"

    def test_the_queue_shows_a_readable_name_for_a_trial_run(self, client: TestClient, trial_runs: TrialRunManager):
        """用户在自己手动跑的 ComfyUI 队列里要认得出哪一笔是刚点的「测试连接」。"""
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_comfyui_run(router)
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": comfyui_endpoint_definition(),
                    "parameters": PARAMETERS,
                    "credentials": COMFYUI_CREDENTIALS,
                },
            )
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)
            submitted = json.loads(
                next(call.request for call in router.calls if call.request.url.path == "/prompt").content
            )

        assert submitted["client_id"].startswith("arcreel-endpoint-test-")

    def test_a_refused_workflow_comes_back_as_a_localised_failure_code(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        with capture_http() as router, bounded_poll_clock():
            router.post("https://comfy.test/prompt").mock(
                return_value=httpx2.Response(
                    400,
                    json={"node_errors": {"3": {"class_type": "KSampler", "errors": [{"message": "value too large"}]}}},
                )
            )
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": comfyui_endpoint_definition(),
                    "parameters": PARAMETERS,
                    "credentials": COMFYUI_CREDENTIALS,
                },
            )
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "failed"
        assert "KSampler: value too large" in fetched["error"]
        assert fetched["error_code"] == "comfyui_node_errors"
        assert fetched["error_action"] == "configure_provider"
        assert fetched["provider_job_id"] is None
        assert fetched["stages"]["submit"] == "done"

    def test_a_lost_job_points_at_retrying_rather_than_at_the_provider_settings(
        self, client: TestClient, trial_runs: TrialRunManager
    ):
        """一时的失败与配置错误在卡上要说不同的话，动作由失败码本身决定。"""
        with capture_http() as router, bounded_poll_clock():
            router.post("https://comfy.test/prompt").mock(return_value=httpx2.Response(200, json={"prompt_id": "p-1"}))
            router.get("https://comfy.test/queue").mock(
                return_value=httpx2.Response(200, json={"queue_running": [], "queue_pending": []})
            )
            router.get("https://comfy.test/history/p-1").mock(return_value=httpx2.Response(200, json={}))
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": comfyui_endpoint_definition(),
                    "parameters": PARAMETERS,
                    "credentials": COMFYUI_CREDENTIALS,
                },
            )
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "failed"
        assert fetched["error_code"] == "comfyui_job_lost"
        assert fetched["error_action"] == "retry"

    def test_a_trial_run_needs_the_service_address(self, client: TestClient, trial_runs: TrialRunManager):
        """ComfyUI 的路由全在服务地址根下，定义里一个绝对地址都不写。"""
        resp = _post(
            client,
            "trial-runs",
            {
                "definition": comfyui_endpoint_definition(),
                "parameters": PARAMETERS,
                "credentials": {"base_url": "", "api_key": ""},
            },
        )

        assert resp.status_code == 400

    def test_giving_up_stops_the_remote_job(self, client: TestClient, trial_runs: TrialRunManager):
        """远端还在跑就还占着用户的显卡，而这一笔的产物已经没人要了。"""
        assert client.portal is not None
        with capture_http() as router:
            polling = _mock_comfyui_run_stuck_in_polling(router)
            job_cancel = router.post("https://comfy.test/api/jobs/p-1/cancel").mock(
                return_value=httpx2.Response(200, json={})
            )
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": comfyui_endpoint_definition(),
                    "parameters": PARAMETERS,
                    "credentials": COMFYUI_CREDENTIALS,
                },
            )
            run_id = created.json()["id"]
            client.portal.call(polling.wait)

            assert client.post(f"/api/v1/custom-endpoints/trial-runs/{run_id}/cancel").status_code == 204

        assert job_cancel.called

    def test_an_image_endpoint_can_still_be_previewed(self, client: TestClient):
        """预览请求与媒体类型无关：跑不了测试连接的端点，照样要看得见它会发出什么。"""
        resp = _post(
            client,
            "preview-request",
            {
                "definition": _comfyui_image_definition(),
                "parameters": PARAMETERS,
                "credentials": COMFYUI_CREDENTIALS,
            },
        )

        assert resp.status_code == 200, resp.text
        assert resp.json()["submit"]["url"] == "https://comfy.test/prompt"

    def test_an_image_endpoint_runs_a_trial_run_and_serves_the_image(
        self, client: TestClient, trial_runs: TrialRunManager, file_db_engine
    ):
        """图像端点跑的是同一条测试连接：四段状态点齐备，产物按图的 MIME 下发。"""
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_comfyui_image_run(router)
            created = _post(
                client,
                "trial-runs",
                {
                    "definition": _comfyui_image_definition(),
                    "parameters": PARAMETERS,
                    "credentials": COMFYUI_CREDENTIALS,
                },
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded", fetched["error"]
        assert fetched["media_type"] == "image"
        assert fetched["stages"] == {"submit": "done", "poll": "done", "result": "done", "artifact": "done"}
        assert fetched["duration_seconds"] is None
        artifact = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}/artifact")
        assert artifact.content == PNG_BYTES
        assert artifact.headers["content-type"] == "image/png"
        assert client.portal is not None
        row = client.portal.call(_only_api_call, async_sessionmaker(file_db_engine, expire_on_commit=False))
        assert (row.call_type, row.duration_seconds, row.generate_audio) == ("image", None, False)

    def test_an_image_model_row_with_a_reference_image_passes_the_capability_gate(
        self, client: TestClient, trial_runs: TrialRunManager, stored_comfyui_image_model_row: dict[str, Any]
    ):
        """模型行这条入口跑的是图像那道能力闸：带参考图的图生图端点不能被视频闸判成不支持参考图。"""
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_comfyui_image_run(router)
            router.post("https://comfy.test/upload/image").mock(
                return_value=httpx2.Response(200, json={"name": "ref.png", "subfolder": "arcreel"})
            )
            created = client.post(
                "/api/v1/custom-endpoints/trial-runs",
                data={
                    "payload": json.dumps(
                        {
                            "model_ref": {
                                "provider_id": stored_comfyui_image_model_row["provider_id"],
                                "model_id": stored_comfyui_image_model_row["model_id"],
                            },
                            "parameters": PARAMETERS,
                        }
                    )
                },
                files={"reference_images": ("ref.png", image_bytes(), "image/png")},
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "succeeded", fetched["error"]
        assert fetched["media_type"] == "image"

    def test_an_image_model_row_without_its_required_reference_image_is_rejected_in_words(
        self, client: TestClient, trial_runs: TrialRunManager, stored_comfyui_image_model_row: dict[str, Any]
    ):
        """图生图端点收不到参考图时按图像那道闸拒绝，文案是本地化后的能力拒因、不是一串失败码。"""
        with capture_http() as router, bounded_poll_clock():
            _mock_successful_comfyui_image_run(router)
            created = _post(
                client,
                "trial-runs",
                {
                    "model_ref": {
                        "provider_id": stored_comfyui_image_model_row["provider_id"],
                        "model_id": stored_comfyui_image_model_row["model_id"],
                    },
                    "parameters": PARAMETERS,
                },
            )
            assert created.status_code == 201, created.text
            run_id = created.json()["id"]
            _drain(client, trial_runs, run_id)

        fetched = client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()
        assert fetched["status"] == "failed"
        assert fetched["error_code"] == "image_capability_missing_t2i"
        assert "不支持文生图" in fetched["error"]
        assert router.calls.call_count == 0


@pytest.fixture
async def stored_comfyui_image_model_row(file_db_engine) -> dict[str, Any]:
    """一条挂着 ComfyUI 图生图端点的图像模型行，供图像 ``model_ref`` 用例引用。"""
    definition = _comfyui_image_definition()
    definition["workflow"]["20"] = {"class_type": "LoadImage", "inputs": {"image": "draft.png"}}
    definition["bindings"]["reference_images"] = [{"node": "20", "input": "image", "class_type": "LoadImage"}]
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        endpoint = await CustomEndpointRepository(session).create(
            definition=definition,
            kind="comfyui",
            schema_version="1.0.0",
            media_type="image",
            display_name="示例图像 workflow",
        )
        provider = await CustomProviderRepository(session).create_provider(
            display_name="本地 ComfyUI",
            discovery_format="openai",
            base_url="https://comfy.test",
            api_key="sk-secret-key-1234",
            models=[
                {
                    "model_id": "flux-workflow",
                    "display_name": "flux-workflow",
                    "endpoint": make_endpoint_key(endpoint.id),
                    "is_enabled": True,
                    "is_default": True,
                }
            ],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id), "model_id": "flux-workflow"}


@pytest.fixture
async def stored_gemini_image_model_row(file_db_factory) -> dict[str, str]:
    async with file_db_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="Gemini relay",
            discovery_format="openai",
            base_url="https://relay.test",
            api_key="trial-key",
            models=[
                {
                    "model_id": "gemini-3.1-flash-image",
                    "display_name": "Gemini Flash Image",
                    "endpoint": "gemini-image",
                    "is_enabled": True,
                    "is_default": True,
                    "path_overrides": {"generate": "/gemini/trial"},
                }
            ],
        )
        await session.commit()
        return {"provider_id": make_provider_id(provider.id), "model_id": "gemini-3.1-flash-image"}


def test_gemini_trial_run_sends_a_gif_reference_as_png(
    client: TestClient, trial_runs: TrialRunManager, stored_gemini_image_model_row: dict[str, str]
):
    with capture_http() as router:
        image = {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(PNG_BYTES).decode()}}
        submitted = router.post("https://relay.test/gemini/trial").mock(
            return_value=httpx2.Response(200, json={"candidates": [{"content": {"parts": [image]}}]})
        )
        created = client.post(
            "/api/v1/custom-endpoints/trial-runs",
            data={"payload": json.dumps({"model_ref": stored_gemini_image_model_row, "parameters": PARAMETERS})},
            files={"reference_images": ("ref.gif", image_bytes(127, fmt="GIF"), "image/gif")},
        )
        assert created.status_code == 201, created.text
        run_id = created.json()["id"]
        _drain(client, trial_runs, run_id)

    parts = request_json(only_request(submitted))["contents"][0]["parts"]
    reference = parts[0]["inlineData"]
    assert reference["mime_type"] == "image/png"
    with Image.open(BytesIO(base64.b64decode(reference["data"]))) as sent:
        assert sent.format == "PNG"
        assert sent.convert("RGB").getpixel((0, 0)) == (127, 0, 0)
    assert client.get(f"/api/v1/custom-endpoints/trial-runs/{run_id}").json()["status"] == "succeeded"


@pytest.fixture
async def stored_provider(file_db_engine) -> dict[str, Any]:
    """一条自定义供应商行，供「凭证读库」用例引用。"""
    session_factory = async_sessionmaker(file_db_engine, expire_on_commit=False)
    async with session_factory() as session:
        provider = await CustomProviderRepository(session).create_provider(
            display_name="中转站",
            discovery_format="openai",
            base_url="https://api.example.com",
            api_key="sk-stored-key-9876",
            models=[],
        )
        await session.commit()
        return {"id": provider.id, "provider_id": make_provider_id(provider.id)}


async def _only_api_call(session_factory: async_sessionmaker) -> ApiCall:
    """这次 run 记下的那唯一一行账本记录。"""
    async with session_factory() as session:
        rows = (await session.execute(select(ApiCall))).scalars().all()
    assert len(rows) == 1
    return rows[0]


def _drain(client: TestClient, trial_runs: TrialRunManager, run_id: str) -> None:
    """等后台 run 走到终态。

    ``TestClient`` 把应用跑在另一个线程的事件循环上；经它的 portal 在那个循环里
    ``await manager.wait()``，按事件同步而不是按挂钟轮询。
    """
    assert client.portal is not None
    run = client.portal.call(trial_runs.wait, run_id)
    assert run is not None
    assert run.status.value in ("succeeded", "failed")
