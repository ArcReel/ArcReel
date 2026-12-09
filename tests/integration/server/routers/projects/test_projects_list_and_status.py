"""Tests for projects_list_and_status."""

import asyncio
import threading
from typing import Any
from unittest.mock import Mock

import httpx2
import pytest

from lib.artifacts.artifact_planner import TargetStatePlanner
from lib.i18n import _
from lib.project.project_manager import ProjectManager
from lib.workflow.workflow_state import ProjectSummary, WorkflowStateService
from server.http.dependencies import project_reads
from server.routers.projects import projects
from server.services.project.coalesce import RequestCoalescer
from tests.integration.lib.artifacts.test_content_digest_currency import _count_content_reads
from tests.integration.lib.project.test_project_summary import (
    _make_project,
    _plan_one_episode,
    _register_produced_artifacts,
    _valid_video_unit,
    _write_artifact,
    _write_registered_script,
    _write_source,
)
from tests.integration.server.routers.projects_router_support import (
    build_projects_client,
    create_real_project,
    override,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")


class _ArrivalSpy(RequestCoalescer):
    """登记每个已挂上合流的请求，测试据此确认请求已到达，再放行计算。"""

    def __init__(self):
        super().__init__()
        self.arrivals: asyncio.Queue[None] = asyncio.Queue()
        self.keys = []

    async def run(self, key, compute):
        self.keys.append(key)
        self.arrivals.put_nowait(None)
        return await super().run(key, compute)


class _RecordingSummaries(WorkflowStateService):
    """包装真实 WorkflowStateService，记录路由传入的 preloaded_scripts 与 currency 口径。"""

    def __init__(self, pm: ProjectManager):
        super().__init__(pm)
        self.last_preloaded_scripts: dict | None = None
        self.currencies: list[str] = []

    def get_project_summary(self, project_name: str, **kwargs: Any) -> ProjectSummary:
        self.last_preloaded_scripts = kwargs.get("preloaded_scripts")
        self.currencies.append(str(kwargs.get("currency", "verified")))
        return super().get_project_summary(project_name, **kwargs)


class _GatedSummaries(WorkflowStateService):
    """第一次摘要计算停在闸门前；修复原因引用剧本文件，呈现时按请求语言成文。"""

    def __init__(self, pm: ProjectManager):
        super().__init__(pm)
        self._loop = asyncio.get_running_loop()
        self.started = asyncio.Event()
        self.gate = threading.Event()

    def get_project_summary(self, project_name: str, **kwargs: Any) -> ProjectSummary:
        self._loop.call_soon_threadsafe(self.started.set)
        self.gate.wait()
        summary = super().get_project_summary(project_name, **kwargs)
        return summary.model_copy(update={"needs_repair": True, "repair_reason": "scripts/episode_1.json"})


async def _until(awaitable, *requests):
    """等到 awaitable 完成；任一请求先结束说明路由提前返回，直接失败而不是挂住。"""
    step = asyncio.ensure_future(awaitable)
    done, _pending = await asyncio.wait({step, *requests}, return_when=asyncio.FIRST_COMPLETED)
    if step not in done:
        step.cancel()
        raise AssertionError(f"request finished early: {[r.result().status_code for r in done]}")


def _seed_ready_project(tmp_path):
    pm = ProjectManager(tmp_path)
    project_dir = create_real_project(
        pm,
        "ready",
        episodes=[{"episode": 1, "title": "第一集", "script_file": "scripts/episode_1.json"}],
        characters={"阿岚": {"description": "主角"}},
    )
    _write_artifact(project_dir, "storyboards/scene_E1S01.png")
    _write_registered_script(
        project_dir,
        {
            "episode": 1,
            "title": "第一集",
            "content_mode": "drama",
            "scenes": [
                {
                    "scene_id": "E1S01",
                    "duration_seconds": 8,
                    "characters_in_scene": [],
                    "image_prompt": "p",
                    "video_prompt": "v",
                    "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
                }
            ],
        },
    )
    _register_produced_artifacts(project_dir)
    return pm, project_dir


class TestProjectsRouter:
    def test_list_projects_shares_script_preload_and_uses_registered_currency(self, tmp_path, monkeypatch):
        """list_projects 一次性加载 episode scripts 传给项目摘要投影，并采用 registered 口径；详情用 verified 口径。"""
        pm, project_dir = _seed_ready_project(tmp_path)
        summaries = _RecordingSummaries(pm)
        reads = _count_content_reads(monkeypatch, project_dir / "scripts" / "episode_1.json")

        with build_projects_client(monkeypatch, pm, summaries) as client:
            listed = client.get("/api/v1/projects")
            assert listed.status_code == 200
            assert reads["content_reads"] == 1
            assert summaries.last_preloaded_scripts is not None
            assert "scripts/episode_1.json" in summaries.last_preloaded_scripts
            assert summaries.currencies == ["registered"]

            detail = client.get("/api/v1/projects/ready")
            assert detail.status_code == 200
            assert summaries.currencies == ["registered", "verified"]

    def test_list_and_detail_project_summary_fields_and_fingerprints(self, tmp_path, monkeypatch):
        """列表与详情共用项目摘要口径：无废弃 phase/派生总量，附 style_image 与 asset_fingerprints。"""
        pm, _project_dir = _seed_ready_project(tmp_path)
        pm.update_project("ready", lambda p: p.update(style_image="style_reference.png", style=""))

        with build_projects_client(monkeypatch, pm) as client:
            listed = client.get("/api/v1/projects")
            assert listed.status_code == 200
            ready = next(item for item in listed.json()["projects"] if item["name"] == "ready")
            assert ready["style_image"] == "style_reference.png"
            assert ready.get("style_template_id") is None
            list_status = ready["status"]
            assert list_status["episodes_summary"]["total"] == 1
            assert list_status["assets"]["character"] == {"total": 1, "available": 0, "stale": 0}
            assert "phase" not in list_status
            assert "current_phase" not in list_status
            assert "episodes" not in list_status

            detail = client.get("/api/v1/projects/ready")
            assert detail.status_code == 200
            body = detail.json()
            detail_status = body["project"]["status"]
            assert detail_status["episodes_summary"]["completed"] == 0
            assert detail_status["needs_repair"] is False
            assert "phase" not in detail_status
            assert "current_phase" not in detail_status
            assert "episodes" not in detail_status

            episode = body["project"]["episodes"][0]
            assert (episode["title"], episode["script_file"]) == ("第一集", "scripts/episode_1.json")
            assert episode["item_count"] == 1
            assert episode["duration_seconds"] == 8
            assert "scenes_count" not in episode
            assert episode["script_status"] == "generated"
            assert episode["status"] == "in_production"
            assert episode["storyboards"] == {"total": 1, "available": 1, "stale": 1}
            assert episode["videos"] == {"total": 1, "available": 0, "stale": 0}

            script = next(iter(body["scripts"].values()))
            assert "duration_seconds" not in script
            assert "characters_in_episode" not in script
            assert "total_scenes" not in script.get("metadata", {})
            assert "estimated_duration_seconds" not in script.get("metadata", {})

            assert "storyboards/scene_E1S01.png" in body["asset_fingerprints"]
            assert isinstance(body["asset_fingerprints"]["storyboards/scene_E1S01.png"], int)

    @pytest.mark.parametrize("suffix", ["", "/workspace"])
    async def test_get_project_does_not_share_results_across_languages(self, tmp_path, monkeypatch, suffix):
        """合流按语言分开：中文计算在跑、中文请求已占等待位时到达的英文请求，拿到英文文案。"""
        episodes = [{"episode": 1, "title": "", "script_file": "scripts/episode_1.json"}]
        pm = ProjectManager(tmp_path)
        create_real_project(
            pm,
            "ready",
            episodes=episodes,
            scripts={
                "episode_1.json": {
                    "episode": 1,
                    "title": "",
                    "content_mode": "drama",
                    "scenes": [{"scene_id": "001", "duration_seconds": 8, "characters_in_scene": []}],
                }
            },
        )
        summaries = _GatedSummaries(pm)
        spy = _ArrivalSpy()
        sync_client = build_projects_client(monkeypatch, pm, summaries)
        override(sync_client, project_reads, lambda: spy)
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=sync_client.app), base_url="http://test"
        ) as client:

            def get(locale):
                return asyncio.create_task(
                    client.get(f"/api/v1/projects/ready{suffix}", headers={"Accept-Language": locale})
                )

            running = get("zh")
            try:
                await _until(summaries.started.wait(), running)
                waiting, english = get("zh"), get("en")
                for _arrival in range(3):
                    await _until(spy.arrivals.get(), running, waiting, english)
            finally:
                summaries.gate.set()
            responses = await asyncio.gather(running, waiting, english)

        def expected(locale):
            episode = _("episode_position_name", locale=locale, position=1)
            return _("episode_script_name", locale=locale, name=episode)

        payloads = [r.json() for r in responses]
        reasons = [(p["summary"] if suffix else p["project"]["status"])["repair_reason"] for p in payloads]
        assert reasons == [expected("zh"), expected("zh"), expected("en")]


def test_workspace_registered_counts_and_legacy_script_reuse(tmp_path, monkeypatch):
    manager, project_dir = _make_project(tmp_path, "ad", generation_mode="reference_video")
    _write_source(manager, project_dir, "原文")
    _plan_one_episode(manager, project_dir, "原文")
    _write_registered_script(
        project_dir,
        {
            "episode": 1,
            "title": "Test",
            "content_mode": "ad",
            "video_units": [_valid_video_unit(text="", duration_seconds=0, needs_replan=True)],
        },
    )
    with build_projects_client(monkeypatch, manager, WorkflowStateService(manager)) as client:
        reads = _ArrivalSpy()
        override(client, project_reads, lambda: reads)
        with monkeypatch.context() as guards:
            for owner, method in [(TargetStatePlanner, "__init__"), (projects, "annotate_derivative_references")]:
                guards.setattr(owner, method, Mock(side_effect=AssertionError(method)))
            load = Mock(wraps=manager.load_project)
            guards.setattr(manager, "load_project", load)
            response = client.get("/api/v1/projects/demo/workspace")
            assert load.call_count == 1
        data = response.json()
        assert response.status_code == 200
        assert set(data) == {"project", "summary", "asset_fingerprints"}
        assert '"video_units":' not in response.text
        assert '"stale":' not in response.text
        row = data["summary"]["episodes"][0]
        assert data["summary"]["currency"] == "registered"
        assert (row["needs_replan"], row["videos"], row["status"]) == (1, {"total": 1, "available": 0}, "scripted")
        manager.update_project(
            "demo",
            lambda project: project["episodes"].append(
                {**project["episodes"][0], "episode": 2, "script_file": "scripts/other.json"}
            ),
        )
        _write_registered_script(
            project_dir,
            {**manager.load_script("demo", "episode_1.json"), "episode": 2},
            episode=2,
            filename="other.json",
        )
        with monkeypatch.context() as guards:
            read_script = Mock(wraps=manager.load_script_readonly)
            guards.setattr(manager, "load_script_readonly", read_script)
            assert client.get("/api/v1/projects/demo/workspace").status_code == 200
            assert any(call.args[1] == "scripts/other.json" for call in read_script.call_args_list)
            read_script.reset_mock()
            scoped = client.get("/api/v1/projects/demo/workspace", params={"episodes": 1})
            assert scoped.status_code == 200
            partial = scoped.json()["summary"]
            assert partial["episodes_summary"] is None
            assert partial["episodes"] == [row]
            assert reads.keys[-2] != reads.keys[-1]
            assert all("other.json" not in str(call) for call in read_script.call_args_list)
            for selection in ([1, 1], [0], [3]):
                assert client.get("/api/v1/projects/demo/workspace", params={"episodes": selection}).status_code == 400
            for malformed in ("", "1,1", "abc"):
                assert client.get("/api/v1/projects/demo/workspace", params={"episodes": malformed}).status_code == 422
        script_reads = [
            _count_content_reads(monkeypatch, project_dir / "scripts" / name)
            for name in ("episode_1.json", "other.json")
        ]
        assert client.get("/api/v1/projects/demo").status_code == 200
        assert [counter["content_reads"] for counter in script_reads] == [1, 1]


def test_workspace_include_episodes_false_skips_scripts_and_full_fingerprints(tmp_path, monkeypatch):
    manager, project_dir = _make_project(tmp_path, "drama", generation_mode="reference_video")
    _write_source(manager, project_dir, "原文")
    _plan_one_episode(manager, project_dir, "原文")
    _write_artifact(project_dir, "characters/林夕.png")
    _write_artifact(project_dir, "reference_videos/E1U1.mp4")
    manager.update_project(
        "demo",
        lambda project: project["characters"].update(
            {"林夕": {"description": "主角", "character_sheet": "characters/林夕.png"}}
        ),
    )
    _write_registered_script(
        project_dir,
        {
            "episode": 1,
            "title": "第1集",
            "content_mode": "drama",
            "video_units": [_valid_video_unit()],
        },
    )

    with build_projects_client(monkeypatch, manager, WorkflowStateService(manager)) as client:
        reads = _ArrivalSpy()
        override(client, project_reads, lambda: reads)
        script_reads = _count_content_reads(monkeypatch, project_dir / "scripts" / "episode_1.json")

        overview = client.get("/api/v1/projects/demo/workspace", params={"include_episodes": "false"})
        assert overview.status_code == 200
        body = overview.json()
        assert body["summary"]["episodes"] == []
        assert body["summary"]["episodes_summary"] is None
        assert body["summary"]["assets"]["character"]["total"] == 1
        assert body["asset_fingerprints"] == {}
        assert script_reads["content_reads"] == 0

        full = client.get("/api/v1/projects/demo/workspace")
        assert full.status_code == 200
        assert reads.keys[-2] != reads.keys[-1]
        assert len(full.json()["summary"]["episodes"]) == 1
        assert "reference_videos/E1U1.mp4" in full.json()["asset_fingerprints"]
        assert script_reads["content_reads"] == 1

        invalid = client.get("/api/v1/projects/demo/workspace", params={"episodes": 1, "include_episodes": "false"})
        assert invalid.status_code == 400
