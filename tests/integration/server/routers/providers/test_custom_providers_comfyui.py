"""自定义供应商管理 API 在 ``discovery_format = comfyui`` 下的行为。

与 ``test_custom_providers_api.py`` 同一个被测对象、同一套 app / client 装配，按行为域分文件：
该协议特有的连通性检查、模型发现「不适用」、端点挂接双向校验与能力覆盖关闭集中在这里。
"""

from collections.abc import Generator
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient

from lib.db.models.custom_provider import CustomProvider
from lib.db.repositories.custom_endpoint_repo import CustomEndpointRepository
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from tests.factories import comfyui_endpoint_definition, custom_endpoint_definition
from tests.http_capture import capture_http, only_request

_COMFY_URL = "http://comfy.test:8188"
_SYSTEM_STATS = f"{_COMFY_URL}/system_stats"


@pytest.fixture
def comfyui_client(custom_providers_app) -> Generator[TestClient]:
    with TestClient(custom_providers_app) as c:
        yield c


async def _store_endpoint(session_factory, definition: dict[str, Any]) -> str:
    """把一份定义落库并返回它的端点键。镜像列取自定义本身，与保存路由同源。"""
    async with session_factory() as session:
        row = await CustomEndpointRepository(session).create(
            definition=definition,
            kind=str(definition["kind"]),
            schema_version=str(definition["schema_version"]),
            media_type=str(definition.get("media_type", "video")),
            display_name=str(definition["meta"]["name"]),
        )
        await session.commit()
        return f"ce-{row.id}"


async def _stored_provider(session_factory, provider_id: int) -> CustomProvider:
    async with session_factory() as session:
        provider = await CustomProviderRepository(session).get_provider(provider_id)
        assert provider is not None
        return provider


def _create_provider(client: TestClient, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "display_name": "我的 ComfyUI",
        "discovery_format": "comfyui",
        "base_url": _COMFY_URL,
        "api_key": "",
        "models": [],
    }
    body.update(overrides)
    resp = client.post("/api/v1/custom-providers", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _model(endpoint: str, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"model_id": "wan-t2v", "display_name": "Wan T2V", "endpoint": endpoint}
    row.update(overrides)
    return row


class TestComfyuiProviderCreation:
    async def test_an_empty_api_key_is_accepted(self, comfyui_client: TestClient, custom_providers_app_session_factory):
        """ComfyUI 本体零鉴权，凭据模板在端点定义里：供应商行的 api_key 留空须能保存。"""
        provider = _create_provider(comfyui_client)
        assert provider["discovery_format"] == "comfyui"
        stored = await _stored_provider(custom_providers_app_session_factory, provider["id"])
        assert stored.api_key == ""
        assert stored.base_url == _COMFY_URL

    def test_an_unknown_protocol_is_refused_at_the_request_boundary(self, comfyui_client: TestClient):
        """协议名录是封闭的：新增取值只能由 DiscoveryFormatLiteral 放行。"""
        resp = comfyui_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "x",
                "discovery_format": "comfy",
                "base_url": _COMFY_URL,
                "api_key": "",
                "models": [],
            },
        )
        assert resp.status_code == 422

    async def test_a_comfyui_endpoint_reaches_the_endpoint_catalog(
        self, comfyui_client, custom_providers_app_session_factory
    ):
        """ComfyUI 端点在端点目录里：媒体类型与能力位都读定义，能力由节点绑定推导。"""
        key = await _store_endpoint(custom_providers_app_session_factory, comfyui_endpoint_definition())
        catalog = comfyui_client.get("/api/v1/custom-providers/endpoints").json()["endpoints"]
        entry = next(e for e in catalog if e["key"] == key)
        assert entry["kind"] == "comfyui"
        assert entry["media_type"] == "video"
        assert entry["source"] == "custom"
        assert entry["display_name"] == "示例 ComfyUI 端点"
        assert entry["request_method"] == "POST"
        assert entry["request_path_template"] == "/prompt"
        assert entry["end_image_capable"] is False

    async def test_an_image_comfyui_endpoint_carries_its_own_media_type(
        self, comfyui_client, custom_providers_app_session_factory
    ):
        """一份 workflow 产图还是产视频由定义自己说了算，端点键推不出来。"""
        definition = comfyui_endpoint_definition(media_type="image")
        key = await _store_endpoint(custom_providers_app_session_factory, definition)
        catalog = comfyui_client.get("/api/v1/custom-providers/endpoints").json()["endpoints"]
        entry = next(e for e in catalog if e["key"] == key)
        assert entry["media_type"] == "image"
        assert entry["image_capabilities"] == ["text_to_image"]


def _stats_response(version: str | None = "0.3.60") -> httpx2.Response:
    system: dict[str, Any] = {"os": "posix", "python_version": "3.12.0"}
    if version is not None:
        system["comfyui_version"] = version
    return httpx2.Response(200, json={"system": system, "devices": []})


class TestComfyuiConnectivityCheck:
    def test_a_non_empty_api_key_is_sent_as_a_bare_bearer_token(self, comfyui_client: TestClient):
        with capture_http() as router:
            route = router.get(_SYSTEM_STATS).mock(return_value=_stats_response())
            resp = comfyui_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "comfyui", "base_url": _COMFY_URL, "api_key": "proxy-token"},
            )
        assert resp.status_code == 200
        assert only_request(route).headers["authorization"] == "Bearer proxy-token"

    def test_an_empty_api_key_sends_no_credentials_at_all(self, comfyui_client: TestClient):
        """留空不该退化成 ``Bearer ``：反向代理会把空凭证当作一次失败的鉴权而非匿名请求。"""
        with capture_http() as router:
            route = router.get(_SYSTEM_STATS).mock(return_value=_stats_response())
            resp = comfyui_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "comfyui", "base_url": _COMFY_URL, "api_key": ""},
            )
        assert resp.status_code == 200
        assert "authorization" not in only_request(route).headers

    def test_the_reported_version_comes_back_in_the_message(self, comfyui_client: TestClient):
        with capture_http() as router:
            router.get(_SYSTEM_STATS).mock(return_value=_stats_response("0.3.60"))
            body = comfyui_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "comfyui", "base_url": _COMFY_URL, "api_key": ""},
            ).json()
        assert body["success"] is True
        assert "0.3.60" in body["message"]

    def test_a_missing_version_still_counts_as_reachable(self, comfyui_client: TestClient):
        """老版本与部分代理不回这一字段；据此判失败会把能用的部署拦在外面。"""
        with capture_http() as router:
            router.get(_SYSTEM_STATS).mock(return_value=_stats_response(version=None))
            body = comfyui_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "comfyui", "base_url": _COMFY_URL, "api_key": ""},
            ).json()
        assert body["success"] is True
        assert body["message"]

    def test_an_unreachable_service_comes_back_as_a_readable_failure(self, comfyui_client: TestClient):
        """软失败回 200 + success=False + 结构化错误码，与另外两条协议同形，界面直接展示原因。"""
        with capture_http() as router:
            router.get(_SYSTEM_STATS).mock(side_effect=httpx2.ConnectError("connection refused"))
            resp = comfyui_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "comfyui", "base_url": _COMFY_URL, "api_key": ""},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert body["operation"] == "system_stats"
        assert body["error_code"] == "network_error"
        assert body["message"]

    def test_an_error_status_comes_back_as_a_readable_failure(self, comfyui_client: TestClient):
        with capture_http() as router:
            router.get(_SYSTEM_STATS).mock(return_value=httpx2.Response(401, json={"error": "unauthorized"}))
            body = comfyui_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "comfyui", "base_url": _COMFY_URL, "api_key": "wrong"},
            ).json()
        assert body["success"] is False
        assert body["operation"] == "system_stats"
        assert body["error_code"] == "auth_failed"
        assert body["message"]

    def test_the_stored_credential_entry_probes_the_same_way(self, comfyui_client: TestClient):
        """已存储凭证入口与明文入口共用同一条探针，不该各打各的路径。"""
        provider = _create_provider(comfyui_client)
        with capture_http() as router:
            route = router.get(_SYSTEM_STATS).mock(return_value=_stats_response())
            body = comfyui_client.post(f"/api/v1/custom-providers/{provider['id']}/test").json()
        assert body["success"] is True
        assert "authorization" not in only_request(route).headers


class TestComfyuiProbeDestination:
    """探针与产物下载共用同一道出站目的地校验。"""

    @pytest.mark.parametrize(
        "base_url",
        [
            "http://169.254.169.254",
            "http://[fd00:ec2::254]",
            "http://100.100.100.200",
            "http://192.0.0.192",
        ],
    )
    def test_a_metadata_destination_is_refused_before_the_request_leaves(
        self, comfyui_client: TestClient, base_url: str
    ):
        with capture_http() as router:
            route = router.get(f"{base_url}/system_stats").mock(return_value=_stats_response())
            body = comfyui_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "comfyui", "base_url": base_url, "api_key": ""},
            ).json()
        assert route.call_count == 0
        assert body["success"] is False
        assert body["operation"] == "system_stats"
        assert body["error_code"] == "invalid_endpoint"
        assert body["message"]

    @pytest.mark.parametrize("base_url", ["http://127.0.0.1:8188", "http://192.168.24.7:8188"])
    def test_loopback_and_private_addresses_stay_reachable(self, comfyui_client: TestClient, base_url: str):
        """自建 ComfyUI 合法地跑在环回与私网上，这道校验不许把它们一并拦掉。"""
        with capture_http() as router:
            route = router.get(f"{base_url}/system_stats").mock(return_value=_stats_response())
            body = comfyui_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "comfyui", "base_url": base_url, "api_key": ""},
            ).json()
        assert route.call_count == 1
        assert body["success"] is True

    def test_oversized_system_stats_response_is_rejected_without_unbounded_buffering(self, comfyui_client: TestClient):
        class _OversizedStream(httpx2.AsyncByteStream):
            def __init__(self) -> None:
                self.chunks_yielded = 0

            async def __aiter__(self):
                for _ in range(32):
                    self.chunks_yielded += 1
                    yield b"x" * (128 * 1024)

        stream = _OversizedStream()
        with capture_http() as router:
            router.get(_SYSTEM_STATS).mock(return_value=httpx2.Response(200, stream=stream))
            body = comfyui_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "comfyui", "base_url": _COMFY_URL, "api_key": ""},
            ).json()

        assert body["success"] is False
        assert body["operation"] == "system_stats"
        assert body["error_code"] == "invalid_endpoint"
        assert stream.chunks_yielded < 32

    def test_non_2xx_redirect_system_stats_response_is_rejected(self, comfyui_client: TestClient):
        with capture_http() as router:
            router.get(_SYSTEM_STATS).mock(
                return_value=httpx2.Response(302, headers={"Location": "https://login.example.com"}, json={})
            )
            body = comfyui_client.post(
                "/api/v1/custom-providers/test",
                json={"discovery_format": "comfyui", "base_url": _COMFY_URL, "api_key": ""},
            ).json()

        assert body["success"] is False
        assert body["operation"] == "system_stats"


class TestComfyuiDiscovery:
    def test_discovery_reports_not_applicable_rather_than_an_empty_list(self, comfyui_client: TestClient):
        """空列表会被读成「一个都没发现」，界面据此提示检查凭证——那是另一回事。"""
        resp = comfyui_client.post(
            "/api/v1/custom-providers/discover",
            json={"discovery_format": "comfyui", "base_url": _COMFY_URL, "api_key": ""},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["not_applicable"] is True
        assert body["models"] == []
        assert body["reason"]

    def test_duplicate_by_id_discovery_route_is_removed(self, comfyui_client: TestClient):
        provider = _create_provider(comfyui_client)
        resp = comfyui_client.post(f"/api/v1/custom-providers/{provider['id']}/discover")
        assert resp.status_code == 404

    def test_other_protocols_keep_reporting_applicable(self, comfyui_client: TestClient):
        """「不适用」只属于 comfyui；别的协议一次失败的发现仍须是失败，不是不适用。"""
        with capture_http() as router:
            router.get(url__regex=r".*/models.*").mock(return_value=httpx2.Response(200, json={"data": []}))
            body = comfyui_client.post(
                "/api/v1/custom-providers/discover",
                json={"discovery_format": "openai", "base_url": "https://api.example.com/v1", "api_key": "sk-x"},
            ).json()
        assert body["not_applicable"] is False


class TestComfyuiEndpointAttachment:
    async def test_a_comfyui_endpoint_cannot_hang_on_another_protocol(
        self, comfyui_client, custom_providers_app_session_factory
    ):
        key = await _store_endpoint(custom_providers_app_session_factory, comfyui_endpoint_definition())
        resp = comfyui_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "OpenAI 中转",
                "discovery_format": "openai",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-x",
                "models": [_model(key)],
            },
        )
        assert resp.status_code == 422
        assert key in resp.json()["detail"]

    async def test_a_comfyui_provider_cannot_hang_a_declarative_endpoint(
        self, comfyui_client, custom_providers_app_session_factory
    ):
        key = await _store_endpoint(custom_providers_app_session_factory, custom_endpoint_definition())
        resp = comfyui_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "我的 ComfyUI",
                "discovery_format": "comfyui",
                "base_url": _COMFY_URL,
                "api_key": "",
                "models": [_model(key)],
            },
        )
        assert resp.status_code == 422
        assert key in resp.json()["detail"]

    async def test_a_comfyui_provider_cannot_hang_a_builtin_endpoint(self, comfyui_client: TestClient):
        """内置端点的 kind 是 ``python``，同样不是 ComfyUI 端点。"""
        resp = comfyui_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "我的 ComfyUI",
                "discovery_format": "comfyui",
                "base_url": _COMFY_URL,
                "api_key": "",
                "models": [_model("openai-chat")],
            },
        )
        assert resp.status_code == 422

    async def test_a_matching_pair_is_accepted(self, comfyui_client, custom_providers_app_session_factory):
        key = await _store_endpoint(custom_providers_app_session_factory, comfyui_endpoint_definition())
        provider = _create_provider(comfyui_client, models=[_model(key)])
        assert provider["models"][0]["endpoint"] == key

    async def test_other_protocols_keep_their_free_attachment(
        self, comfyui_client, custom_providers_app_session_factory
    ):
        """约束只在 comfyui 上生效：声明式端点挂 openai 供应商照旧。"""
        key = await _store_endpoint(custom_providers_app_session_factory, custom_endpoint_definition())
        resp = comfyui_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "OpenAI 中转",
                "discovery_format": "openai",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-x",
                "models": [_model(key)],
            },
        )
        assert resp.status_code == 201

    async def test_the_full_update_path_checks_the_pair_too(self, comfyui_client, custom_providers_app_session_factory):
        """协议读库里那一行而非请求体（PUT 不接受改协议），换端点同样要重判。"""
        comfyui_key = await _store_endpoint(custom_providers_app_session_factory, comfyui_endpoint_definition())
        declarative_key = await _store_endpoint(custom_providers_app_session_factory, custom_endpoint_definition())
        provider = _create_provider(comfyui_client, models=[_model(comfyui_key)])
        resp = comfyui_client.put(
            f"/api/v1/custom-providers/{provider['id']}",
            json={
                "display_name": "我的 ComfyUI",
                "base_url": _COMFY_URL,
                "models": [_model(declarative_key)],
                "image_max_workers": None,
                "video_max_workers": None,
                "audio_max_workers": None,
            },
        )
        assert resp.status_code == 422
        kept = comfyui_client.get(f"/api/v1/custom-providers/{provider['id']}").json()
        assert [m["endpoint"] for m in kept["models"]] == [comfyui_key]


class TestComfyuiCapabilityOverrides:
    @pytest.mark.parametrize("override", [{"last_frame": True}, {"last_frame": False}])
    async def test_writing_an_override_is_refused_for_the_protocol_reason(
        self, comfyui_client, custom_providers_app_session_factory, override: dict[str, Any]
    ):
        """拒因必须是「该协议不支持覆盖」。

        ComfyUI 端点的能力位全空，``last_frame=True`` 同样过不了通用的尾帧校验；协议判定若排在
        后面，用户读到的是「endpoint 不支持尾帧」，会去找一个开得起尾帧的 ComfyUI 端点——而该协
        议根本没有覆盖这回事。两种取值都断言，顺序一旦回退就红。
        """
        key = await _store_endpoint(custom_providers_app_session_factory, comfyui_endpoint_definition())
        resp = comfyui_client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "我的 ComfyUI",
                "discovery_format": "comfyui",
                "base_url": _COMFY_URL,
                "api_key": "",
                "models": [_model(key, capability_overrides=override)],
            },
        )
        assert resp.status_code == 422
        detail = resp.json()["detail"]
        assert "wan-t2v" in detail
        assert "节点绑定" in detail

    async def test_the_full_update_path_refuses_it_for_the_same_reason(
        self, comfyui_client, custom_providers_app_session_factory
    ):
        """整表保存与建档走同一条判定顺序，不该只有建档路径给得出专用文案。"""
        key = await _store_endpoint(custom_providers_app_session_factory, comfyui_endpoint_definition())
        provider = _create_provider(comfyui_client, models=[_model(key)])
        resp = comfyui_client.put(
            f"/api/v1/custom-providers/{provider['id']}",
            json={
                "display_name": "我的 ComfyUI",
                "base_url": _COMFY_URL,
                "models": [_model(key, capability_overrides={"last_frame": True})],
                "image_max_workers": None,
                "video_max_workers": None,
                "audio_max_workers": None,
            },
        )
        assert resp.status_code == 422
        assert "节点绑定" in resp.json()["detail"]

    async def test_a_stored_override_is_ignored_on_read(self, comfyui_client, custom_providers_app_session_factory):
        """写入侧拦不住手工改库；回显侧一并忽略，界面才不会显示一条执行层不认的覆盖。"""
        key = await _store_endpoint(custom_providers_app_session_factory, comfyui_endpoint_definition())
        provider = _create_provider(comfyui_client, models=[_model(key)])
        async with custom_providers_app_session_factory() as session:
            from lib.db.repositories.custom_provider_repo import CustomProviderRepository

            rows = await CustomProviderRepository(session).list_models(provider["id"])
            rows[0].capability_overrides = {"last_frame": True}
            await session.commit()
        read_back = comfyui_client.get(f"/api/v1/custom-providers/{provider['id']}").json()
        assert read_back["models"][0]["capability_overrides"] is None


def _comfyui_spec(definition: dict[str, Any]):
    from lib.custom_provider.endpoints import comfyui_endpoint_spec

    return comfyui_endpoint_spec("ce-7", definition)


def _with_frames(**frames_extra: Any) -> dict[str, Any]:
    """一份帧数可驱动的定义：``length`` 字面 81、``fps`` 只读绑定读出 16 → 原生 5 秒。"""
    definition = comfyui_endpoint_definition()
    definition["workflow"]["5"]["inputs"]["length"] = 81
    definition["bindings"]["frames"] = [
        {"node": "5", "input": "length", "class_type": "EmptyLatentImage", **frames_extra}
    ]
    return definition


def _stored_durations(model, definition: dict[str, Any]) -> object:
    overrides = model.to_db_dict(_comfyui_spec(definition))["capability_overrides"]
    return None if overrides is None else overrides.get("durations")


class TestComfyuiSupportedDurations:
    """时长档位默认由节点绑定决定，不走模型名启发式；用户增删过的档位存为 ``durations`` 覆盖
    （``docs/adr/0082``、``0104`` 的例外）。"""

    def test_without_an_edit_nothing_is_stored_and_the_name_heuristic_never_runs(self):
        """``my-wan-workflow`` 在启发式预设表里会得到 ``[4, 8]``，与这份 workflow 毫无关系。"""
        from lib.custom_provider.duration_presets import infer_supported_durations
        from server.routers.providers.custom_providers import ModelInput

        model = ModelInput(model_id="my-wan-workflow", display_name="m", endpoint="ce-7")

        assert infer_supported_durations("my-wan-workflow") == [4, 8]
        assert model.to_db_dict(_comfyui_spec(_with_frames()))["capability_overrides"] is None

    def test_a_user_edited_tier_is_kept_when_frames_are_drivable(self):
        from server.routers.providers.custom_providers import ModelInput

        model = ModelInput(
            model_id="m", display_name="m", endpoint="ce-7", capability_overrides={"durations": [3, 5, 8]}
        )

        assert _stored_durations(model, _with_frames()) == [3, 5, 8]

    def test_a_tier_equal_to_the_native_duration_is_not_stored(self):
        from server.routers.providers.custom_providers import ModelInput

        model = ModelInput(model_id="m", display_name="m", endpoint="ce-7", capability_overrides={"durations": [5]})

        assert model.to_db_dict(_comfyui_spec(_with_frames()))["capability_overrides"] is None

    def test_frames_unbound_drops_the_edit(self):
        """时长固定的 workflow 上用户改不动档位，传什么都不存。"""
        from server.routers.providers.custom_providers import ModelInput

        model = ModelInput(model_id="m", display_name="m", endpoint="ce-7", capability_overrides={"durations": [3, 5]})

        assert _stored_durations(model, comfyui_endpoint_definition()) is None

    def test_frames_bound_without_a_frame_rate_source_drops_it_too(self):
        from server.routers.providers.custom_providers import ModelInput

        definition = _with_frames()
        definition["bindings"].pop("fps")
        model = ModelInput(model_id="m", display_name="m", endpoint="ce-7", capability_overrides={"durations": [3, 5]})

        assert _stored_durations(model, definition) is None

    def test_a_manual_frame_rate_on_the_entry_makes_the_tier_editable_again(self):
        from server.routers.providers.custom_providers import ModelInput

        definition = _with_frames(fps=20)
        definition["bindings"].pop("fps")
        model = ModelInput(model_id="m", display_name="m", endpoint="ce-7", capability_overrides={"durations": [4, 8]})

        assert _stored_durations(model, definition) == [4, 8]


class TestComfyuiDurationsOverrideApi:
    """ComfyUI 视频模型行只开放 ``durations`` 一维覆盖；其余维度与图片端点仍按协议拒绝。"""

    @staticmethod
    def _create(client: TestClient, key: str, overrides: dict[str, Any]):
        return client.post(
            "/api/v1/custom-providers",
            json={
                "display_name": "我的 ComfyUI",
                "discovery_format": "comfyui",
                "base_url": _COMFY_URL,
                "api_key": "",
                "models": [_model(key, capability_overrides=overrides)],
            },
        )

    async def test_a_video_row_accepts_and_echoes_its_durations(
        self, comfyui_client, custom_providers_app_session_factory
    ):
        key = await _store_endpoint(custom_providers_app_session_factory, _with_frames())

        resp = self._create(comfyui_client, key, {"durations": [5, 10]})

        assert resp.status_code == 201, resp.text
        read_back = comfyui_client.get(f"/api/v1/custom-providers/{resp.json()['id']}").json()
        assert read_back["models"][0]["capability_overrides"] == {"durations": [5, 10]}

    async def test_durations_with_another_dimension_is_refused(
        self, comfyui_client, custom_providers_app_session_factory
    ):
        key = await _store_endpoint(custom_providers_app_session_factory, _with_frames())

        resp = self._create(comfyui_client, key, {"durations": [5, 10], "last_frame": True})

        assert resp.status_code == 422
        assert "节点绑定" in resp.json()["detail"]

    async def test_an_image_row_refuses_durations(self, comfyui_client, custom_providers_app_session_factory):
        key = await _store_endpoint(
            custom_providers_app_session_factory, comfyui_endpoint_definition(media_type="image")
        )

        resp = self._create(comfyui_client, key, {"durations": [5]})

        assert resp.status_code == 422

    async def test_invalid_durations_are_refused(self, comfyui_client, custom_providers_app_session_factory):
        key = await _store_endpoint(custom_providers_app_session_factory, _with_frames())

        resp = self._create(comfyui_client, key, {"durations": [0, 5]})

        assert resp.status_code == 422

    async def test_workflow_fixed_duration_rejects_duration_override(
        self, comfyui_client, custom_providers_app_session_factory
    ):
        key = await _store_endpoint(custom_providers_app_session_factory, comfyui_endpoint_definition())
        resp = self._create(comfyui_client, key, {"durations": [5]})
        assert resp.status_code == 422
        assert "durations" in resp.json()["detail"]

    async def test_switch_to_fixed_workflow_cleans_echoed_legacy_durations(
        self, comfyui_client, custom_providers_app_session_factory
    ):
        old = await _store_endpoint(custom_providers_app_session_factory, _with_frames())
        fixed = await _store_endpoint(custom_providers_app_session_factory, comfyui_endpoint_definition())
        pid = _create_provider(comfyui_client, models=[_model(old)])["id"]
        async with custom_providers_app_session_factory() as session:
            (row,) = await CustomProviderRepository(session).list_models(pid)
            row.capability_overrides = {"durations": [10, 5]}
            await session.commit()
        url = f"/api/v1/custom-providers/{pid}"
        provider = comfyui_client.get(url).json()
        (model,) = provider["models"]
        assert model["capability_overrides"] == {"durations": [5, 10]}
        model["endpoint"] = fixed
        saved = comfyui_client.put(url, json=provider)
        assert saved.status_code == 200, saved.text
        assert saved.json()["models"][0]["capability_overrides"] is None
