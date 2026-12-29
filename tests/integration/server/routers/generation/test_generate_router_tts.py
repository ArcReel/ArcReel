"""旁白配音（TTS）生成端点集成测试（真实 ProjectManager + 真实 SQLite GenerationQueue + 真实产物清单）。"""

import json
from pathlib import Path
from typing import Any

import pytest
from httpx2 import ASGITransport, AsyncClient

from lib.artifacts.artifact_activation import forget_current_resource_artifact
from lib.artifacts.artifact_manifest import ArtifactKey, ArtifactManifestEntry, ProjectArtifactManifestAdapter
from lib.i18n import _ as i18n_message
from lib.project.project_manager import ProjectManager
from server.routers.generation import storyboard_batches
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import activate_project_manifest, wav_bytes
from tests.integration.server.routers.generation.app_support import build_generation_app


def _default_segments(*, s2_has_audio: bool = True, all_have_audio: bool = False) -> list[dict[str, Any]]:
    return [
        {
            "segment_id": "E1S01",
            "duration_seconds": 4,
            "novel_text": "夜色深沉，山道蜿蜒。",
            "characters_in_segment": [],
            "video_prompt": None,
            "generated_assets": {"narration_audio": "audio/segment_E1S01.wav"} if all_have_audio else {},
        },
        {
            "segment_id": "E1S02",
            "duration_seconds": 4,
            "novel_text": "他抬头望向远方的灯火。",
            "characters_in_segment": [],
            "video_prompt": None,
            "generated_assets": {"narration_audio": "audio/segment_E1S02.wav"}
            if (s2_has_audio or all_have_audio)
            else {},
        },
        {
            "segment_id": "E1S03",
            "duration_seconds": 4,
            "novel_text": "",
            "characters_in_segment": [],
            "video_prompt": None,
            "generated_assets": {"narration_audio": "audio/segment_E1S03.wav"} if all_have_audio else {},
        },
    ]


def _seed_tts_project(
    tmp_path: Path,
    *,
    name: str = "demo",
    content_mode: str = "narration",
    generation_mode: str = "storyboard",
    narration_delivery: str = "use_tts",
    audio_backend: str | None = "dashscope/qwen3-tts-flash",
    narration_voice: str | None = "Cherry",
    episodes: list[dict[str, Any]] | None = None,
    script_file: str = "episode_1.json",
    script_payload: dict[str, Any] | None = None,
    audio_files: tuple[str, ...] = ("audio/segment_E1S02.wav",),
) -> tuple[ProjectManager, Path]:
    pm = ProjectManager(tmp_path)
    pm.create_project(name, content_mode=content_mode)
    narration: dict[str, Any] = {"narration_delivery": narration_delivery}
    if audio_backend is not None:
        narration["audio_backend"] = audio_backend
    if narration_voice is not None:
        narration["narration_voice"] = narration_voice
    pm.create_project_metadata(
        name,
        title="Demo",
        style="Anime",
        content_mode=content_mode,
        extras={"generation_mode": generation_mode},
        narration=narration,
    )
    project_dir = pm.get_project_path(name)
    ep_list = [{"episode": 1, "script_file": f"scripts/{script_file}"}] if episodes is None else episodes
    pm.update_project(name, lambda p: p.update(episodes=ep_list))
    payload = (
        script_payload
        if script_payload is not None
        else {"episode": 1, "content_mode": content_mode, "segments": _default_segments()}
    )
    (project_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (project_dir / "scripts" / script_file).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    for rel in audio_files:
        target = project_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(wav_bytes(1.0, tone_hz=330))
    activate_project_manifest(project_dir)
    adapter = ProjectArtifactManifestAdapter(project_dir)
    ep_num = ep_list[0]["episode"] if ep_list else 1
    for container in ("segments", "shots", "scenes", "video_units"):
        for item in payload.get(container) or []:
            audio_path = (item.get("generated_assets") or {}).get("narration_audio")
            rid = item.get("segment_id") or item.get("unit_id") or item.get("scene_id") or item.get("shot_id")
            if audio_path and rid:
                adapter.put_entry(
                    ArtifactKey.episode_audio(ep_num, rid),
                    ArtifactManifestEntry(
                        artifact_path=audio_path,
                        basis_digest="sha256-v1:" + "a" * 64,
                    ),
                )
    return pm, project_dir


@pytest.mark.parametrize("force", [False, True])
async def test_selected_narration_estimate_and_submission(tmp_path, monkeypatch, db_factory, force):
    segments = _default_segments()
    segments[2]["novel_text"] = "未勾选的旁白。"
    pm, _ = _seed_tts_project(
        tmp_path, script_payload={"episode": 1, "content_mode": "narration", "segments": segments}
    )
    app, queue = build_generation_app(monkeypatch, pm, db_factory)
    app.include_router(storyboard_batches.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    monkeypatch.setattr(storyboard_batches, "get_generation_queue", lambda: queue)
    request = {
        "scope": "batch",
        "action": "narration_audio",
        "episode_id": 1,
        "unit_ids": ["E1S01", "E1S02"],
        "force": force,
    }
    expected = [{"unit_id": "E1S01", "kind": "new"}]
    if force:
        expected.append({"unit_id": "E1S02", "kind": "redo"})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        estimate = await client.post("/api/v1/projects/demo/generation/estimate", json=request)
        assert estimate.status_code == 200, estimate.text
        assert estimate.json()["targets"] == expected
        assert estimate.json()["skipped"] == ([] if force else [{"unit_id": "E1S02", "reason": "reuse"}])
        submitted = await client.post("/api/v1/projects/demo/generation/submit", json=request)
        assert submitted.status_code == 200, submitted.text
        batch = submitted.json()["generation_batch"]
        assert [m["unit_id"] for m in batch["members"]] == [row["unit_id"] for row in expected]
        assert all(m["receipt"] == "submitted" and m["task_id"] for m in batch["members"])
        assert [s["unit_id"] for s in batch["skipped"]] == ([] if force else ["E1S02"])


class TestGenerateTtsSingle:
    async def test_enqueue_single_and_regenerate_with_active_video_task(self, tmp_path, monkeypatch, db_factory):
        """单段入队落库 SQLite；已有旁白且同段有运行中视频任务时，重新生成旁白照常入队。"""
        pm, _dir = _seed_tts_project(tmp_path)
        app, queue = build_generation_app(monkeypatch, pm, db_factory)

        # Seed a real running video task for E1S02
        vid = await queue.enqueue_task(
            project_name="demo",
            task_type="video",
            media_type="video",
            resource_id="E1S02",
            script_file="episode_1.json",
        )
        claimed = await queue.claim_next_task(media_type="video")
        assert claimed is not None
        assert claimed["task_id"] == vid["task_id"]

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.post("/api/v1/projects/demo/generate/tts/E1S01", json={"script_file": "episode_1.json"})
            assert r1.status_code == 200, r1.text
            b1 = r1.json()
            assert b1["success"] is True
            assert b1["deduped"] is False
            assert "message" in b1
            stored1 = await queue.get_task(b1["task_id"])
            assert stored1 is not None
            assert (stored1["project_name"], stored1["task_type"], stored1["media_type"], stored1["resource_id"]) == (
                "demo",
                "tts",
                "audio",
                "E1S01",
            )
            assert stored1["script_file"] == "episode_1.json"
            assert stored1["payload"]["script_file"] == "episode_1.json"
            assert stored1["source"] == "webui"
            assert stored1["provider_id"] == "dashscope"

            # Re-requesting E1S01 hits real SQLite dedup
            dup = await client.post("/api/v1/projects/demo/generate/tts/E1S01", json={"script_file": "episode_1.json"})
            assert dup.status_code == 200, dup.text
            assert dup.json()["deduped"] is True
            assert dup.json()["task_id"] == b1["task_id"]

            # Regenerating E1S02 succeeds despite existing audio and running video task
            r2 = await client.post("/api/v1/projects/demo/generate/tts/E1S02", json={"script_file": "episode_1.json"})
            assert r2.status_code == 200, r2.text
            b2 = r2.json()
            assert b2["deduped"] is False
            stored2 = await queue.get_task(b2["task_id"])
            assert stored2 is not None
            assert (stored2["task_type"], stored2["resource_id"]) == ("tts", "E1S02")

        tts_tasks = [t for t in (await queue.list_tasks(project_name="demo"))["items"] if t["task_type"] == "tts"]
        assert {t["resource_id"] for t in tts_tasks} == {"E1S01", "E1S02"}

    async def test_single_rejections_enqueue_zero_tasks(self, tmp_path, monkeypatch, db_factory):
        pm, _dir = _seed_tts_project(tmp_path)
        app, queue = build_generation_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            missing = await client.post(
                "/api/v1/projects/demo/generate/tts/MISSING", json={"script_file": "episode_1.json"}
            )
            assert missing.status_code == 404

            empty_text = await client.post(
                "/api/v1/projects/demo/generate/tts/E1S03", json={"script_file": "episode_1.json"}
            )
            assert empty_text.status_code == 400

            pm.update_project("demo", lambda p: p.update(episodes=[]))
            unbound = await client.post(
                "/api/v1/projects/demo/generate/tts/E1S01", json={"script_file": "episode_1.json"}
            )
            assert unbound.status_code == 400
            assert unbound.json()["detail"] == i18n_message("invalid_script_file", name="「未命名集」的剧本")

            pm.update_project(
                "demo",
                lambda p: p.update(
                    episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}],
                    narration_delivery="post_production",
                ),
            )
            post_prod = await client.post(
                "/api/v1/projects/demo/generate/tts/E1S01", json={"script_file": "episode_1.json"}
            )
            assert post_prod.status_code == 400
            assert post_prod.json()["detail"] == i18n_message("narration_delivery_post_production")

        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_reference_video_narrator_unit_admitted_and_character_dialogue_rejected(
        self, tmp_path, monkeypatch, db_factory
    ):
        script = {
            "episode": 1,
            "content_mode": "drama",
            "video_units": [
                {"unit_id": "E1U1", "text": "镜头推进。", "voiceover": "独立旁白。", "generated_assets": {}},
                {"unit_id": "E1U2", "text": '镜头推进 <say who="阿离">快走。</say>', "generated_assets": {}},
            ],
        }
        pm, _dir = _seed_tts_project(
            tmp_path,
            content_mode="drama",
            generation_mode="reference_video",
            script_payload=script,
            audio_files=(),
        )
        app, queue = build_generation_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            admitted = await client.post(
                "/api/v1/projects/demo/generate/tts/E1U1", json={"script_file": "episode_1.json"}
            )
            assert admitted.status_code == 200, admitted.text
            body = admitted.json()
            assert body["deduped"] is False
            stored = await queue.get_task(body["task_id"])
            assert stored is not None
            assert stored["resource_id"] == "E1U1"
            assert stored["task_type"] == "tts"
            assert stored["payload"]["script_file"] == "episode_1.json"
            assert stored["payload"]["tts_settings"] == {
                "audio_backend": "dashscope/qwen3-tts-flash",
                "narration_voice": "Cherry",
                "narration_speed": None,
            }

            rejected = await client.post(
                "/api/v1/projects/demo/generate/tts/E1U2", json={"script_file": "episode_1.json"}
            )
            assert rejected.status_code == 400, rejected.text

        assert (await queue.list_tasks(project_name="demo"))["total"] == 1


class TestGenerateTtsBatch:
    async def test_batch_enqueues_only_missing_and_maps_real_task_ids_and_dedup(
        self, tmp_path, monkeypatch, db_factory
    ):
        """批量只补缺、映射真实 SQLite task_id；全命中 deduped=True，部分命中 deduped=False。"""
        pm, _dir = _seed_tts_project(tmp_path)
        app, queue = build_generation_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            first = await client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})
            assert first.status_code == 200, first.text
            b1 = first.json()
            assert b1["success"] is True
            assert b1["deduped"] is False
            assert list(b1["task_ids_by_segment"].keys()) == ["E1S01"]
            tid1 = b1["task_ids_by_segment"]["E1S01"]
            assert b1["task_ids"] == [tid1]
            stored1 = await queue.get_task(tid1)
            assert stored1 is not None
            assert (stored1["resource_id"], stored1["task_type"], stored1["media_type"]) == (
                "E1S01",
                "tts",
                "audio",
            )

            # Second call hits existing queued E1S01 -> deduped=True
            all_hit = await client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})
            assert all_hit.status_code == 200, all_hit.text
            assert all_hit.json()["task_ids"] == [tid1]
            assert all_hit.json()["deduped"] is True

            # Remove E1S02 audio -> E1S01 hits dedup, E1S02 is newly enqueued -> deduped=False
            script_path = pm.get_project_path("demo") / "scripts" / "episode_1.json"
            script = json.loads(script_path.read_text(encoding="utf-8"))
            script["segments"][1]["generated_assets"] = {}
            script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

            partial = await client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})
            assert partial.status_code == 200, partial.text
            pb = partial.json()
            assert pb["deduped"] is False
            assert set(pb["task_ids_by_segment"].keys()) == {"E1S01", "E1S02"}
            assert pb["task_ids_by_segment"]["E1S01"] == tid1
            tid2 = pb["task_ids_by_segment"]["E1S02"]
            assert tid2 != tid1
            assert pb["task_ids"] == [tid1, tid2]
            stored2 = await queue.get_task(tid2)
            assert stored2 is not None
            assert stored2["resource_id"] == "E1S02"

        assert (await queue.list_tasks(project_name="demo"))["total"] == 2

    async def test_batch_manifest_currency_unclaimed_reselected_and_stale_usable(
        self, tmp_path, monkeypatch, db_factory
    ):
        """清单缺失认领时重新入队；条目因原文变更判 STALE 但有清单认领时批量仍视为可用并跳过。"""
        pm, project_dir = _seed_tts_project(tmp_path)
        app, queue = build_generation_app(monkeypatch, pm, db_factory)

        # Mutate E1S02 novel_text so its registered audio becomes STALE -> still skipped by batch
        script_path = project_dir / "scripts" / "episode_1.json"
        script = json.loads(script_path.read_text(encoding="utf-8"))
        script["segments"][1]["novel_text"] = "他抬头望向新改的灯火。"
        script_path.write_text(json.dumps(script, ensure_ascii=False), encoding="utf-8")

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            stale_resp = await client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})
            assert stale_resp.status_code == 200, stale_resp.text
            assert list(stale_resp.json()["task_ids_by_segment"].keys()) == ["E1S01"]

            # Now forget E1S02 manifest claim -> metadata still points to wav, but manifest lacks claim -> reselected!
            forget_current_resource_artifact(
                project_dir, resource_type="audio", resource_id="E1S02", script_file="episode_1.json"
            )
            unclaimed_resp = await client.post(
                "/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"}
            )
            assert unclaimed_resp.status_code == 200, unclaimed_resp.text
            assert list(unclaimed_resp.json()["task_ids_by_segment"].keys()) == ["E1S01", "E1S02"]

        assert (await queue.list_tasks(project_name="demo"))["total"] == 2

    async def test_batch_resolves_episode_from_canonical_filename(self, tmp_path, monkeypatch, db_factory):
        """episode_2.json 的清单元组绑定在 episode=2 上：路由必须按集号 2 查清单才能跳过 E1S02。"""
        script = {"episode": 2, "content_mode": "narration", "segments": _default_segments()}
        pm, _project_dir = _seed_tts_project(
            tmp_path,
            episodes=[{"episode": 2, "script_file": "scripts/episode_2.json"}],
            script_file="episode_2.json",
            script_payload=script,
            audio_files=("audio/segment_E1S02.wav",),
        )
        app, queue = build_generation_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_2.json"})
            assert resp.status_code == 200, resp.text
            assert list(resp.json()["task_ids_by_segment"].keys()) == ["E1S01"]
        assert (await queue.list_tasks(project_name="demo"))["total"] == 1

    async def test_reference_video_batch_uses_unit_owned_narration_and_skips_character_speech(
        self, tmp_path, monkeypatch, db_factory
    ):
        script = {
            "episode": 1,
            "content_mode": "drama",
            "video_units": [
                {"unit_id": "E1U1", "text": "镜头推进。", "voiceover": "独立旁白。", "generated_assets": {}},
                {"unit_id": "E1U2", "text": '镜头推进 <say who="阿离">快走。</say>', "generated_assets": {}},
                {
                    "unit_id": "E1U3",
                    "text": "镜头推进。",
                    "voiceover": "已有旁白。",
                    "generated_assets": {"narration_audio": "audio/segment_E1U3.wav"},
                },
            ],
        }
        pm, _dir = _seed_tts_project(
            tmp_path,
            content_mode="drama",
            generation_mode="reference_video",
            script_payload=script,
            audio_files=("audio/segment_E1U3.wav",),
        )
        app, queue = build_generation_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})

        assert response.status_code == 200, response.text
        assert list(response.json()["task_ids_by_segment"].keys()) == ["E1U1"]
        assert (await queue.list_tasks(project_name="demo"))["total"] == 1

    async def test_batch_none_missing_and_rejections_enqueue_zero_tasks(self, tmp_path, monkeypatch, db_factory):
        pm, _dir = _seed_tts_project(
            tmp_path,
            script_payload={
                "episode": 1,
                "content_mode": "narration",
                "segments": _default_segments(all_have_audio=True),
            },
            audio_files=("audio/segment_E1S01.wav", "audio/segment_E1S02.wav", "audio/segment_E1S03.wav"),
        )
        app, queue = build_generation_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            none_missing = await client.post(
                "/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"}
            )
            assert none_missing.status_code == 200
            assert none_missing.json()["task_ids"] == []
            assert none_missing.json()["task_ids_by_segment"] == {}
            assert none_missing.json()["deduped"] is False

            # post_production rejected even when none missing
            pm.update_project("demo", lambda p: p.update(narration_delivery="post_production"))
            post_prod = await client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})
            assert post_prod.status_code == 400
            assert post_prod.json()["detail"] == i18n_message("narration_delivery_post_production")

            # Missing audio_backend snapshot rejected
            pm.update_project("demo", lambda p: (p.update(narration_delivery="use_tts"), p.pop("audio_backend", None)))
            no_model = await client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})
            assert no_model.status_code == 400
            assert no_model.json()["detail"] == i18n_message("narration_tts_model_required")

            # Unbound script rejected
            pm.update_project("demo", lambda p: p.update(episodes=[], audio_backend="dashscope/qwen3-tts-flash"))
            unbound = await client.post("/api/v1/projects/demo/generate/tts", json={"script_file": "episode_1.json"})
            assert unbound.status_code == 400
            assert unbound.json()["detail"] == i18n_message("invalid_script_file", name="「未命名集」的剧本")

        assert (await queue.list_tasks(project_name="demo"))["items"] == []
