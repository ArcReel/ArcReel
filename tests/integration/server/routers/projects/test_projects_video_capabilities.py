"""projects 路由的 video-capabilities 查询。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker

from lib.catalog.errors import ModelNotInCatalogError
from lib.config.resolver import ConfigResolver, VideoBucketCapabilityError
from lib.generation.video_request_facts import (
    ENDPOINT_FIXED_PLANNING_DURATIONS,
    VideoRequestFacts,
    VideoRequestFactsFailure,
)
from lib.i18n.zh import errors as zh_errors
from lib.project.project_manager import ProjectManager
from lib.video_runtime.resolution import read_video_request_facts
from tests.factories import make_display_names, seed_endpoint_fixed_video_model
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class TestGetVideoCapabilities:
    """GET /projects/{name}/video-capabilities"""

    def _patch_resolver(self, monkeypatch, side_effect=None, return_value=None):
        """替换 resolve_project_video_capabilities 以验证路由层的错误映射。"""
        from unittest.mock import AsyncMock

        mock = AsyncMock(side_effect=side_effect) if side_effect is not None else AsyncMock(return_value=return_value)
        monkeypatch.setattr("server.routers.projects.workspace_routes.resolve_project_video_capabilities", mock)
        return mock

    def _pm(self, tmp_path) -> ProjectManager:
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready")
        return pm

    def test_malformed_backend_and_unknown_project(self, tmp_path, monkeypatch):
        self._patch_resolver(monkeypatch, return_value={})
        with build_projects_client(monkeypatch, self._pm(tmp_path)) as client:
            assert (
                client.get(
                    "/api/v1/projects/ready/video-capabilities",
                    params={"video_backend": "no-slash"},
                ).status_code
                == 400
            )
            assert client.get("/api/v1/projects/nonexistent/video-capabilities").status_code == 404

    def test_resolver_value_error_returns_422(self, tmp_path, monkeypatch):
        self._patch_resolver(monkeypatch, side_effect=ValueError("model not found: grok/unknown"))
        with build_projects_client(monkeypatch, self._pm(tmp_path)) as client:
            resp = client.get("/api/v1/projects/ready/video-capabilities")
            assert resp.status_code == 422
            detail = resp.json()["detail"]
            assert "model not found" not in detail
            assert detail == zh_errors.MESSAGES["video_capabilities_unresolved"].format(name="ready")

    def test_provider_without_catalog_model_returns_unsupported_media_400(self, tmp_path, monkeypatch):
        """项目裸写的内置供应商没有视频模型：返回「该供应商不支持这类生成」的 400，不被通用 422 吞掉。"""
        self._patch_resolver(
            monkeypatch, side_effect=ModelNotInCatalogError(provider_id="openai", model_id="", media_type="video")
        )
        with build_projects_client(monkeypatch, self._pm(tmp_path)) as client:
            resp = client.get("/api/v1/projects/ready/video-capabilities", headers={"Accept-Language": "en"})
        assert resp.status_code == 400
        assert "does not support video generation" in resp.json()["detail"]

    def test_capability_bucket_error_returns_localized_400(self, tmp_path, monkeypatch):
        """任务类型桶解析闸的报错转成结构化 400，带上修复指引，不被通用 422 文案吞掉。"""
        self._patch_resolver(
            monkeypatch,
            side_effect=VideoBucketCapabilityError(
                code="video_capability_missing_r2v",
                generation_type="r2v",
                provider_id="kling",
                model_id="kling-v3",
                message="video model kling/kling-v3 lacks the capability required by the r2v bucket",
            ),
        )
        with build_projects_client(monkeypatch, self._pm(tmp_path)) as client:
            resp = client.get("/api/v1/projects/ready/video-capabilities")
            assert resp.status_code == 400
            assert resp.json()["detail"] == zh_errors.MESSAGES["video_capability_missing_r2v"].format(
                **make_display_names().apply({"provider": "kling", "model": "kling-v3"})
            )


class TestRealResolverResponse:
    """成功路径走真实 ConfigResolver + registry + 内存 DB，覆盖响应体经 JSON 序列化后的实际形状。"""

    VEO = "gemini-vertex/veo-3.1-generate-001"

    @pytest.mark.parametrize("fixed_bucket", ["i2v", "r2v"])
    async def test_endpoint_fixed_follows_the_bucket_the_payload_answers(
        self, tmp_path, db_engine, monkeypatch, fixed_bucket
    ):
        factory = async_sessionmaker(db_engine, expire_on_commit=False)
        fixed_model = await seed_endpoint_fixed_video_model(factory, reference_images=True)
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            generation_mode="reference_video",
            extras={
                "video_provider_r2v": fixed_model if fixed_bucket == "r2v" else self.VEO,
                "video_provider_i2v": fixed_model if fixed_bucket == "i2v" else self.VEO,
            },
        )
        with build_projects_client(monkeypatch, pm, session_factory=factory) as client:
            response = client.get("/api/v1/projects/ready/video-capabilities")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["duration_endpoint_fixed"] is (fixed_bucket == "r2v")
        assert body["duration_endpoint_fixed_reason"] == ("endpoint" if fixed_bucket == "r2v" else None)
        constraints = body["duration_constraints"]
        assert constraints["allowed"] == ([] if fixed_bucket == "r2v" else [8])
        assert constraints["planning"] == (ENDPOINT_FIXED_PLANNING_DURATIONS if fixed_bucket == "r2v" else [8])

    @pytest.fixture
    def client(self, tmp_path, db_engine, monkeypatch) -> TestClient:
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            content_mode="narration",
            extras={
                "video_backend": self.VEO,
                "model_settings": {self.VEO: {"resolution": "1080p"}},
            },
        )
        return build_projects_client(
            monkeypatch, pm, session_factory=async_sessionmaker(db_engine, expire_on_commit=False)
        )

    def test_saved_resolution_auto_reference_and_candidate_queries(self, client):
        with client:
            saved = client.get("/api/v1/projects/ready/video-capabilities")
            assert saved.status_code == 200
            body = saved.json()
            assert body["model"] == "veo-3.1-generate-001"
            assert body["supported_durations"] == [4, 6, 8]
            assert body["duration_constraints"] == {
                "resolution": "1080p",
                "uses_reference_images": False,
                "allowed": [8],
                "excluded": {"4": "resolution", "6": "resolution"},
                "planning": [8],
            }

            missing = client.get(
                "/api/v1/projects/ready/video-capabilities",
                params={"video_backend": "gemini-aistudio/deleted-model"},
            )
            assert missing.status_code == 400
            assert missing.json()["detail"] == zh_errors.MESSAGES["model_not_in_provider_catalog"].format(
                **make_display_names().apply({"provider": "gemini-aistudio", "model": "deleted-model"})
            )

            auto = client.get("/api/v1/projects/ready/video-capabilities", params={"resolution": ""})
            assert auto.status_code == 200
            assert auto.json()["duration_constraints"]["resolution"] is None
            assert auto.json()["duration_constraints"]["allowed"] == [4, 6, 8]
            assert auto.json()["duration_constraints"]["excluded"] == {}

            ref = client.get(
                "/api/v1/projects/ready/video-capabilities",
                params={"resolution": "720p", "uses_reference_images": "true"},
            )
            assert ref.status_code == 200
            assert ref.json()["duration_constraints"]["allowed"] == [8]
            assert ref.json()["duration_constraints"]["excluded"] == {"4": "reference", "6": "reference"}

            cand = client.get(
                "/api/v1/projects/ready/video-capabilities",
                params={"video_backend": "grok/grok-imagine-video"},
            )
            assert cand.status_code == 200
            cand_body = cand.json()
            assert (cand_body["provider_id"], cand_body["model"]) == ("grok", "grok-imagine-video")
            assert (cand_body["generation_mode"], cand_body["content_mode"]) == ("storyboard", "narration")

    @pytest.mark.parametrize(("uses_reference_images", "allowed"), [(False, [4, 6, 8]), (True, [8])])
    def test_candidate_explicit_auto_resolution_and_bucket(self, client, uses_reference_images, allowed):
        with client:
            response = client.get(
                "/api/v1/projects/ready/video-capabilities",
                params={
                    "video_backend": self.VEO,
                    "resolution": "",
                    "uses_reference_images": str(uses_reference_images).lower(),
                },
            )
        assert response.status_code == 200
        constraints = response.json()["duration_constraints"]
        assert constraints["resolution"] is None
        assert constraints["uses_reference_images"] is uses_reference_images
        assert constraints["allowed"] == allowed


class TestDurationConstraintsMatchRequestFacts:
    """``duration_constraints`` 与同一配置落盘后的视频请求事实给出同一组收窄结果。"""

    VEO = "gemini-vertex/veo-3.1-generate-001"

    @pytest.mark.parametrize("candidate", [False, True], ids=["saved-model", "candidate-model"])
    @pytest.mark.parametrize(
        ("generation_mode", "generation_type"),
        [("storyboard", "i2v"), ("reference_video", "r2v")],
        ids=["without-reference-images", "with-reference-images"],
    )
    @pytest.mark.parametrize(
        ("saved", "query", "effective"),
        [
            pytest.param("1080p", None, "1080p", id="saved-resolution"),
            pytest.param(None, None, None, id="unset-resolution"),
            pytest.param("1080p", "720p", "720p", id="unsaved-resolution"),
            pytest.param("720p", "1080p", "1080p", id="unsaved-narrower-resolution"),
            pytest.param("1080p", "", None, id="unsaved-auto"),
        ],
    )
    async def test_preview_equals_facts_of_the_saved_configuration(
        self, tmp_path, db_engine, monkeypatch, candidate, generation_mode, generation_type, saved, query, effective
    ):
        factory = async_sessionmaker(db_engine, expire_on_commit=False)
        pm = ProjectManager(tmp_path)
        bucket_key = f"video_provider_{generation_type}"
        extras = {bucket_key: "grok/grok-imagine-video" if candidate else self.VEO}
        if saved is not None:
            extras["model_settings"] = {self.VEO: {"resolution": saved}}
        create_real_project(pm, "ready", generation_mode=generation_mode, extras=extras)
        project = pm.load_project("ready")

        params: dict[str, str] = {"video_backend": self.VEO} if candidate else {}
        if query is not None:
            params["resolution"] = query
        with build_projects_client(monkeypatch, pm, session_factory=factory) as client:
            response = client.get("/api/v1/projects/ready/video-capabilities", params=params)

        saved_configuration = {**project, bucket_key: self.VEO}
        saved_configuration.pop("model_settings", None)
        if effective is not None:
            saved_configuration["model_settings"] = {self.VEO: {"resolution": effective}}
        facts = await read_video_request_facts(
            saved_configuration,
            route="reference_video" if generation_type == "r2v" else "storyboard",
            generation_type=generation_type,
            resolver=ConfigResolver(factory),
        )
        assert isinstance(facts, VideoRequestFacts)
        assert response.status_code == 200, response.text
        constraints = response.json()["duration_constraints"]
        assert constraints["resolution"] == facts.resolution == effective
        assert constraints["uses_reference_images"] is (generation_type == "r2v")
        assert constraints["allowed"] == list(facts.allowed_durations)
        assert constraints["excluded"] == {str(d): reason for d, reason in facts.excluded_durations}

    async def test_facts_failure_reports_its_problem_code(
        self, tmp_path, db_engine, monkeypatch, set_video_request_facts
    ):
        """该桶的视频请求事实解析不出时，按问题码返回本地化 422，不给出档位。"""
        set_video_request_facts(
            VideoRequestFactsFailure(
                "video_supported_durations_incompatible",
                (("provider", "gemini-vertex"), ("model", "veo-3.1-generate-001"), ("resolution", "4k")),
            )
        )
        pm = ProjectManager(tmp_path)
        create_real_project(pm, "ready", extras={"video_backend": self.VEO})
        with build_projects_client(
            monkeypatch, pm, session_factory=async_sessionmaker(db_engine, expire_on_commit=False)
        ) as client:
            response = client.get("/api/v1/projects/ready/video-capabilities", params={"resolution": "4k"})
        assert response.status_code == 422
        assert response.json()["detail"] == zh_errors.MESSAGES["video_supported_durations_incompatible"].format(
            **make_display_names().apply({"provider": "gemini-vertex", "model": "veo-3.1-generate-001"})
        )

    @pytest.mark.parametrize("candidate", [False, True], ids=["saved-model", "candidate-model"])
    async def test_reference_project_i2v_preview_reports_the_i2v_tier(
        self, tmp_path, db_engine, monkeypatch, candidate
    ):
        """参考生视频项目按 i2v 桶预览未保存分辨率时，档位就是这次 i2v 求值本身的结果。"""
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            generation_mode="reference_video",
            extras={
                "video_provider_r2v": self.VEO,
                "video_provider_i2v": "grok/grok-imagine-video" if candidate else self.VEO,
                "model_settings": {self.VEO: {"resolution": "1080p"}},
            },
        )
        params = {"resolution": "720p", "uses_reference_images": "false"}
        if candidate:
            params["video_backend"] = self.VEO
        with build_projects_client(
            monkeypatch, pm, session_factory=async_sessionmaker(db_engine, expire_on_commit=False)
        ) as client:
            response = client.get("/api/v1/projects/ready/video-capabilities", params=params)

        assert response.status_code == 200, response.text
        constraints = response.json()["duration_constraints"]
        assert constraints["resolution"] == "720p"
        assert constraints["allowed"] == [4, 6, 8]
        assert constraints["excluded"] == {}


@pytest.mark.parametrize("tiers", [(4, 6), (3,)])
def test_capabilities_expose_planning_and_end_frame_tiers(tmp_path, db_engine, monkeypatch, tiers):
    from arcreel_catalog_core import DurationConstraints
    from lib.catalog.query import catalog_data
    from tests.catalog_support import install_catalog, with_entry_facts

    install_catalog(
        monkeypatch,
        with_entry_facts(
            catalog_data(),
            "gemini-vertex",
            "veo-3.1-generate-001",
            duration_constraints=DurationConstraints(with_end_frame=tiers),
        ),
    )
    pm = ProjectManager(tmp_path)
    create_real_project(pm, "ready", extras={"video_provider_i2v": "gemini-vertex/veo-3.1-generate-001"})
    with build_projects_client(
        monkeypatch, pm, session_factory=async_sessionmaker(db_engine, expire_on_commit=False)
    ) as client:
        response = client.get("/api/v1/projects/ready/video-capabilities")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["duration_constraints"]["allowed"] == [4, 6, 8]
    assert body["end_frame_unit_durations"] == {
        "without_end_frame": [4, 6, 8],
        "with_end_frame": [d for d in [4, 6, 8] if d in tiers],
        "excluded": {str(d): "end_frame" for d in [4, 6, 8] if d not in tiers},
        "problem": body["end_frame_unit_durations"]["problem"] if tiers == (3,) else None,
    }
    if tiers == (3,):
        assert body["end_frame_unit_durations"]["problem"]["code"] == "video_end_frame_durations_incompatible"
