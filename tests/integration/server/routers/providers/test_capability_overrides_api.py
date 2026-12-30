"""能力覆盖的 API 面与展示层同源。

覆盖三件事：配置 API 读写覆盖（含白名单外键剔除、4xx 与整体替换语义）、resolver 返回生效能力、
展示层与执行层出自同一个合成函数。API 侧沿用 test_custom_providers_api.py 的内存 SQLite +
TestClient 范式，同源侧沿用 test_custom_provider_loader.py 的真 repo 装载范式。
"""

import pytest
from fastapi.testclient import TestClient

from lib.custom_provider.capabilities import synthesize_video_capabilities
from lib.db.repositories.custom_provider_repo import CustomProviderRepository

VIDEO_ENDPOINT = "openai-video"
VIDEO_MODEL = "relay-sora"

LAST_FRAME_ENDPOINT = "ark-seedance-2"
LAST_FRAME_MODEL = "doubao-seedance-1-0-pro-fast-251015"


def _post_provider(provider_client: TestClient, models: list[dict]):
    return provider_client.post(
        "/api/v1/custom-providers",
        json={
            "display_name": "Relay",
            "discovery_format": "openai",
            "base_url": "https://relay.test/v1",
            "api_key": "sk-relay",
            "models": models,
        },
    )


def _create_provider(provider_client: TestClient, models: list[dict]) -> int:
    resp = _post_provider(provider_client, models)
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

    def test_overrides_round_trip_through_create(self, provider_client: TestClient):
        pid = _create_provider(
            provider_client,
            [
                _video_model(
                    capability_overrides={"last_frame": True}, endpoint=LAST_FRAME_ENDPOINT, model_id=LAST_FRAME_MODEL
                )
            ],
        )

        models = provider_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] == {"last_frame": True}
        assert models[0]["system_capabilities"]["last_frame"] is False

    async def test_stale_incompatible_override_filtered_from_response(
        self, provider_client: TestClient, custom_providers_app_session_factory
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

        models = provider_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] is None

    async def test_stale_incoherent_audio_override_filtered_from_response(
        self, provider_client: TestClient, custom_providers_app_session_factory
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

        models = provider_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] == {"last_frame": True}

    async def test_corrupted_non_dict_override_does_not_500_response(
        self, provider_client: TestClient, custom_providers_app_session_factory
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

        resp = provider_client.get(f"/api/v1/custom-providers/{pid}")
        assert resp.status_code == 200
        assert resp.json()["models"][0]["capability_overrides"] is None

    async def test_retired_endpoint_override_does_not_500_response(
        self, provider_client: TestClient, custom_providers_app_session_factory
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

        resp = provider_client.get(f"/api/v1/custom-providers/{pid}")
        assert resp.status_code == 200
        assert resp.json()["models"][0]["capability_overrides"] is None

    async def test_unallowlisted_key_dropped_from_response(
        self, provider_client: TestClient, custom_providers_app_session_factory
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

        models = provider_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] is None

    async def test_allowlisted_key_kept_when_mixed_with_unallowlisted(
        self, provider_client: TestClient, custom_providers_app_session_factory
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

        models = provider_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] == {"last_frame": True}


class TestSaveValidatesOpenOverrides:
    """白名单内的键仍按 endpoint 与值类型从严校验，报错用户能在界面上处置。"""

    @pytest.mark.parametrize("bad_value", ["true", 1, 0, None, [], {}])
    def test_wrong_value_type_rejected_on_create(self, provider_client: TestClient, bad_value):
        resp = _post_provider(provider_client, [_video_model(capability_overrides={"last_frame": bad_value})])
        assert resp.status_code == 422

    def test_last_frame_rejected_on_endpoint_without_end_image_support(self, provider_client: TestClient):
        """openai-video 的 delegate 不下传 end_image：开启覆盖只会让 UI 宣称支持、执行层仍静默丢帧。"""
        resp = _post_provider(provider_client, [_video_model(capability_overrides={"last_frame": True})])
        assert resp.status_code == 422
        assert "last_frame" in resp.json()["detail"]

    def test_reference_audio_direct_rejected_on_endpoint_without_audio_support(self, provider_client: TestClient):
        """openai-video 的 delegate 不下传 reference_audio_files：开启覆盖只会让 UI 宣称支持
        音色输入，执行层照旧生成随机音色的视频。"""
        resp = _post_provider(provider_client, [_video_model(capability_overrides={"reference_audio_mode": "direct"})])
        assert resp.status_code == 422
        assert "reference_audio_mode" in resp.json()["detail"]

    def test_unimplemented_reference_audio_dimension_is_locked(self, provider_client: TestClient):
        resp = _post_provider(provider_client, [_video_model(capability_overrides={"reference_audio_mode": "none"})])
        assert resp.status_code == 422

    def test_reference_audio_direct_accepted_on_audio_capable_endpoint(self, provider_client: TestClient):
        resp = _post_provider(
            provider_client,
            [
                _video_model(
                    endpoint=LAST_FRAME_ENDPOINT,
                    model_id=LAST_FRAME_MODEL,
                    capability_overrides={"reference_audio_mode": "direct", "max_reference_audio_count": 2},
                )
            ],
        )
        assert resp.status_code == 201

    def test_reference_audio_direct_accepted_on_vidu_q4(self, provider_client: TestClient):
        """Vidu Q4 参考生视频把参考音频写进 sounds：保存直接参考音频覆盖应当成功。"""
        resp = _post_provider(
            provider_client,
            [
                _video_model(
                    endpoint="vidu-video-q4",
                    model_id="viduq4-preview",
                    capability_overrides={"reference_audio_mode": "direct", "max_reference_audio_count": 3},
                )
            ],
        )
        assert resp.status_code == 201
        model = provider_client.get(f"/api/v1/custom-providers/{resp.json()['id']}").json()["models"][0]
        exclusions = model["system_capabilities"]["exclusive_inputs"]
        assert {"first_frame", "reference_audio"} in [set(group) for group in exclusions]

    def test_reference_audio_direct_rejected_on_vidu_endpoint_without_sounds(self, provider_client: TestClient):
        """同族的 Vidu Q3 Turbo 不收参考音频：开放只给真正下发 sounds 的端点，不按供应商族整体开放。"""
        resp = _post_provider(
            provider_client,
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

    def test_direct_without_positive_count_rejected(self, provider_client: TestClient):
        """合并后不变式：宣称支持音色输入却限 0 段的组合在写入侧就拒。

        放行则执行期只能静默降级，用户拿到的是「最多支持 0 段」这种无从遵循的提示。
        该 endpoint 的系统判定上限为 0，只覆盖模式即凑出该组合。
        """
        resp = _post_provider(
            provider_client,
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
    def test_invalid_reference_audio_mode_rejected(self, provider_client: TestClient, bad_value):
        """枚举值两侧同判定：写入侧拒的与合成层忽略的必须是同一集合，否则「界面允许、执行反悔」。"""
        resp = _post_provider(
            provider_client,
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
    def test_unhashable_or_non_string_legacy_audio_mode_rejected(self, provider_client: TestClient, bad_value):
        """旧音轨键收到列表/对象等非字符串值时返回结构化 422，不在集合成员检查中抛 TypeError 导致 500。"""
        resp = _post_provider(
            provider_client,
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

    def test_non_video_endpoint_rejected(self, provider_client: TestClient):
        resp = _post_provider(
            provider_client,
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

    def test_rejected_save_leaves_stored_overrides_intact(self, provider_client: TestClient):
        pid = _create_provider(
            provider_client,
            [
                _video_model(
                    capability_overrides={"last_frame": True},
                    endpoint=LAST_FRAME_ENDPOINT,
                    model_id=LAST_FRAME_MODEL,
                )
            ],
        )

        resp = provider_client.put(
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

        models = provider_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
        assert models[0]["capability_overrides"] == {"last_frame": True}


def test_image_reference_limit_override_roundtrip(provider_client: TestClient):
    model = {
        "model_id": "grok-imagine-image",
        "display_name": "Image",
        "endpoint": "openai-images",
        "is_enabled": True,
        "capability_overrides": {"image_to_image": True, "max_reference_images": 8},
    }
    pid = _create_provider(provider_client, [model])
    url = f"/api/v1/custom-providers/{pid}"
    saved = provider_client.get(url).json()["models"][0]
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
def test_custom_model_catalog_exposes_effective_audio_for_settings(provider_client, endpoint, overrides, expected):
    pid = _create_provider(provider_client, [_video_model(endpoint=endpoint, capability_overrides=overrides)])
    model = provider_client.get(f"/api/v1/custom-providers/{pid}").json()["models"][0]
    assert model["audio_track"] == expected
    assert model["reference_route_audio_track"] == expected
    assert model["voice_consistency"] == ("none" if expected == "always_off" else "soft")


async def test_legacy_silent_model_survives_full_replacement(provider_client, custom_providers_app_session_factory):
    pid = await _seed_provider_with_raw_models(
        custom_providers_app_session_factory,
        [_video_model(endpoint="newapi-video", capability_overrides={"audio_track": "always_off"})],
    )
    url = f"/api/v1/custom-providers/{pid}"
    model = provider_client.get(url).json()["models"][0]
    assert model["capability_overrides"] == {"has_audio_track": False}
    model["capability_overrides"]["max_prompt_chars"] = 500
    saved = provider_client.put(
        url, json={"models": [model], "display_name": "Relay", "base_url": "https://relay.test/v1"}
    )
    assert saved.status_code == 200, saved.text
    reopened = provider_client.get(url).json()["models"][0]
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
def test_batch_save_rejects_invalid_video_overrides_atomically(provider_client, endpoint, overrides):
    initial = _video_model(endpoint=endpoint, capability_overrides={"has_audio_track": True})
    pid = _create_provider(provider_client, [initial])
    url = f"/api/v1/custom-providers/{pid}"
    response = provider_client.put(
        url,
        json={
            "display_name": "Changed",
            "base_url": "https://relay.test/v1",
            "models": [{**initial, "capability_overrides": overrides}],
        },
    )
    assert response.status_code == 422
    saved = provider_client.get(url).json()
    assert saved["display_name"] == "Relay"
    assert saved["models"][0]["capability_overrides"] == {"has_audio_track": True}


async def test_endpoint_change_drops_carried_legacy_controllable_audio(
    provider_client, custom_providers_app_session_factory
):
    pid = await _seed_provider_with_raw_models(
        custom_providers_app_session_factory,
        [_video_model(endpoint="newapi-video", capability_overrides={"audio_track": "controllable", "durations": [5]})],
    )
    url = f"/api/v1/custom-providers/{pid}"
    saved = provider_client.put(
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


def test_video_override_rejection_reports_specific_guidance(provider_client):
    incoherent = _post_provider(
        provider_client,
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
        provider_client,
        [_video_model(endpoint="dashscope-video", capability_overrides={"last_frame": "true"})],
    )
    assert invalid_type.status_code == 422
    assert "bool" in invalid_type.json()["detail"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"durations": list(range(1, 1026))},
        {"duration_constraints": {"by_resolution": {"720p": list(range(1, 1026))}}},
        {"duration_constraints": {"with_reference_images": [2**53]}},
    ],
    ids=["too-many-tiers", "too-many-resolution-tiers", "inexact-seconds"],
)
def test_rejects_unrepresentable_duration_overrides(provider_client, overrides):
    response = _post_provider(provider_client, [_video_model(endpoint="newapi-video", capability_overrides=overrides)])
    assert response.status_code == 422
    assert next(iter(overrides)) in response.json()["detail"]


@pytest.mark.parametrize("key", ["video_input", "audio_input", "document_input"])
def test_openai_decisions_rejects_unsupported_input_overrides(provider_client: TestClient, key: str):
    response = _post_provider(
        provider_client,
        [
            {
                "model_id": "judge-oa",
                "display_name": "Judge OA",
                "endpoint": "openai-decisions",
                "is_default": True,
                "is_enabled": True,
                "capability_overrides": {key: True},
            }
        ],
    )
    assert response.status_code == 422
    assert key in response.json()["detail"]


async def test_openai_decisions_filters_legacy_and_carried_unsupported_inputs(
    provider_client: TestClient, custom_providers_app_session_factory
):
    pid = await _seed_provider_with_raw_models(
        custom_providers_app_session_factory,
        [
            {
                "model_id": "judge-legacy",
                "display_name": "Judge Legacy",
                "endpoint": "openai-decisions",
                "is_enabled": True,
                "is_default": True,
                "capability_overrides": {"video_input": True, "max_questions_per_request": 5},
            }
        ],
    )
    listed = provider_client.get(f"/api/v1/custom-providers/{pid}").json()["models"]
    assert listed[0]["capability_overrides"] == {"max_questions_per_request": 5}

    switched_pid = await _seed_provider_with_raw_models(
        custom_providers_app_session_factory,
        [
            {
                "model_id": "judge-switch",
                "display_name": "Judge Switch",
                "endpoint": "gemini-decisions",
                "is_enabled": True,
                "is_default": True,
                "capability_overrides": {"video_input": True, "audio_input": True, "max_questions_per_request": 8},
            }
        ],
    )
    saved = provider_client.put(
        f"/api/v1/custom-providers/{switched_pid}",
        json={
            "display_name": "Relay",
            "base_url": "https://relay.test/v1",
            "models": [
                {
                    "model_id": "judge-switch",
                    "display_name": "Judge Switch",
                    "endpoint": "openai-decisions",
                    "is_enabled": True,
                    "is_default": True,
                    "capability_overrides": {"video_input": True, "audio_input": True, "max_questions_per_request": 8},
                }
            ],
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["models"][0]["capability_overrides"] == {"max_questions_per_request": 8}
