"""能力覆盖的 API 面与展示层同源。

覆盖三件事：配置 API 读写覆盖（含白名单外键剔除、4xx 与整体替换语义）、resolver 返回生效能力、
展示层与执行层出自同一个合成函数。API 侧沿用 test_custom_providers_api.py 的内存 SQLite +
TestClient 范式，同源侧沿用 test_custom_provider_loader.py 的真 repo 装载范式。
"""

from collections.abc import Generator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lib.custom_provider import make_provider_id
from lib.custom_provider.capabilities import synthesize_video_capabilities, two_sided_video_capabilities
from lib.db.repositories.custom_provider_repo import CustomProviderRepository
from lib.video_runtime.assembly import assemble_video
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import bind_session_factory, use_project_manager

VIDEO_ENDPOINT = "openai-video"
VIDEO_MODEL = "relay-sora"

LAST_FRAME_ENDPOINT = "ark-seedance-2"
LAST_FRAME_MODEL = "doubao-seedance-1-0-pro-fast-251015"


@pytest.fixture
def capability_client(custom_providers_app) -> Generator[TestClient]:
    with TestClient(custom_providers_app) as c:
        yield c


def _post_provider(capability_client: TestClient, models: list[dict]):
    return capability_client.post(
        "/api/v1/custom-providers",
        json={
            "display_name": "Relay",
            "discovery_format": "openai",
            "base_url": "https://relay.test/v1",
            "api_key": "sk-relay",
            "models": models,
        },
    )


def _create_provider(capability_client: TestClient, models: list[dict]) -> int:
    resp = _post_provider(capability_client, models)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _seed_provider_with_raw_models(custom_providers_app_session_factory, models: list[dict]) -> int:
    """绕过 API 直接落库：模拟手工改库产生的、界面无从产生的覆盖字典。"""
    async with custom_providers_app_session_factory() as db_session:
        repo = CustomProviderRepository(db_session)
        provider = await repo.create_provider(
            display_name="Relay",
            discovery_format="openai",
            base_url="https://relay.test/v1",
            api_key="sk-relay",
            models=models,
        )
        await db_session.commit()
        return provider.id


def _video_model(**overrides) -> dict:
    model = {
        "model_id": VIDEO_MODEL,
        "display_name": "Sora 2",
        "endpoint": VIDEO_ENDPOINT,
        "is_default": True,
        "is_enabled": True,
    }
    model.update(overrides)
    return model


class TestModelListExposesCapabilities:
    """models 列表同时给出系统判定与用户覆盖，设置页平凡合并即可展示。"""

    def test_video_model_reports_system_capabilities(self, capability_client: TestClient):
        pid = _create_provider(capability_client, [_video_model()])

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["system_capabilities"] == {
            "text_to_video": True,
            "first_frame": True,
            "last_frame": False,
            "max_reference_images": 1,
            "reference_audio_mode": "none",
            "max_reference_audio_count": 0,
            "max_reference_audio_total_seconds": None,
            "reference_audio_per_image": False,
            "max_prompt_chars": None,
            "first_frame_ratio_adaptive_only": False,
        }
        assert models[0]["capability_overrides"] is None

    def test_system_capabilities_matches_synthesis_source(self, capability_client: TestClient):
        """判定值不是 API 里另写一份，而是合成函数在覆盖之前的两侧求值结果（调用通道与模型条目）。"""
        pid = _create_provider(capability_client, [_video_model()])

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        expected = two_sided_video_capabilities(endpoint=VIDEO_ENDPOINT, model_id=VIDEO_MODEL)
        assert models[0]["system_capabilities"] == {
            "text_to_video": expected.text_to_video,
            "first_frame": expected.first_frame,
            "last_frame": expected.last_frame,
            "max_reference_images": expected.max_reference_images,
            "reference_audio_mode": expected.reference_audio_mode.value,
            "max_reference_audio_count": expected.max_reference_audio_count,
            "max_reference_audio_total_seconds": expected.max_reference_audio_total_seconds,
            "reference_audio_per_image": expected.reference_audio_per_image,
            "max_prompt_chars": expected.max_prompt_chars,
            "first_frame_ratio_adaptive_only": expected.first_frame_ratio_adaptive_only,
        }

    def test_non_video_model_has_no_system_capabilities(self, capability_client: TestClient):
        pid = _create_provider(
            capability_client,
            [{"model_id": "dall-e-3", "display_name": "D3", "endpoint": "openai-images", "is_enabled": True}],
        )

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["system_capabilities"] is None

    def test_overrides_round_trip_through_create(self, capability_client: TestClient):
        pid = _create_provider(
            capability_client,
            [
                _video_model(
                    capability_overrides={"last_frame": True}, endpoint=LAST_FRAME_ENDPOINT, model_id=LAST_FRAME_MODEL
                )
            ],
        )

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] == {"last_frame": True}
        assert models[0]["system_capabilities"]["last_frame"] is False

    async def test_stale_incompatible_override_filtered_from_response(
        self, capability_client: TestClient, custom_providers_app_session_factory
    ):
        """存量行 / 非 API 写入可能留下已不兼容的覆盖（如 openai-video 上的 last_frame=True，
        endpoint 不 end_image_capable）：写入侧挡不住这条已落库的数据，回显前须过滤，
        不能让界面呈现"覆盖已生效"而执行层其实静默忽略——原样回显还会让下次普通保存被
        写入校验拒为 422，堵住与该覆盖无关的编辑。"""
        pid = await _seed_provider_with_raw_models(
            custom_providers_app_session_factory,
            [
                {
                    "model_id": VIDEO_MODEL,
                    "display_name": "Sora 2",
                    "endpoint": VIDEO_ENDPOINT,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": {"last_frame": True},
                }
            ],
        )

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] is None

    async def test_stale_incoherent_audio_override_filtered_from_response(
        self, capability_client: TestClient, custom_providers_app_session_factory
    ):
        """存量行的 direct ⊕ 上限 0：两维各自合法，故过得了逐键过滤，但执行层会降级到 none。

        原样回显有两个后果，与 last_frame 那条同源：界面显示"直传音色已生效"而生成其实不带
        音色输入；客户端把它随一次与音频无关的编辑原样回传，会撞上写入侧的同一条不变式，
        把整次保存拒成 422。
        """
        pid = await _seed_provider_with_raw_models(
            custom_providers_app_session_factory,
            [
                {
                    "model_id": LAST_FRAME_MODEL,
                    "display_name": "Seedance",
                    "endpoint": LAST_FRAME_ENDPOINT,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": {"last_frame": True, "reference_audio_mode": "direct"},
                }
            ],
        )

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] == {"last_frame": True}

    async def test_corrupted_non_dict_override_does_not_500_response(
        self, capability_client: TestClient, custom_providers_app_session_factory
    ):
        """存量行 / 手工 SQL 可能让 JSON 列存了非字典值（字符串、列表等）：执行层的
        synthesize_video_capabilities 按容错设计忽略它，响应边界须同样容错，不能把原值
        直接塞进只接受 dict | None 的 ModelResponse 触发 Pydantic 校验错误，让整个列表/详情
        请求 500——用户也就无法进入设置页清理这条坏值。"""
        pid = await _seed_provider_with_raw_models(
            custom_providers_app_session_factory,
            [
                {
                    "model_id": VIDEO_MODEL,
                    "display_name": "Sora 2",
                    "endpoint": VIDEO_ENDPOINT,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": "last_frame",
                }
            ],
        )

        resp = capability_client.get(f"/api/v1/custom-providers/{pid}")
        assert resp.status_code == 200
        assert resp.json()["models"][0]["capability_overrides"] is None

    async def test_retired_endpoint_override_does_not_500_response(
        self, capability_client: TestClient, custom_providers_app_session_factory
    ):
        """endpoint 已从注册表下线（升级移除）时，get_endpoint_spec 会抛 ValueError；响应边界
        过滤 last_frame 覆盖时须容错这条查表失败，不能让存量脏配置把列表/详情请求也炸成 500。"""
        pid = await _seed_provider_with_raw_models(
            custom_providers_app_session_factory,
            [
                {
                    "model_id": "retired-model",
                    "display_name": "Retired",
                    "endpoint": "no-such-retired-endpoint",
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": {"last_frame": True},
                }
            ],
        )

        resp = capability_client.get(f"/api/v1/custom-providers/{pid}")
        assert resp.status_code == 200
        assert resp.json()["models"][0]["capability_overrides"] is None

    async def test_unallowlisted_key_dropped_from_response(
        self, capability_client: TestClient, custom_providers_app_session_factory
    ):
        """DB 遗留的白名单外键（如 reference_audio_per_image，语义合法但未开放给用户覆盖）不该在回显中
        原样带出：否则界面呈现"覆盖已生效"，而写入侧一保存这条键就会被剔除——GET 与 PUT
        的键集合必须一致，调用方不该额外知道"回显可能含脏键但写回会被剔除"这条隐藏知识。"""
        pid = await _seed_provider_with_raw_models(
            custom_providers_app_session_factory,
            [
                {
                    "model_id": VIDEO_MODEL,
                    "display_name": "Sora 2",
                    "endpoint": VIDEO_ENDPOINT,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": {"reference_audio_per_image": True},
                }
            ],
        )

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] is None

    async def test_allowlisted_key_kept_when_mixed_with_unallowlisted(
        self, capability_client: TestClient, custom_providers_app_session_factory
    ):
        """混合了白名单内外键的存量行：白名单内键（last_frame）回显不变，白名单外键
        （reference_audio_per_image）被剔除，回显集合与写入落库集合一致。"""
        pid = await _seed_provider_with_raw_models(
            custom_providers_app_session_factory,
            [
                {
                    "model_id": LAST_FRAME_MODEL,
                    "display_name": "Seedance",
                    "endpoint": LAST_FRAME_ENDPOINT,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": {"last_frame": True, "reference_audio_per_image": True},
                }
            ],
        )

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] == {"last_frame": True}


class TestSaveDropsUnlistedOverrides:
    """白名单外的键随保存被静默剔除——这是它们唯一的出口。

    这类键只能由手工改库产生：界面既不显示也没有入口能删，写入侧若为此报错，用户会被堵在一个
    自己无法处置的 422 上，连改显示名都保存不了。
    """

    def test_unknown_key_stripped_on_create(self, capability_client: TestClient):
        pid = _create_provider(capability_client, [_video_model(capability_overrides={"no_such_capability": True})])

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] is None

    def test_known_but_unallowlisted_key_stripped_on_create(self, capability_client: TestClient):
        """reference_audio_per_image 是合法 VideoCapabilities 字段，但它是请求构造的形态，不开放覆盖。"""
        pid = _create_provider(
            capability_client, [_video_model(capability_overrides={"reference_audio_per_image": True})]
        )

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] is None

    async def test_legacy_key_stripped_while_editing_last_frame(
        self, capability_client: TestClient, custom_providers_app_session_factory
    ):
        """含遗留键的行改动 last_frame 后保存成功（不报 422），落库覆盖字典只剩白名单内的键。"""
        pid = await _seed_provider_with_raw_models(
            custom_providers_app_session_factory,
            [
                {
                    "model_id": LAST_FRAME_MODEL,
                    "display_name": "Seedance",
                    "endpoint": LAST_FRAME_ENDPOINT,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": {"reference_audio_per_image": True},
                }
            ],
        )

        resp = capability_client.put(
            f"/api/v1/custom-providers/{pid}",
            json={
                "display_name": "Relay",
                "base_url": "https://relay.test/v1",
                "models": [
                    _video_model(
                        endpoint=LAST_FRAME_ENDPOINT,
                        model_id=LAST_FRAME_MODEL,
                        capability_overrides={"reference_audio_per_image": True, "last_frame": True},
                    )
                ],
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["models"][0]["capability_overrides"] == {"last_frame": True}

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] == {"last_frame": True}

    async def test_legacy_key_stripped_on_full_update(
        self, capability_client: TestClient, custom_providers_app_session_factory
    ):
        """同上，只改 display_name、不动覆盖时：历史脏值既不该挡住保存，也不该被原样写回去。"""
        pid = await _seed_provider_with_raw_models(
            custom_providers_app_session_factory,
            [
                {
                    "model_id": VIDEO_MODEL,
                    "display_name": "Sora 2",
                    "endpoint": VIDEO_ENDPOINT,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": {"reference_audio_per_image": True},
                }
            ],
        )

        resp = capability_client.put(
            f"/api/v1/custom-providers/{pid}",
            json={
                "display_name": "Relay Renamed",
                "base_url": "https://relay.test/v1",
                "models": [_video_model(capability_overrides={"reference_audio_per_image": True})],
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["display_name"] == "Relay Renamed"
        assert resp.json()["models"][0]["capability_overrides"] is None

    def test_patch_endpoint_absent_from_openapi(self, custom_providers_app):
        """单模型覆盖 PATCH 端点已删除：按 (provider_id, model_id, endpoint) 定位够不着新建
        provider / 新增模型行 / 改过 model_id 的行，覆盖编辑统一走表单的整表保存。"""
        paths = custom_providers_app.openapi()["paths"]
        assert not [path for path in paths if "capability-overrides" in path]


class TestSaveValidatesOpenOverrides:
    """白名单内的键仍按 endpoint 与值类型从严校验，报错用户能在界面上处置。"""

    @pytest.mark.parametrize("bad_value", ["true", 1, 0, None, [], {}])
    def test_wrong_value_type_rejected_on_create(self, capability_client: TestClient, bad_value):
        resp = _post_provider(capability_client, [_video_model(capability_overrides={"last_frame": bad_value})])
        assert resp.status_code == 422

    def test_last_frame_rejected_on_endpoint_without_end_image_support(self, capability_client: TestClient):
        """openai-video 的 delegate 不下传 end_image：开启覆盖只会让 UI 宣称支持、执行层仍静默丢帧。"""
        resp = _post_provider(capability_client, [_video_model(capability_overrides={"last_frame": True})])
        assert resp.status_code == 422
        assert "last_frame" in resp.json()["detail"]

    def test_reference_audio_direct_rejected_on_endpoint_without_audio_support(self, capability_client: TestClient):
        """openai-video 的 delegate 不下传 reference_audio_files：开启覆盖只会让 UI 宣称支持
        音色输入，执行层照旧生成随机音色的视频。"""
        resp = _post_provider(
            capability_client, [_video_model(capability_overrides={"reference_audio_mode": "direct"})]
        )
        assert resp.status_code == 422
        assert "reference_audio_mode" in resp.json()["detail"]

    def test_unimplemented_reference_audio_dimension_is_locked(self, capability_client: TestClient):
        resp = _post_provider(capability_client, [_video_model(capability_overrides={"reference_audio_mode": "none"})])
        assert resp.status_code == 422

    def test_reference_audio_direct_accepted_on_audio_capable_endpoint(self, capability_client: TestClient):
        resp = _post_provider(
            capability_client,
            [
                _video_model(
                    endpoint=LAST_FRAME_ENDPOINT,
                    model_id=LAST_FRAME_MODEL,
                    capability_overrides={"reference_audio_mode": "direct", "max_reference_audio_count": 2},
                )
            ],
        )
        assert resp.status_code == 201

    def test_reference_audio_direct_accepted_on_vidu_q4(self, capability_client: TestClient):
        """Vidu Q4 参考生视频把参考音频写进 sounds：保存直接参考音频覆盖应当成功。"""
        resp = _post_provider(
            capability_client,
            [
                _video_model(
                    endpoint="vidu-video-q4",
                    model_id="viduq4-preview",
                    capability_overrides={"reference_audio_mode": "direct", "max_reference_audio_count": 3},
                )
            ],
        )
        assert resp.status_code == 201

    def test_reference_audio_direct_rejected_on_vidu_endpoint_without_sounds(self, capability_client: TestClient):
        """同族的 Vidu Q3 Turbo 不收参考音频：开放只给真正下发 sounds 的端点，不按供应商族整体开放。"""
        resp = _post_provider(
            capability_client,
            [
                _video_model(
                    endpoint="vidu-video-q3-turbo",
                    model_id="viduq3-turbo",
                    capability_overrides={"reference_audio_mode": "direct", "max_reference_audio_count": 3},
                )
            ],
        )
        assert resp.status_code == 422
        assert "reference_audio_mode" in resp.json()["detail"]

    def test_direct_without_positive_count_rejected(self, capability_client: TestClient):
        """合并后不变式：宣称支持音色输入却限 0 段的组合在写入侧就拒。

        放行则执行期只能静默降级，用户拿到的是「最多支持 0 段」这种无从遵循的提示。
        该 endpoint 的系统判定上限为 0，只覆盖模式即凑出该组合。
        """
        resp = _post_provider(
            capability_client,
            [
                _video_model(
                    endpoint=LAST_FRAME_ENDPOINT,
                    model_id=LAST_FRAME_MODEL,
                    capability_overrides={"reference_audio_mode": "direct"},
                )
            ],
        )
        assert resp.status_code == 422
        assert "max_reference_audio_count" in resp.json()["detail"]

    @pytest.mark.parametrize("bad_value", ["DIRECT", "native", True, 1, None])
    def test_invalid_reference_audio_mode_rejected(self, capability_client: TestClient, bad_value):
        """枚举值两侧同判定：写入侧拒的与合成层忽略的必须是同一集合，否则「界面允许、执行反悔」。"""
        resp = _post_provider(
            capability_client,
            [
                _video_model(
                    endpoint=LAST_FRAME_ENDPOINT,
                    model_id=LAST_FRAME_MODEL,
                    capability_overrides={"reference_audio_mode": bad_value},
                )
            ],
        )
        assert resp.status_code == 422

    @pytest.mark.parametrize("bad_value", [[], {}, {"mode": "always_on"}, 1, None])
    def test_unhashable_or_non_string_legacy_audio_mode_rejected(self, capability_client: TestClient, bad_value):
        """旧音轨键收到列表/对象等非字符串值时返回结构化 422，不在集合成员检查中抛 TypeError 导致 500。"""
        resp = _post_provider(
            capability_client,
            [
                _video_model(
                    endpoint=LAST_FRAME_ENDPOINT,
                    model_id=LAST_FRAME_MODEL,
                    capability_overrides={"audio_track": bad_value},
                )
            ],
        )
        assert resp.status_code == 422
        assert "has_audio_track" in resp.json()["detail"]

    def test_non_video_endpoint_rejected(self, capability_client: TestClient):
        resp = _post_provider(
            capability_client,
            [
                {
                    "model_id": "dall-e-3",
                    "display_name": "D3",
                    "endpoint": "openai-images",
                    "is_enabled": True,
                    "capability_overrides": {"last_frame": True},
                }
            ],
        )
        assert resp.status_code == 422

    def test_rejected_save_leaves_stored_overrides_intact(self, capability_client: TestClient):
        pid = _create_provider(
            capability_client,
            [
                _video_model(
                    capability_overrides={"last_frame": True},
                    endpoint=LAST_FRAME_ENDPOINT,
                    model_id=LAST_FRAME_MODEL,
                )
            ],
        )

        resp = capability_client.put(
            f"/api/v1/custom-providers/{pid}",
            json={
                "display_name": "Relay",
                "base_url": "https://relay.test/v1",
                "models": [
                    _video_model(
                        endpoint=LAST_FRAME_ENDPOINT,
                        model_id=LAST_FRAME_MODEL,
                        capability_overrides={"last_frame": "yes"},
                    )
                ],
            },
        )
        assert resp.status_code == 422

        models = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] == {"last_frame": True}


class TestModelFactOverrides:
    """模型事实维度（docs/adr/0104）：按端点媒体类型开放，值整维替换，回显与写入键集合一致。"""

    def test_dimensions_of_each_media_type_round_trip(self, capability_client: TestClient):
        video = {
            "durations": [5, 10],
            "resolutions": ["720p", "1080p"],
            "duration_constraints": {"by_resolution": {"1080p": [5]}},
            "max_reference_images": 1,
            "has_audio_track": False,
        }
        text = {
            "image_input": False,
            "structured_output": True,
            "max_output_tokens": 4096,
            "reasoning_efforts": ["off", "low", "high"],
        }
        image = {"text_to_image": False}
        pid = _create_provider(
            capability_client,
            [
                _video_model(capability_overrides=video),
                {
                    "model_id": "relay-llm",
                    "display_name": "LLM",
                    "endpoint": "openai-chat",
                    "is_enabled": True,
                    "capability_overrides": text,
                },
                {
                    "model_id": "relay-image",
                    "display_name": "Image",
                    "endpoint": "openai-images",
                    "is_enabled": True,
                    "capability_overrides": image,
                },
            ],
        )

        models = {m["model_id"]: m for m in capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]}
        assert models[VIDEO_MODEL]["capability_overrides"] == video
        assert models["relay-llm"]["capability_overrides"] == text
        assert models["relay-image"]["capability_overrides"] == image

    @pytest.mark.parametrize(
        ("model", "capability"),
        [
            ({"endpoint": "openai-chat", "capability_overrides": {"last_frame": False}}, "last_frame"),
            ({"endpoint": "openai-chat", "capability_overrides": {"durations": [5]}}, "durations"),
            ({"endpoint": "openai-images", "capability_overrides": {"image_input": True}}, "image_input"),
            ({"endpoint": "openai-video", "capability_overrides": {"text_to_image": True}}, "text_to_image"),
        ],
    )
    def test_dimension_of_another_media_type_rejected(self, capability_client: TestClient, model, capability):
        resp = _post_provider(capability_client, [{"model_id": "m", "display_name": "M", "is_enabled": True, **model}])
        assert resp.status_code == 422
        assert capability in resp.json()["detail"]

    @pytest.mark.parametrize(
        "overrides",
        [
            {"durations": []},
            {"durations": [0, 5]},
            {"resolutions": "720p"},
            {"duration_constraints": {"by_resolution": {"1080p": []}}},
        ],
    )
    def test_malformed_video_fact_rejected(self, capability_client: TestClient, overrides):
        resp = _post_provider(capability_client, [_video_model(capability_overrides=overrides)])
        assert resp.status_code == 422

    def test_image_capability_the_endpoint_does_not_implement_rejected(self, capability_client: TestClient):
        """openai-images-generations 只实现文生图：图生图覆盖为开启也打不开，写入侧拒绝。"""
        model = {"model_id": "m", "display_name": "M", "endpoint": "openai-images-generations", "is_enabled": True}
        resp = _post_provider(capability_client, [{**model, "capability_overrides": {"image_to_image": True}}])
        assert resp.status_code == 422
        assert "image_to_image" in resp.json()["detail"]

        resp = _post_provider(capability_client, [{**model, "capability_overrides": {"text_to_image": False}}])
        assert resp.status_code == 201

    def test_text_reasoning_efforts_respects_endpoint_protocol_boundary(self, capability_client: TestClient):
        """文本推理强度覆盖须落在端点协议硬边界内，支持显式空集，且跨端点切换时自动丢弃原端点的不兼容遗留覆盖。"""
        base_model = {
            "model_id": "gemini-custom",
            "display_name": "G",
            "endpoint": "gemini-generate",
            "is_enabled": True,
        }
        rejected = _post_provider(
            capability_client, [{**base_model, "capability_overrides": {"reasoning_efforts": ["xhigh", "low"]}}]
        )
        assert rejected.status_code == 422
        assert "reasoning_efforts" in rejected.json()["detail"]

        pid = _create_provider(
            capability_client,
            [
                {
                    "model_id": "switchable-llm",
                    "display_name": "LLM",
                    "endpoint": "openai-chat",
                    "is_enabled": True,
                    "capability_overrides": {"reasoning_efforts": ["off", "max"], "image_input": False},
                },
                {**base_model, "capability_overrides": {"reasoning_efforts": []}},
            ],
        )
        models = {m["model_id"]: m for m in capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]}
        assert models["gemini-custom"]["capability_overrides"] == {"reasoning_efforts": []}
        assert models["switchable-llm"]["capability_overrides"] == {
            "reasoning_efforts": ["off", "max"],
            "image_input": False,
        }

        switched = capability_client.put(
            f"/api/v1/custom-providers/{pid}",
            json={
                "display_name": "Relay",
                "base_url": "https://relay.test/v1",
                "models": [
                    {
                        "model_id": "switchable-llm",
                        "display_name": "LLM",
                        "endpoint": "gemini-generate",
                        "is_enabled": True,
                        "capability_overrides": {"reasoning_efforts": ["off", "max"], "image_input": False},
                    }
                ],
            },
        )
        assert switched.status_code == 200
        assert switched.json()["models"][0]["capability_overrides"] == {"image_input": False}


class TestFullUpdateOverrideSemantics:
    """保存模型列表是整体替换：覆盖必须随列表回传，否则被清空。"""

    def test_invalid_override_rejected_on_full_update(self, capability_client: TestClient):
        pid = _create_provider(capability_client, [_video_model()])

        resp = capability_client.put(
            f"/api/v1/custom-providers/{pid}",
            json={
                "display_name": "Relay",
                "base_url": "https://relay.test/v1",
                "models": [_video_model(capability_overrides={"last_frame": "yes"})],
            },
        )
        assert resp.status_code == 422

    def test_override_written_and_read_back_through_full_update(self, capability_client: TestClient):
        """设置页表单的覆盖编辑就走这条整表 PUT：从「跟随判定」改成「强制开」保存后，
        重新加载页面（GET）必须还能读回同一个覆盖，否则用户的选择保存了个寂寞。"""
        pid = _create_provider(
            capability_client,
            [_video_model(endpoint=LAST_FRAME_ENDPOINT, model_id=LAST_FRAME_MODEL)],
        )

        resp = capability_client.put(
            f"/api/v1/custom-providers/{pid}",
            json={
                "display_name": "Relay",
                "base_url": "https://relay.test/v1",
                "models": [
                    _video_model(
                        capability_overrides={"last_frame": True},
                        endpoint=LAST_FRAME_ENDPOINT,
                        model_id=LAST_FRAME_MODEL,
                    )
                ],
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["models"][0]["capability_overrides"] == {"last_frame": True}

        reloaded = capability_client.get(f"/api/v1/custom-providers/{pid}")
        assert reloaded.status_code == 200
        assert reloaded.json()["models"][0]["capability_overrides"] == {"last_frame": True}

    def test_override_cleared_to_null_through_full_update(self, capability_client: TestClient):
        """控件回到「跟随判定」时前端把该键从稀疏字典移除、字典空则整体收敛回 null。
        这条 PUT 必须真的把落库的覆盖清掉，生效值才会重新跟随系统判定。"""
        pid = _create_provider(
            capability_client,
            [
                _video_model(
                    capability_overrides={"last_frame": True},
                    endpoint=LAST_FRAME_ENDPOINT,
                    model_id=LAST_FRAME_MODEL,
                )
            ],
        )

        resp = capability_client.put(
            f"/api/v1/custom-providers/{pid}",
            json={
                "display_name": "Relay",
                "base_url": "https://relay.test/v1",
                "models": [
                    _video_model(
                        capability_overrides=None,
                        endpoint=LAST_FRAME_ENDPOINT,
                        model_id=LAST_FRAME_MODEL,
                    )
                ],
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["models"][0]["capability_overrides"] is None

        reloaded = capability_client.get(f"/api/v1/custom-providers/{pid}")
        assert reloaded.json()["models"][0]["capability_overrides"] is None

    async def test_endpoint_change_drops_incompatible_carried_override(
        self, capability_client: TestClient, custom_providers_app_session_factory
    ):
        pid = await _seed_provider_with_raw_models(
            custom_providers_app_session_factory,
            [
                {
                    "model_id": LAST_FRAME_MODEL,
                    "display_name": "Seedance",
                    "endpoint": LAST_FRAME_ENDPOINT,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": {"last_frame": True},
                }
            ],
        )

        resp = capability_client.put(
            f"/api/v1/custom-providers/{pid}",
            json={
                "display_name": "Relay",
                "base_url": "https://relay.test/v1",
                "models": [
                    _video_model(
                        model_id=LAST_FRAME_MODEL,
                        endpoint=VIDEO_ENDPOINT,
                        capability_overrides={"last_frame": True},
                    )
                ],
            },
        )
        assert resp.status_code == 200
        assert resp.json()["models"][0]["capability_overrides"] is None


class TestResolverReturnsEffectiveCapabilities:
    """/video-capabilities 走的 resolver 必须回生效能力，且与执行层同源。"""

    @staticmethod
    async def _seed(
        db_session: AsyncSession,
        *,
        overrides: object | None,
        endpoint: str = VIDEO_ENDPOINT,
        model_id: str = VIDEO_MODEL,
    ) -> str:
        repo = CustomProviderRepository(db_session)
        provider = await repo.create_provider(
            display_name="Relay",
            discovery_format="openai",
            base_url="https://relay.test/v1",
            api_key="sk-relay",
            models=[
                {
                    "model_id": model_id,
                    "display_name": "Sora 2",
                    "endpoint": endpoint,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": overrides,
                }
            ],
        )
        await db_session.commit()
        return make_provider_id(provider.id)

    @staticmethod
    async def _resolve(db_session: AsyncSession, provider_id: str, model_id: str = VIDEO_MODEL) -> dict:
        from lib.config.resolver import ConfigResolver
        from lib.video_runtime.resolution import VideoRuntime

        factory = async_sessionmaker(bind=db_session.bind, class_=AsyncSession, expire_on_commit=False)
        resolver = ConfigResolver(factory, _bound_session=db_session)
        target = await VideoRuntime(resolver).default({"video_backend": f"{provider_id}/{model_id}"})
        eff = target.snapshot.effective
        return {
            "first_frame": eff["first_frame"],
            "last_frame": eff["last_frame"],
            "max_reference_images": eff["max_reference_images"],
        }

    async def test_custom_model_without_overrides_follows_system(self, db_session: AsyncSession):
        pid = await self._seed(db_session, overrides=None)

        caps = await self._resolve(db_session, pid)
        system = two_sided_video_capabilities(endpoint=VIDEO_ENDPOINT, model_id=VIDEO_MODEL)
        assert caps["last_frame"] is system.last_frame
        assert caps["first_frame"] is system.first_frame
        assert caps["max_reference_images"] == system.max_reference_images

    async def test_override_changes_resolver_output(self, db_session: AsyncSession):
        """AC：对自定义模型写入覆盖后，该接口返回值随之变化。"""
        pid = await self._seed(
            db_session, overrides={"last_frame": True}, endpoint=LAST_FRAME_ENDPOINT, model_id=LAST_FRAME_MODEL
        )

        caps = await self._resolve(db_session, pid, model_id=LAST_FRAME_MODEL)
        assert two_sided_video_capabilities(endpoint=LAST_FRAME_ENDPOINT, model_id=LAST_FRAME_MODEL).last_frame is False
        assert caps["last_frame"] is True

    async def test_override_ignored_when_endpoint_lacks_end_image_support(self, db_session: AsyncSession):
        """openai-video 的 delegate 不下传 end_image：即便存量行/非 API 写入把 last_frame 写成 True，
        resolver 也须回退系统判定，而不是把「合成层宣称支持、执行层静默丢帧」的错误状态当作生效。"""
        pid = await self._seed(db_session, overrides={"last_frame": True})

        caps = await self._resolve(db_session, pid)
        assert caps["last_frame"] is False

    @patch.dict("lib.custom_provider.endpoints.SEEDANCE_BACKENDS", {"ark-seedance-2": MagicMock()})
    async def test_resolver_matches_execution_layer(self, db_session: AsyncSession):
        """展示层与执行层出自同一合成函数：逐字段比对 resolver 与装载出的 backend。"""
        pid = await self._seed(
            db_session, overrides={"last_frame": True}, endpoint=LAST_FRAME_ENDPOINT, model_id=LAST_FRAME_MODEL
        )

        caps = await self._resolve(db_session, pid, model_id=LAST_FRAME_MODEL)
        db_session.expunge_all()
        from lib.config.resolver import ConfigResolver
        from lib.video_runtime.resolution import VideoRuntime

        factory = async_sessionmaker(bind=db_session.bind, expire_on_commit=False)
        target = await VideoRuntime(ConfigResolver(factory)).default({"video_backend": f"{pid}/{LAST_FRAME_MODEL}"})
        backend = await assemble_video(target.spec)

        executed = backend.video_capabilities
        assert caps["first_frame"] is executed.first_frame
        assert caps["last_frame"] is executed.last_frame
        assert caps["max_reference_images"] == executed.max_reference_images
        expected = synthesize_video_capabilities(
            endpoint=LAST_FRAME_ENDPOINT, model_id=LAST_FRAME_MODEL, overrides={"last_frame": True}
        )
        assert executed == expected

    async def test_disabled_model_falls_back_to_default_model(self, db_session: AsyncSession):
        """请求的 model 被禁用时,与执行层同一条回退规则:改用该 provider 的默认启用 video
        model,而不是报错——否则 /video-capabilities 会 4xx,而实际生成请求会静默用默认模型
        成功,展示层与执行层因此漂移。"""
        repo = CustomProviderRepository(db_session)
        provider = await repo.create_provider(
            display_name="Relay",
            discovery_format="openai",
            base_url="https://relay.test/v1",
            api_key="sk-relay",
            models=[
                {
                    "model_id": "disabled-model",
                    "display_name": "Disabled",
                    "endpoint": VIDEO_ENDPOINT,
                    "is_enabled": False,
                    "is_default": False,
                    "capability_overrides": None,
                },
                {
                    "model_id": VIDEO_MODEL,
                    "display_name": "Sora 2",
                    "endpoint": VIDEO_ENDPOINT,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": None,
                },
            ],
        )
        await db_session.commit()
        pid = make_provider_id(provider.id)

        caps = await self._resolve(db_session, pid, model_id="disabled-model")
        system = two_sided_video_capabilities(endpoint=VIDEO_ENDPOINT, model_id=VIDEO_MODEL)
        assert caps["last_frame"] is system.last_frame
        assert caps["first_frame"] is system.first_frame

    async def test_media_type_mismatch_falls_back_to_default_model(self, db_session: AsyncSession):
        """请求的 model 仍启用,但它的 endpoint 不是 video 类型时,与执行层同样
        回退到该 provider 的默认启用 video model，避免展示层与执行层漂移。"""
        repo = CustomProviderRepository(db_session)
        provider = await repo.create_provider(
            display_name="Relay",
            discovery_format="openai",
            base_url="https://relay.test/v1",
            api_key="sk-relay",
            models=[
                {
                    "model_id": "repurposed-model",
                    "display_name": "Repurposed",
                    "endpoint": "openai-images",
                    "is_enabled": True,
                    "is_default": False,
                    "capability_overrides": None,
                },
                {
                    "model_id": VIDEO_MODEL,
                    "display_name": "Sora 2",
                    "endpoint": VIDEO_ENDPOINT,
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": None,
                },
            ],
        )
        await db_session.commit()
        pid = make_provider_id(provider.id)

        caps = await self._resolve(db_session, pid, model_id="repurposed-model")
        system = two_sided_video_capabilities(endpoint=VIDEO_ENDPOINT, model_id=VIDEO_MODEL)
        assert caps["last_frame"] is system.last_frame
        assert caps["first_frame"] is system.first_frame

    async def test_builtin_boolean_caps_come_from_backend(self, db_session: AsyncSession):
        """内置分支的布尔位来自 backend 纯函数，注册表不存第二份。"""
        from lib.backends.backend_assembly.specs import builtin_video_capabilities_for_model

        caps = await self._resolve(db_session, "grok", "grok-imagine-video")
        backend_caps = builtin_video_capabilities_for_model("grok", "grok-imagine-video")
        assert caps["first_frame"] is backend_caps.first_frame
        assert caps["last_frame"] is backend_caps.last_frame


class TestBuiltinBackendsDeclareCapabilityFunction:
    """每个能承载视频模型的内置 provider 都要能被纯函数问出布尔能力位。"""

    def test_every_builtin_video_provider_resolvable(self):
        from arcreel_market_core.video_backend_contract import VideoCapabilities
        from lib.backends.backend_assembly.specs import builtin_video_capabilities_for_model
        from lib.catalog import query as catalog
        from lib.config.registry import PROVIDER_REGISTRY

        for provider_id in PROVIDER_REGISTRY:
            video_models = [mid for mid, mi in catalog.list_models(provider_id).items() if mi.media_type == "video"]
            if not video_models:
                continue
            for model_id in video_models:
                caps = builtin_video_capabilities_for_model(provider_id, model_id)
                assert isinstance(caps, VideoCapabilities), f"{provider_id}/{model_id}"

    def test_unknown_backend_name_fails_loud(self):
        from lib.backends.video_backends.registry import video_capabilities_for_model

        with pytest.raises(ValueError, match="Unknown video backend"):
            video_capabilities_for_model("no-such-backend", "m")


class TestVideoCapabilitiesEndpoint:
    """GET /projects/{name}/video-capabilities 的响应形状与覆盖联动。

    其余同源测试打在 resolver 私有方法上，这里补住 HTTP 这一层：两个布尔位真的
    出现在接口响应里，且写入覆盖后接口返回值随之变化（不只是 resolver 内部变了）。
    """

    @staticmethod
    def _client(
        tmp_path: Path, monkeypatch, custom_providers_app_session_factory, provider_id: str, model_id: str = VIDEO_MODEL
    ) -> TestClient:
        import json

        from lib.project.project_manager import ProjectManager
        from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
        from server.routers.projects import projects as projects_mod

        project_dir = tmp_path / "projects" / "demo"
        project_dir.mkdir(parents=True, exist_ok=True)
        (project_dir / "project.json").write_text(
            json.dumps(
                {
                    "name": "demo",
                    "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
                    "video_backend": f"{provider_id}/{model_id}",
                }
            ),
            encoding="utf-8",
        )

        bind_session_factory(monkeypatch, custom_providers_app_session_factory)
        use_project_manager(monkeypatch, ProjectManager(tmp_path))

        app = FastAPI()
        app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="t", sub="t", role="admin")
        app.include_router(projects_mod.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
        register_error_handlers(app)
        return TestClient(app)

    async def test_endpoint_returns_effective_boolean_caps(
        self, tmp_path: Path, custom_providers_app_session_factory, monkeypatch
    ):
        async with custom_providers_app_session_factory() as db_session:
            pid = await TestResolverReturnsEffectiveCapabilities._seed(db_session, overrides=None)

        with self._client(tmp_path, monkeypatch, custom_providers_app_session_factory, pid) as capability_client:
            body = capability_client.get("/api/v1/projects/demo/video-capabilities").json()

        system = two_sided_video_capabilities(endpoint=VIDEO_ENDPOINT, model_id=VIDEO_MODEL)
        assert body["first_frame"] is system.first_frame
        assert body["last_frame"] is system.last_frame is False

    async def test_endpoint_follows_written_override(
        self, tmp_path: Path, custom_providers_app_session_factory, monkeypatch
    ):
        """AC：对自定义模型写入覆盖后，该接口返回值随之变化。"""
        async with custom_providers_app_session_factory() as db_session:
            pid = await TestResolverReturnsEffectiveCapabilities._seed(
                db_session, overrides={"last_frame": True}, endpoint=LAST_FRAME_ENDPOINT, model_id=LAST_FRAME_MODEL
            )

        with self._client(
            tmp_path, monkeypatch, custom_providers_app_session_factory, pid, model_id=LAST_FRAME_MODEL
        ) as capability_client:
            body = capability_client.get("/api/v1/projects/demo/video-capabilities").json()

        assert two_sided_video_capabilities(endpoint=LAST_FRAME_ENDPOINT, model_id=LAST_FRAME_MODEL).last_frame is False
        assert body["last_frame"] is True


def test_image_reference_limit_override_roundtrip(capability_client: TestClient):
    model = {
        "model_id": "grok-imagine-image",
        "display_name": "Image",
        "endpoint": "openai-images",
        "is_enabled": True,
        "capability_overrides": {"image_to_image": True, "max_reference_images": 8},
    }
    pid = _create_provider(capability_client, [model])
    url = f"/api/v1/custom-providers/{pid}"
    saved = capability_client.get(url).json()["models"][0]
    assert saved["capability_overrides"] == model["capability_overrides"]


@pytest.mark.parametrize(
    ("endpoint", "overrides", "expected"),
    [
        ("dashscope-video", None, "always_on"),
        ("minimax-hailuo-v1", None, "always_off"),
        ("newapi-video", None, "controllable"),
        ("newapi-video", {"audio_track": "always_off"}, "always_off"),
    ],
)
def test_custom_model_catalog_exposes_effective_audio_for_settings(capability_client, endpoint, overrides, expected):
    pid = _create_provider(capability_client, [_video_model(endpoint=endpoint, capability_overrides=overrides)])
    model = capability_client.get(f"/api/v1/custom-providers/{pid}").json()["models"][0]
    assert model["audio_track"] == expected
    assert model["reference_route_audio_track"] == expected
    assert model["voice_consistency"] == ("none" if expected == "always_off" else "soft")


async def test_legacy_silent_model_survives_full_replacement(capability_client, custom_providers_app_session_factory):
    pid = await _seed_provider_with_raw_models(
        custom_providers_app_session_factory,
        [_video_model(endpoint="newapi-video", capability_overrides={"audio_track": "always_off"})],
    )
    url = f"/api/v1/custom-providers/{pid}"
    model = capability_client.get(url).json()["models"][0]
    assert model["capability_overrides"] == {"has_audio_track": False}
    model["capability_overrides"]["max_prompt_chars"] = 500
    saved = capability_client.put(
        url, json={"models": [model], "display_name": "Relay", "base_url": "https://relay.test/v1"}
    )
    assert saved.status_code == 200, saved.text
    reopened = capability_client.get(url).json()["models"][0]
    assert reopened["capability_overrides"] == {"has_audio_track": False, "max_prompt_chars": 500}
    async with custom_providers_app_session_factory() as session:
        (row,) = await CustomProviderRepository(session).list_models(pid)
        assert row.capability_overrides == reopened["capability_overrides"]
        caps = synthesize_video_capabilities(
            endpoint=row.endpoint, model_id=row.model_id, overrides=row.capability_overrides
        )
        assert caps.audio_track_for_route("i2v").value == caps.audio_track_for_route("r2v").value == "always_off"


@pytest.mark.parametrize(
    ("endpoint", "overrides"),
    [
        ("dashscope-video", {"audio_track": "controllable"}),
        ("dashscope-video", {"audio_track": "always_off", "has_audio_track": True}),
        ("kling-video-audio", {"reference_route_has_audio_track": True}),
        ("openai-video", {"max_reference_images": 2}),
    ],
)
def test_batch_save_rejects_invalid_video_overrides_atomically(capability_client, endpoint, overrides):
    initial = _video_model(endpoint=endpoint, capability_overrides={"has_audio_track": True})
    pid = _create_provider(capability_client, [initial])
    url = f"/api/v1/custom-providers/{pid}"
    response = capability_client.put(
        url,
        json={
            "display_name": "Changed",
            "base_url": "https://relay.test/v1",
            "models": [{**initial, "capability_overrides": overrides}],
        },
    )
    assert response.status_code == 422
    saved = capability_client.get(url).json()
    assert saved["display_name"] == "Relay"
    assert saved["models"][0]["capability_overrides"] == {"has_audio_track": True}


async def test_endpoint_change_drops_carried_legacy_controllable_audio(
    capability_client, custom_providers_app_session_factory
):
    pid = await _seed_provider_with_raw_models(
        custom_providers_app_session_factory,
        [_video_model(endpoint="newapi-video", capability_overrides={"audio_track": "controllable", "durations": [5]})],
    )
    url = f"/api/v1/custom-providers/{pid}"
    saved = capability_client.put(
        url,
        json={
            "display_name": "Relay",
            "base_url": "https://relay.test/v1",
            "models": [
                _video_model(
                    endpoint="dashscope-video",
                    capability_overrides={"audio_track": "controllable", "durations": [5]},
                )
            ],
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["models"][0]["capability_overrides"] == {"durations": [5]}


def test_video_override_rejection_reports_specific_guidance(capability_client):
    incoherent = _post_provider(
        capability_client,
        [
            _video_model(
                endpoint="ark-seedance-2",
                model_id="doubao-seedance-2-0",
                capability_overrides={"reference_audio_mode": "direct", "max_reference_audio_count": 0},
            )
        ],
    )
    assert incoherent.status_code == 422
    assert "max_reference_audio_count" in incoherent.json()["detail"]
    assert "none" in incoherent.json()["detail"]

    invalid_type = _post_provider(
        capability_client,
        [_video_model(endpoint="dashscope-video", capability_overrides={"last_frame": "true"})],
    )
    assert invalid_type.status_code == 422
    assert "bool" in invalid_type.json()["detail"]
