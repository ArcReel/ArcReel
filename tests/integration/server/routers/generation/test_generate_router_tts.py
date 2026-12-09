"""旁白配音（TTS）生成端点测试：单段入队、批量补缺、未配置供应商提示。"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lib.artifacts.artifact_manifest import ArtifactComparison, ArtifactKey, ArtifactStatus
from lib.generation.generation_queue import GenerationQueue
from lib.i18n import _ as i18n_message
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import generate
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.fakes import use_generation_queue, use_project_manager

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _default_project() -> dict[str, Any]:
    return {
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        "content_mode": "narration",
        "narration_delivery": "use_tts",
        "audio_backend": "dashscope/qwen3-tts-flash",
        "narration_voice": "Cherry",
    }


def _default_script() -> dict[str, Any]:
    return {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": "E1S01",
                "duration_seconds": 4,
                "novel_text": "夜色深沉，山道蜿蜒。",
                "video_prompt": {},
                "generated_assets": {},
            },
            {
                "segment_id": "E1S02",
                "duration_seconds": 4,
                "novel_text": "他抬头望向远方的灯火。",
                "video_prompt": {},
                "generated_assets": {"narration_audio": "audio/segment_E1S02.wav"},
            },
            {
                "segment_id": "E1S03",
                "duration_seconds": 4,
                "novel_text": "",
                "video_prompt": {},
                "generated_assets": {},
            },
        ],
    }


class _ScriptBackedResolver:
    """产物清单替身：剧本里 narration_audio 指向的路径视为已登记，其余一律缺失。

    产物清单是读取已生成旁白配音的唯一口径，路由只问清单。
    """

    def __init__(self, script: dict[str, Any]):
        self._script = script
        self.observed_keys: list[ArtifactKey] = []

    def _registered(self) -> set[str]:
        paths: set[str] = set()
        for container in ("segments", "shots", "scenes", "video_units"):
            for item in self._script.get(container) or []:
                assets = item.get("generated_assets")
                if isinstance(assets, dict) and assets.get("narration_audio"):
                    paths.add(assets["narration_audio"])
        return paths

    def compare(self, key, *, artifact_path):
        self.observed_keys.append(key)
        status = ArtifactStatus.CURRENT if artifact_path in self._registered() else ArtifactStatus.MISSING
        return ArtifactComparison(status=status, artifact_path=artifact_path)


def _queued(queue: GenerationQueue) -> list[dict[str, Any]]:
    return asyncio.run(queue.list_tasks(project_name="demo"))["items"]


def _setup_tts_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_factory,
    *,
    project_overrides: dict[str, Any] | None = None,
    delete_project_keys: tuple[str, ...] = (),
    script_override: dict[str, Any] | None = None,
    script_filename: str = "episode_1.json",
    currency=None,
) -> tuple[TestClient, GenerationQueue, ProjectManager, Path]:
    project_path = tmp_path / "projects" / "demo"
    (project_path / "scripts").mkdir(parents=True, exist_ok=True)
    project = _default_project()
    if project_overrides:
        project.update(project_overrides)
    for key in delete_project_keys:
        project.pop(key, None)
    script = script_override if script_override is not None else _default_script()
    (project_path / "project.json").write_text(json.dumps(project, ensure_ascii=False), encoding="utf-8")
    (project_path / "scripts" / script_filename).write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

    pm = ProjectManager(tmp_path)
    queue = GenerationQueue(session_factory=db_factory)
    monkeypatch.setattr(
        generate,
        "active_artifact_currency_resolver",
        lambda *_args: currency if currency is not None else _ScriptBackedResolver(script),
    )
    use_project_manager(monkeypatch, pm)
    use_generation_queue(monkeypatch, queue)

    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id="default", sub="testuser", role="admin")
    app.include_router(generate.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app, raise_server_exceptions=False), queue, pm, project_path


class TestGenerateTtsSingle:
    def test_unbound_script_is_rejected_before_enqueue(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _path = _setup_tts_client(
            tmp_path, monkeypatch, db_factory, project_overrides={"episodes": []}
        )

        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/tts/E1S01",
                json={"script_file": "episode_1.json"},
            )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == i18n_message("invalid_script_file", name="「未命名集」的剧本")
        assert _queued(queue) == []

    def test_enqueue_success(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts/E1S01",
                json={"script_file": "episode_1.json"},
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["success"] is True
            assert "message" in body

            task = asyncio.run(queue.get_task(body["task_id"]))
            assert task is not None
            assert task["project_name"] == "demo"
            assert task["task_type"] == "tts"
            assert task["media_type"] == "audio"
            assert task["resource_id"] == "E1S01"
            assert task["script_file"] == "episode_1.json"
            assert task["payload"]["script_file"] == "episode_1.json"
            assert task["source"] == "webui"
            assert task["provider_id"] == "dashscope"

    def test_regenerate_allowed_when_audio_exists(self, tmp_path, monkeypatch, db_factory):
        """已有旁白的段也允许重新生成（换音色/语速迭代）。"""
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts/E1S02",
                json={"script_file": "episode_1.json"},
            )
            assert res.status_code == 200, res.text
            assert len(_queued(queue)) == 1

    def test_regenerate_is_not_blocked_by_an_active_video_task(self, tmp_path, monkeypatch, db_factory):
        """视频生成不读旁白配音：同一段的视频任务在跑时，重新生成旁白照常入队。"""
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory)

        async def _seed_running_video() -> None:
            await queue.enqueue_task(
                project_name="demo",
                task_type="video",
                media_type="video",
                resource_id="E1S02",
                script_file="episode_1.json",
                payload={"script_file": "episode_1.json"},
                provider_id="ark",
            )
            await queue.claim_next_task("video")

        asyncio.run(_seed_running_video())

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts/E1S02",
                json={"script_file": "episode_1.json"},
            )

        assert res.status_code == 200, res.text
        tts_tasks = [t for t in _queued(queue) if t["task_type"] == "tts"]
        assert [(t["task_type"], t["resource_id"]) for t in tts_tasks] == [("tts", "E1S02")]

    def test_segment_not_found_404(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts/MISSING",
                json={"script_file": "episode_1.json"},
            )
            assert res.status_code == 404
            assert _queued(queue) == []

    def test_empty_novel_text_400(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts/E1S03",
                json={"script_file": "episode_1.json"},
            )
            assert res.status_code == 400
            assert _queued(queue) == []

    def test_post_production_project_is_rejected(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _path = _setup_tts_client(
            tmp_path, monkeypatch, db_factory, project_overrides={"narration_delivery": "post_production"}
        )

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts/E1S01",
                json={"script_file": "episode_1.json"},
            )
            assert res.status_code == 400
            assert res.json()["detail"] == i18n_message("narration_delivery_post_production")
            assert _queued(queue) == []

    def test_reference_video_narrator_unit_is_an_independent_explicit_tts_action(
        self, tmp_path, monkeypatch, db_factory
    ):
        client, queue, _pm, _path = _setup_tts_client(
            tmp_path,
            monkeypatch,
            db_factory,
            project_overrides={"content_mode": "drama", "generation_mode": "reference_video"},
            script_override={
                "episode": 1,
                "content_mode": "drama",
                "video_units": [
                    {
                        "unit_id": "E1U1",
                        "text": "镜头推进。\n{独立旁白。}",
                        "generated_assets": {},
                    }
                ],
            },
        )

        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/tts/E1U1",
                json={"script_file": "episode_1.json"},
            )

        assert response.status_code == 200, response.text
        tasks = _queued(queue)
        assert len(tasks) == 1
        task = tasks[0]
        assert task["resource_id"] == "E1U1"
        assert task["task_type"] == "tts"
        assert task["payload"]["tts_settings"] == {
            "audio_backend": "dashscope/qwen3-tts-flash",
            "narration_voice": "Cherry",
            "narration_speed": None,
        }
        assert task["payload"]["script_file"] == "episode_1.json"

    def test_character_owned_unit_cannot_generate_narrator_tts(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _path = _setup_tts_client(
            tmp_path,
            monkeypatch,
            db_factory,
            project_overrides={"content_mode": "drama", "generation_mode": "reference_video"},
            script_override={
                "episode": 1,
                "content_mode": "drama",
                "video_units": [
                    {
                        "unit_id": "E1U1",
                        "text": "@[阿离]：{快走。}",
                        "generated_assets": {},
                    }
                ],
            },
        )

        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/tts/E1U1",
                json={"script_file": "episode_1.json"},
            )

        assert response.status_code == 400, response.text
        assert _queued(queue) == []


class TestGenerateTtsBatch:
    def test_unbound_script_is_rejected_before_enqueue(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _path = _setup_tts_client(
            tmp_path, monkeypatch, db_factory, project_overrides={"episodes": []}
        )

        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )

        assert response.status_code == 400, response.text
        assert response.json()["detail"] == i18n_message("invalid_script_file", name="「未命名集」的剧本")
        assert _queued(queue) == []

    def test_episode_is_resolved_from_the_canonical_filename(self, tmp_path, monkeypatch, db_factory):
        script = _default_script()
        script.pop("episode", None)
        currency = _ScriptBackedResolver(script)
        client, _queue, _pm, _path = _setup_tts_client(
            tmp_path,
            monkeypatch,
            db_factory,
            project_overrides={"episodes": [{"episode": 2, "script_file": "scripts/episode_2.json"}]},
            script_override=script,
            script_filename="episode_2.json",
            currency=currency,
        )

        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_2.json"},
            )

        assert response.status_code == 200, response.text
        assert currency.observed_keys
        assert all(key.components[0] == 2 for key in currency.observed_keys)

    def test_enqueues_only_missing_segments(self, tmp_path, monkeypatch, db_factory):
        """批量只补缺：已有旁白（E1S02）与无原文（E1S03）的段都跳过。"""
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["success"] is True
            assert "message" in body

            tasks = _queued(queue)
            assert len(tasks) == 1
            task = tasks[0]
            assert body["task_ids"] == [task["task_id"]]
            assert task["resource_id"] == "E1S01"
            assert task["task_type"] == "tts"
            assert task["media_type"] == "audio"

    def test_batch_maps_each_missing_segment_to_the_task_it_enqueued(self, tmp_path, monkeypatch, db_factory):
        """逐段映射：每个 segment_id 指向它自己那次入队拿到的 task_id。"""
        script = _default_script()
        script["segments"][1]["generated_assets"] = {}
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory, script_override=script)

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )

        assert res.status_code == 200, res.text
        body = res.json()
        persisted = {t["resource_id"]: t["task_id"] for t in _queued(queue)}
        assert set(persisted) == {"E1S01", "E1S02"}
        assert body["task_ids_by_segment"] == persisted
        assert body["task_ids"] == [persisted["E1S01"], persisted["E1S02"]]

    def test_batch_skipped_segments_are_absent_from_the_mapping(self, tmp_path, monkeypatch, db_factory):
        """跳过的段（已有旁白 / 无原文）不进映射，调用方据此不给它们打标。"""
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory)

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )

        assert res.status_code == 200, res.text
        tasks = _queued(queue)
        assert len(tasks) == 1
        assert res.json()["task_ids_by_segment"] == {"E1S01": tasks[0]["task_id"]}

    def test_metadata_path_without_a_manifest_entry_is_reselected(self, tmp_path, monkeypatch, db_factory):
        """metadata 里留着旁白路径但清单没有认领 → 算缺失，重新入队。"""

        class _MissingResolver:
            def compare(self, _key, *, artifact_path):
                return ArtifactComparison(status=ArtifactStatus.MISSING, artifact_path=artifact_path)

        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory, currency=_MissingResolver())

        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )

        assert response.status_code == 200, response.text
        assert sorted(t["resource_id"] for t in _queued(queue)) == ["E1S01", "E1S02"]

    def test_stale_entry_remains_usable_for_batch_selection(self, tmp_path, monkeypatch, db_factory):
        observed_keys: list[ArtifactKey] = []

        class _StaleResolver:
            def compare(self, key, *, artifact_path):
                observed_keys.append(key)
                return ArtifactComparison(status=ArtifactStatus.STALE, artifact_path=artifact_path)

        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory, currency=_StaleResolver())

        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )

        assert response.status_code == 200, response.text
        assert [t["resource_id"] for t in _queued(queue)] == ["E1S01"]
        assert ArtifactKey.episode_audio(1, "E1S02") in observed_keys

    def test_reference_video_batch_uses_unit_owned_narration_and_skips_character_speech(
        self, tmp_path, monkeypatch, db_factory
    ):
        client, queue, _pm, _path = _setup_tts_client(
            tmp_path,
            monkeypatch,
            db_factory,
            project_overrides={"content_mode": "drama", "generation_mode": "reference_video"},
            script_override={
                "episode": 1,
                "content_mode": "drama",
                "video_units": [
                    {
                        "unit_id": "E1U1",
                        "text": "镜头推进。\n{独立旁白。}",
                        "generated_assets": {},
                    },
                    {
                        "unit_id": "E1U2",
                        "text": "@[阿离]：{快走。}",
                        "generated_assets": {},
                    },
                    {
                        "unit_id": "E1U3",
                        "text": "{已有旁白。}",
                        "generated_assets": {"narration_audio": "audio/segment_E1U3.wav"},
                    },
                ],
            },
        )

        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )

        assert response.status_code == 200, response.text
        assert [t["resource_id"] for t in _queued(queue)] == ["E1U1"]

    def test_none_missing_returns_empty(self, tmp_path, monkeypatch, db_factory):
        script = _default_script()
        for seg in script["segments"]:
            seg["generated_assets"] = {"narration_audio": f"audio/segment_{seg['segment_id']}.wav"}
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory, script_override=script)

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["success"] is True
            assert body["task_ids"] == []
            assert body["task_ids_by_segment"] == {}
            assert _queued(queue) == []

    def test_tts_project_without_model_snapshot_400(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _path = _setup_tts_client(
            tmp_path, monkeypatch, db_factory, delete_project_keys=("audio_backend",)
        )

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )
            assert res.status_code == 400
            assert res.json()["detail"] == i18n_message("narration_tts_model_required")
            assert _queued(queue) == []

    def test_post_production_project_is_rejected_even_when_none_missing(self, tmp_path, monkeypatch, db_factory):
        script = _default_script()
        for seg in script["segments"]:
            seg["generated_assets"] = {"narration_audio": f"audio/segment_{seg['segment_id']}.wav"}
        client, queue, _pm, _path = _setup_tts_client(
            tmp_path,
            monkeypatch,
            db_factory,
            project_overrides={"narration_delivery": "post_production"},
            script_override=script,
        )

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )
            assert res.status_code == 400
            assert res.json()["detail"] == i18n_message("narration_delivery_post_production")
            assert _queued(queue) == []


class TestTtsDedupedPassthrough:
    def test_single_exposes_deduped(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory)

        with client:
            first = client.post("/api/v1/projects/demo/generate/tts/E1S01", json={"script_file": "episode_1.json"})
            second = client.post("/api/v1/projects/demo/generate/tts/E1S01", json={"script_file": "episode_1.json"})
            assert first.status_code == 200, first.text
            assert second.status_code == 200, second.text
            assert first.json()["deduped"] is False
            assert second.json()["deduped"] is True
            assert second.json()["task_id"] == first.json()["task_id"]
        assert len(_queued(queue)) == 1

    def test_batch_all_hits_reports_deduped_true(self, tmp_path, monkeypatch, db_factory):
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory)

        with client:
            first = client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})
            second = client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})
            assert first.status_code == 200, first.text
            assert second.status_code == 200, second.text
            assert first.json()["deduped"] is False
            assert second.json()["task_ids"] == first.json()["task_ids"]
            assert second.json()["deduped"] is True
        assert len(_queued(queue)) == 1

    def test_batch_partial_hit_reports_deduped_false(self, tmp_path, monkeypatch, db_factory):
        script = _default_script()
        script["segments"][1]["generated_assets"] = {}
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory, script_override=script)

        with client:
            single = client.post("/api/v1/projects/demo/generate/tts/E1S01", json={"script_file": "episode_1.json"})
            assert single.status_code == 200, single.text
            batch = client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})
            assert batch.status_code == 200, batch.text
            body = batch.json()
            assert len(body["task_ids"]) == 2
            assert body["task_ids_by_segment"]["E1S01"] == single.json()["task_id"]
            assert body["deduped"] is False
        assert len(_queued(queue)) == 2

    def test_batch_none_missing_reports_deduped_false(self, tmp_path, monkeypatch, db_factory):
        script = _default_script()
        script["segments"][0]["generated_assets"] = {"narration_audio": "audio/segment_E1S01.wav"}
        client, queue, _pm, _path = _setup_tts_client(tmp_path, monkeypatch, db_factory, script_override=script)

        with client:
            res = client.post(
                "/api/v1/projects/demo/generate/tts",
                json={"script_file": "episode_1.json"},
            )
            assert res.status_code == 200, res.text
            body = res.json()
            assert body["task_ids"] == []
            assert body["deduped"] is False
        assert _queued(queue) == []
