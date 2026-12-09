"""单条生成路由（分镜图 / 视频 / 资产图）集成测试：真实 ProjectManager + 真实 SQLite GenerationQueue。"""

import asyncio
import json
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx2 import ASGITransport, AsyncClient
from PIL import Image

from lib.artifacts.artifact_activation import ArtifactKey, register_current_artifact_if_provable
from lib.generation.generation_queue import GenerationQueue
from lib.i18n import _ as i18n_message
from lib.infra.api_errors import BadRequestError
from lib.project.project_manager import ProjectManager
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import generate
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import make_display_names
from tests.fakes import bind_session_factory, use_generation_queue, use_image_admission_context, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import FakeGenerator, fake_resolve_ctx
from tests.speech_contract_cases import SPEECH_CONTRACT_CASES, SpeechContractCase


def _default_segments() -> list[dict[str, Any]]:
    prompt = {
        "scene": "旷野",
        "composition": {"shot_type": "Medium Shot", "lighting": "natural", "ambiance": "calm"},
    }
    return [
        {
            "segment_id": "E1S01",
            "duration_seconds": 4,
            "novel_text": "风吹过旷野。",
            "image_prompt": prompt,
            "video_prompt": {},
            "segment_break": False,
            "characters_in_segment": [],
            "scenes": [],
            "props": [],
            "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
        },
        {
            "segment_id": "E1S02",
            "duration_seconds": 4,
            "novel_text": "风吹过旷野。",
            "image_prompt": prompt,
            "video_prompt": {},
            "segment_break": False,
            "characters_in_segment": ["Alice"],
            "scenes": ["祠堂"],
            "props": ["玉佩"],
            "generated_assets": {"storyboard_image": "storyboards/scene_E1S02.png"},
        },
        {
            "segment_id": "E1S03",
            "duration_seconds": 4,
            "novel_text": "风吹过旷野。",
            "image_prompt": prompt,
            "video_prompt": {},
            "segment_break": True,
            "characters_in_segment": ["Alice"],
            "scenes": ["祠堂"],
            "props": ["玉佩"],
            "generated_assets": {"storyboard_image": "storyboards/scene_E1S03.png"},
        },
    ]


def _register_all_artifacts(project_dir: Path, project: dict[str, Any], script: dict[str, Any]) -> None:
    for asset_type, bucket in (("character", "characters"), ("scene", "scenes"), ("prop", "props")):
        for name in project.get(bucket) or {}:
            register_current_artifact_if_provable(project_dir, ArtifactKey.asset_sheet(asset_type, name))
    for container in ("segments", "shots", "scenes", "units"):
        for item in script.get(container) or []:
            unit_id = item.get("segment_id") or item.get("shot_id") or item.get("scene_id") or item.get("unit_id")
            if unit_id:
                register_current_artifact_if_provable(
                    project_dir,
                    ArtifactKey.episode_storyboard(1, str(unit_id)),
                )


def _seed_project(
    tmp_path: Path,
    *,
    name: str = "demo",
    content_mode: str = "narration",
    generation_mode: str = "storyboard",
    project_updates: dict[str, Any] | None = None,
    script: dict[str, Any] | None = None,
    register_storyboards: bool = True,
    existing_pm: ProjectManager | None = None,
) -> tuple[ProjectManager, Path]:
    pm = existing_pm or ProjectManager(tmp_path)
    pm.create_project(name, content_mode=content_mode)
    pm.create_project_metadata(
        name,
        title="Demo",
        style="Anime",
        content_mode=content_mode,
        extras={"generation_mode": generation_mode, "style_description": "cinematic"},
    )
    project_dir = pm.get_project_path(name)
    for folder in ("storyboards", "characters/refs", "scenes", "props", "products/refs", "source", "scripts"):
        (project_dir / folder).mkdir(parents=True, exist_ok=True)
    (project_dir / "characters" / "refs" / "Alice_ref.png").write_bytes(b"png")
    (project_dir / "products" / "refs" / "保温杯_1.jpg").write_bytes(b"jpg")
    for segment_id in ("E1S01", "E1S02", "E1S03"):
        (project_dir / "storyboards" / f"scene_{segment_id}.png").write_bytes(b"png")
    (project_dir / "characters" / "Alice.png").write_bytes(b"png")
    (project_dir / "scenes" / "祠堂.png").write_bytes(b"png")
    (project_dir / "props" / "玉佩.png").write_bytes(b"png")

    default_updates: dict[str, Any] = {
        "episodes": [{"episode": 1, "script_file": "scripts/episode_1.json"}],
        "characters": {
            "Alice": {
                "character_sheet": "characters/Alice.png",
                "reference_image": "characters/refs/Alice_ref.png",
                "description": "hero",
            }
        },
        "scenes": {"祠堂": {"scene_sheet": "scenes/祠堂.png", "description": "scene"}},
        "props": {"玉佩": {"prop_sheet": "props/玉佩.png", "description": "prop"}},
        "products": {
            "保温杯": {
                "product_sheet": "",
                "brand": "",
                "reference_images": ["products/refs/保温杯_1.jpg"],
                "selling_points": [],
                "description": "product",
            }
        },
    }
    if project_updates:
        default_updates.update(project_updates)
    pm.update_project(name, lambda p: p.update(default_updates))

    script_payload = (
        script if script is not None else {"episode": 1, "content_mode": content_mode, "segments": _default_segments()}
    )
    (project_dir / "scripts" / "episode_1.json").write_text(
        json.dumps(script_payload, ensure_ascii=False), encoding="utf-8"
    )
    if register_storyboards:
        _register_all_artifacts(project_dir, pm.load_project(name), script_payload)
    return pm, project_dir


async def _noop_bucket_precheck(project, generation_type):
    return None


def _build_app(
    monkeypatch,
    pm: ProjectManager,
    db_factory,
    *,
    queue: GenerationQueue | None = None,
    user_id: str = "default",
    bypass_video_prechecks: bool = True,
) -> tuple[FastAPI, GenerationQueue]:
    q = queue or GenerationQueue(session_factory=db_factory, project_manager=pm)
    bind_session_factory(monkeypatch, db_factory)
    use_project_manager(monkeypatch, pm)
    use_generation_queue(monkeypatch, q)
    if bypass_video_prechecks:
        monkeypatch.setattr(generate, "require_video_bucket_capability", _noop_bucket_precheck)
        monkeypatch.setattr(generate, "require_audio_switch_supported", _noop_bucket_precheck)

    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id=user_id, sub="testuser", role="admin")
    app.include_router(generate.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return app, q


class TestGenerateRouter:
    async def test_storyboard_video_and_asset_enqueue_and_dedup(self, tmp_path, monkeypatch, db_factory):
        """分镜图、视频与四类资产图正常入队落 SQLite，重复提交命中真实去重返回 deduped=True。"""
        pm, _dir = _seed_project(tmp_path)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            sb = await client.post(
                "/api/v1/projects/demo/generate/storyboard/E1S02",
                json={
                    "script_file": "episode_1.json",
                    "prompt": {
                        "scene": "雨夜",
                        "composition": {"shot_type": "Medium Shot", "lighting": "暖光", "ambiance": "薄雾"},
                    },
                },
            )
            assert sb.status_code == 200, sb.text
            sb_body = sb.json()
            assert sb_body["success"] is True
            assert sb_body["deduped"] is False
            assert "message" in sb_body
            sb_row = await queue.get_task(sb_body["task_id"])
            assert sb_row is not None
            assert (sb_row["project_name"], sb_row["task_type"], sb_row["media_type"], sb_row["resource_id"]) == (
                "demo",
                "storyboard",
                "image",
                "E1S02",
            )
            assert sb_row["source"] == "webui"

            sb_dup = await client.post(
                "/api/v1/projects/demo/generate/storyboard/E1S02",
                json={"script_file": "episode_1.json", "prompt": "雨夜"},
            )
            assert sb_dup.status_code == 200
            assert sb_dup.json()["deduped"] is True
            assert sb_dup.json()["task_id"] == sb_body["task_id"]

            video = await client.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "duration_seconds": 5,
                    "prompt": {"action": "奔跑", "camera_motion": "Static", "ambiance_audio": "雨声"},
                },
            )
            assert video.status_code == 200, video.text
            assert video.json()["deduped"] is False
            vid_row = await queue.get_task(video.json()["task_id"])
            assert vid_row is not None
            assert (vid_row["task_type"], vid_row["media_type"]) == ("video", "video")
            assert vid_row["payload"]["duration_seconds"] == 5

            for route, task_type, rid in (
                ("character/Alice", "character", "Alice"),
                ("scene/祠堂", "scene", "祠堂"),
                ("prop/玉佩", "prop", "玉佩"),
                ("product/保温杯", "product", "保温杯"),
            ):
                resp = await client.post(f"/api/v1/projects/demo/generate/{route}")
                assert resp.status_code == 200, f"{route}: {resp.text}"
                assert resp.json()["deduped"] is False
                row = await queue.get_task(resp.json()["task_id"])
                assert row is not None
                assert (row["task_type"], row["media_type"], row["resource_id"]) == (task_type, "image", rid)

            char_dup = await client.post("/api/v1/projects/demo/generate/character/Alice")
            assert char_dup.status_code == 200
            assert char_dup.json()["deduped"] is True

        assert (await queue.list_tasks(project_name="demo"))["total"] == 6

    @pytest.mark.parametrize(
        ("route", "payload", "excess"),
        [
            ("storyboard/E1S01", {"script_file": "episode_1.json", "prompt": "雨夜"}, "Alice"),
            ("product/保温杯", None, "保温杯"),
            ("character/Alice/derivatives/winter", None, "Alice"),
        ],
    )
    async def test_single_image_generation_exposes_limit_diagnostic(
        self, tmp_path, monkeypatch, db_factory, route, payload, excess
    ):
        script = {"episode": 1, "content_mode": "narration", "segments": _default_segments()}
        script["segments"][0]["characters_in_segment"] = ["Alice"]
        pm, _dir = _seed_project(tmp_path, script=script)
        pm.update_project(
            "demo",
            lambda p: p["characters"]["Alice"].update(derivatives={"winter": {"description": "Winter coat"}}),
        )
        use_image_admission_context(monkeypatch, fake_resolve_ctx(FakeGenerator(), image_max_reference_images=0))
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            result = await client.post(f"/api/v1/projects/demo/generate/{route}", json=payload)

        assert result.status_code == 400, result.text
        assert result.json()["detail"] == i18n_message(
            "image_reference_images_exceeded", model="GPT Image 2", count=1, limit=0, names=excess
        )
        assert result.json()["diagnostic"] == {
            "code": "image_reference_images_exceeded",
            "params": {"model": "gpt-image-2", "count": 1, "limit": 0, "names": excess},
        }
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    @pytest.mark.parametrize("previous_state", ["active-pending", "available"])
    async def test_storyboard_counts_active_or_available_previous_image_against_limit(
        self, tmp_path, monkeypatch, db_factory, previous_state
    ):
        segments = _default_segments()
        segments[1]["products_in_shot"] = ["保温杯"]
        if previous_state == "active-pending":
            segments[0]["generated_assets"] = {}
        pm, project_dir = _seed_project(
            tmp_path, script={"episode": 1, "content_mode": "narration", "segments": segments}
        )
        app, queue = _build_app(monkeypatch, pm, db_factory)
        if previous_state == "active-pending":
            (project_dir / "storyboards" / "scene_E1S01.png").unlink()
            enq = await queue.enqueue_task(
                project_name="demo",
                task_type="storyboard",
                media_type="image",
                resource_id="E1S01",
                script_file="episode_1.json",
                user_id="default",
            )
            claimed = await queue.claim_next_task(media_type="image")
            assert claimed is not None
            assert claimed["task_id"] == enq["task_id"]

        before_total = (await queue.list_tasks(project_name="demo"))["total"]
        use_image_admission_context(monkeypatch, fake_resolve_ctx(FakeGenerator(), image_max_reference_images=4))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/generate/storyboard/E1S02",
                json={"script_file": "episode_1.json", "prompt": "雨夜"},
            )

        assert response.status_code == 400, response.text
        assert response.json()["diagnostic"] == {
            "code": "image_reference_images_exceeded",
            "params": {
                "model": "gpt-image-2",
                "count": 5,
                "limit": 4,
                "names": "E1S01",
                "previous_storyboard": "E1S01",
            },
        }
        assert (await queue.list_tasks(project_name="demo"))["total"] == before_total

    @pytest.mark.parametrize(
        "previous",
        ["first-shot", "chapter-break", "previous-idle", "available-no-double-count", "shared-path-no-double-count"],
    )
    async def test_storyboard_admits_four_planned_references(self, tmp_path, monkeypatch, db_factory, previous):
        segments = _default_segments()
        first, target, _ = segments
        segment_id = "E1S02"
        seed_active_prev: str | None = None
        unlink_prev = False
        override_product_ref: str | None = None

        if previous == "first-shot":
            segment_id = "E1S01"
            first["characters_in_segment"] = ["Alice"]
            first["scenes"] = ["祠堂"]
            first["props"] = ["玉佩"]
            first["products_in_shot"] = ["保温杯"]
        elif previous == "chapter-break":
            target["products_in_shot"] = ["保温杯"]
            target["segment_break"] = True
            seed_active_prev = "queued"
        elif previous == "previous-idle":
            target["products_in_shot"] = ["保温杯"]
            first["generated_assets"] = {}
            unlink_prev = True
        elif previous == "available-no-double-count":
            target["products_in_shot"] = ["保温杯"]
            target["props"] = []
            seed_active_prev = "running"
        elif previous == "shared-path-no-double-count":
            target["products_in_shot"] = ["保温杯"]
            first["generated_assets"] = {}
            override_product_ref = "storyboards/scene_E1S01.png"
            seed_active_prev = "running"

        pm, project_dir = _seed_project(
            tmp_path,
            script={"episode": 1, "content_mode": "narration", "segments": segments},
        )
        if override_product_ref is not None:
            pm.update_project("demo", lambda p: p["products"]["保温杯"].update(reference_images=[override_product_ref]))
        if unlink_prev:
            (project_dir / "storyboards" / "scene_E1S01.png").unlink()

        app, queue = _build_app(monkeypatch, pm, db_factory)
        if seed_active_prev is not None:
            enq = await queue.enqueue_task(
                project_name="demo",
                task_type="storyboard",
                media_type="image",
                resource_id="E1S01",
                script_file="episode_1.json",
                user_id="default",
            )
            if seed_active_prev == "running":
                claimed = await queue.claim_next_task(media_type="image")
                assert claimed is not None
                assert claimed["task_id"] == enq["task_id"]

        use_image_admission_context(monkeypatch, fake_resolve_ctx(FakeGenerator(), image_max_reference_images=4))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                f"/api/v1/projects/demo/generate/storyboard/{segment_id}",
                json={"script_file": "episode_1.json", "prompt": "雨夜"},
            )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["deduped"] is False
        stored = await queue.get_task(body["task_id"])
        assert stored is not None
        assert stored["resource_id"] == segment_id

    async def test_storyboard_reloads_script_when_previous_finishes_before_queue_probe(
        self, tmp_path, monkeypatch, db_factory
    ):
        """回归：查活动任务期间前一条分镜刚好落盘并登记，路由必须重读剧本计入前镜参考数。"""
        segments = _default_segments()
        segments[0]["generated_assets"] = {}
        segments[1]["products_in_shot"] = ["保温杯"]
        pm, project_dir = _seed_project(
            tmp_path, script={"episode": 1, "content_mode": "narration", "segments": segments}
        )
        previous_path = project_dir / "storyboards" / "scene_E1S01.png"
        previous_path.unlink()

        class _ProbeRaceQueue(GenerationQueue):
            async def get_active_tasks_for_resources(self, **kwargs):
                def _commit_previous():
                    previous_path.write_bytes(b"png")
                    script_path = project_dir / "scripts" / "episode_1.json"
                    data = json.loads(script_path.read_text(encoding="utf-8"))
                    data["segments"][0]["generated_assets"] = {"storyboard_image": "storyboards/scene_E1S01.png"}
                    script_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                    _register_all_artifacts(project_dir, pm.load_project("demo"), data)

                await asyncio.to_thread(_commit_previous)
                return await super().get_active_tasks_for_resources(**kwargs)

        race_queue = _ProbeRaceQueue(session_factory=db_factory, project_manager=pm)
        use_image_admission_context(monkeypatch, fake_resolve_ctx(FakeGenerator(), image_max_reference_images=4))
        app, _q = _build_app(monkeypatch, pm, db_factory, queue=race_queue)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/generate/storyboard/E1S02",
                json={"script_file": "episode_1.json", "prompt": "雨夜"},
            )

        assert response.status_code == 400, response.text
        assert response.json()["diagnostic"] == {
            "code": "image_reference_images_exceeded",
            "params": {
                "model": "gpt-image-2",
                "count": 5,
                "limit": 4,
                "names": "E1S01",
                "previous_storyboard": "E1S01",
            },
        }
        assert (await race_queue.list_tasks(project_name="demo"))["items"] == []

    async def test_pending_prompts_and_pending_authoring_refused_before_enqueue(
        self, tmp_path, monkeypatch, db_factory
    ):
        segments = _default_segments()
        segments[0]["video_prompt"] = None
        segments[1]["image_prompt"] = None
        segments[2]["video_prompt"] = "碰巧非空的视频提示词"
        segments[2]["pending_authoring"] = True
        pm, _dir = _seed_project(tmp_path, script={"episode": 1, "content_mode": "narration", "segments": segments})
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_sb = await client.post(
                "/api/v1/projects/demo/generate/storyboard/E1S02",
                json={"script_file": "episode_1.json", "prompt": "请求体里带的提示词不算数"},
            )
            assert r_sb.status_code == 409
            assert "第 1 集 · S02" in str(r_sb.json()["detail"])

            r_vid = await client.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={"script_file": "episode_1.json", "duration_seconds": 5, "prompt": "跑"},
            )
            assert r_vid.status_code == 409
            assert "第 1 集 · S01" in str(r_vid.json()["detail"])

            r_pending = await client.post(
                "/api/v1/projects/demo/generate/video/E1S03",
                json={"script_file": "episode_1.json", "duration_seconds": 5, "prompt": "跑"},
            )
            assert r_pending.status_code == 409
            assert "第 1 集 · S03" in str(r_pending.json()["detail"])

        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_video_payload_is_identical_for_tts_and_post_production_projects(
        self, tmp_path, monkeypatch, db_factory
    ):
        """项目的旁白交付方式不参与视频请求：post_production 与 use_tts 入队 payload 完全一致。"""
        pm = ProjectManager(tmp_path)
        _seed_project(
            tmp_path,
            name="demo-post",
            project_updates={"narration_delivery": "post_production"},
            existing_pm=pm,
        )
        _seed_project(
            tmp_path,
            name="demo-tts",
            project_updates={
                "narration_delivery": "use_tts",
                "audio_backend": "dashscope/qwen3-tts-flash",
                "narration_voice": "Cherry",
            },
            existing_pm=pm,
        )
        app, queue = _build_app(monkeypatch, pm, db_factory)

        payloads = []
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for project_name in ("demo-post", "demo-tts"):
                response = await client.post(
                    f"/api/v1/projects/{project_name}/generate/video/E1S01",
                    json={"script_file": "episode_1.json", "duration_seconds": 5, "prompt": "跑"},
                )
                assert response.status_code == 200, response.text
                body = response.json()
                assert body["deduped"] is False
                assert "narration_delivery" not in body
                stored = await queue.get_task(body["task_id"])
                assert stored is not None
                payloads.append(stored["payload"])

        post_production, use_tts = payloads
        assert use_tts == post_production
        assert use_tts["duration_seconds"] == 5
        assert "narration_delivery_options" not in use_tts

    @pytest.mark.parametrize("delivery", ["post_production", "use_tts"])
    async def test_video_rejects_the_retired_narration_delivery_field(
        self, tmp_path, monkeypatch, db_factory, delivery
    ):
        pm, _dir = _seed_project(tmp_path)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={"script_file": "episode_1.json", "prompt": "跑", "narration_delivery": delivery},
            )

        assert response.status_code == 422, response.text
        assert [(item["type"], item["loc"][-1]) for item in response.json()["detail"]] == [
            ("extra_forbidden", "narration_delivery")
        ]
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_legacy_drama_and_string_prompt_video_enqueue(self, tmp_path, monkeypatch, db_factory):
        prompt = {
            "scene": "旷野",
            "composition": {"shot_type": "Medium Shot", "lighting": "natural", "ambiance": "calm"},
        }
        drama_script = {
            "episode": 1,
            "content_mode": "drama",
            "scenes": [
                {
                    "scene_id": "E1S01",
                    "characters_in_scene": [],
                    "image_prompt": prompt,
                    "video_prompt": {
                        "action": "阿离转身",
                        "camera_motion": "Static",
                        "ambiance_audio": "风声",
                        "dialogue": [{"speaker": "Alice", "line": "跟紧我。"}],
                    },
                    "voiceover": [],
                    "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
                },
                {
                    "scene_id": "E1S02",
                    "characters_in_scene": [],
                    "image_prompt": prompt,
                    "video_prompt": {"action": "阿离转身", "camera_motion": "Static", "ambiance_audio": "风声"},
                    "generated_assets": {"storyboard_image": "storyboards/scene_E1S02.png"},
                },
            ],
        }
        pm = ProjectManager(tmp_path)
        _seed_project(tmp_path, name="drama-p", content_mode="drama", script=drama_script, existing_pm=pm)
        nar_segments = _default_segments()
        nar_segments[0]["video_prompt"] = "Slow pan across the field"
        _seed_project(
            tmp_path,
            name="nar-str",
            content_mode="narration",
            script={"episode": 1, "content_mode": "narration", "segments": nar_segments},
            existing_pm=pm,
        )
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for url, text in (
                ("/api/v1/projects/drama-p/generate/video/E1S01", "阿离转身"),
                ("/api/v1/projects/drama-p/generate/video/E1S02", "阿离转身"),
                ("/api/v1/projects/nar-str/generate/video/E1S01", "Slow pan across the field"),
            ):
                resp = await client.post(url, json={"script_file": "episode_1.json", "prompt": text})
                assert resp.status_code == 200, resp.text
                assert resp.json()["deduped"] is False
                assert await queue.get_task(resp.json()["task_id"]) is not None

    @pytest.mark.parametrize(
        ("content_mode", "root", "id_field", "narrator_field"),
        [
            ("narration", "segments", "segment_id", "novel_text"),
            ("ad", "shots", "shot_id", "voiceover_text"),
        ],
    )
    async def test_narrator_video_request_admits_the_saved_unit_not_the_request_prompt(
        self, tmp_path, monkeypatch, db_factory, content_mode, root, id_field, narrator_field
    ):
        """worker 按盘上 video_prompt 执行：盘上单元只有旁白时，请求 prompt 里的角色台词不拦截入队。"""
        script = {
            "episode": 1,
            "content_mode": content_mode,
            root: [
                {
                    id_field: "E1S01",
                    narrator_field: "风吹过旷野。",
                    "image_prompt": {
                        "scene": "旷野",
                        "composition": {"shot_type": "Medium Shot", "lighting": "natural", "ambiance": "calm"},
                    },
                    "video_prompt": {"action": "风吹草动", "camera_motion": "Static"},
                    "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
                }
            ],
        }
        pm, _dir = _seed_project(tmp_path, content_mode=content_mode, script=script)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "prompt": {
                        "action": "阿离回头",
                        "camera_motion": "Static",
                        "dialogue": [{"speaker": "阿离", "line": "快走。"}],
                    },
                },
            )

        assert response.status_code == 200, response.text
        assert response.json()["deduped"] is False
        assert (await queue.list_tasks(project_name="demo"))["total"] == 1

    @pytest.mark.parametrize(
        "case",
        [case for case in SPEECH_CONTRACT_CASES if case.generation_mode == "storyboard"],
        ids=lambda case: case.route_id,
    )
    async def test_three_storyboard_web_video_entries_return_structured_speech_admission_without_enqueuing(
        self, tmp_path, monkeypatch, db_factory, case: SpeechContractCase
    ):
        pm, _dir = _seed_project(tmp_path, content_mode=case.content_mode, script=case.script())
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={"script_file": "episode_1.json", "prompt": "奔跑"},
            )

        assert response.status_code == 409
        detail = response.json()["detail"]
        problem = detail["problems"][0]
        assert detail["allowed"] is False
        assert detail["unit_id"] == "E1S01"
        assert problem["code"] == "mixed_speech"
        assert [tuple(location["path"]) for location in problem["locations"]] == list(case.expected_locations)
        assert problem["reason"] == "character_and_narrator_mixed"
        assert problem["action"] == "replan_unit"
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_video_precheck_errors_and_grid_first_frame(self, tmp_path, monkeypatch, db_factory):
        pm, project_dir = _seed_project(tmp_path)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async def _reject_bucket(project, generation_type):
            assert generation_type == "i2v"
            raise BadRequestError("video_capability_missing_i2v", provider="dashscope", model="happyhorse-1.0-r2v")

        monkeypatch.setattr(generate, "require_video_bucket_capability", _reject_bucket)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            res = await client.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={"script_file": "episode_1.json", "prompt": "x"},
            )
            assert res.status_code == 400
            assert res.json()["detail"] == i18n_message(
                "video_capability_missing_i2v",
                **make_display_names().apply({"provider": "dashscope", "model": "happyhorse-1.0-r2v"}),
            )

        monkeypatch.setattr(generate, "require_video_bucket_capability", _noop_bucket_precheck)

        async def _reject_audio(_project, _generation_type):
            raise BadRequestError("video_audio_switch_not_supported", provider="dashscope", model="wan2.7-i2v")

        monkeypatch.setattr(generate, "require_audio_switch_supported", _reject_audio)
        for delivery in ("post_production", "use_tts"):
            pm.update_project(
                "demo",
                lambda p, d=delivery: p.update(
                    video_provider_i2v="dashscope/wan2.7-i2v", video_generate_audio=False, narration_delivery=d
                ),
            )
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                res = await client.post(
                    "/api/v1/projects/demo/generate/video/E1S01",
                    json={"script_file": "episode_1.json", "prompt": "x"},
                )
                assert res.status_code == 400
                assert res.json()["detail"] == i18n_message(
                    "video_audio_switch_not_supported",
                    **make_display_names().apply({"provider": "dashscope", "model": "wan2.7-i2v"}),
                )

        assert (await queue.list_tasks(project_name="demo"))["items"] == []

        # Grid mode first frame path accepted
        monkeypatch.setattr(generate, "require_audio_switch_supported", _noop_bucket_precheck)
        (project_dir / "storyboards" / "scene_E1S02_first.png").write_bytes(b"png")
        script_path = project_dir / "scripts" / "episode_1.json"
        data = json.loads(script_path.read_text(encoding="utf-8"))
        data["segments"][1]["generated_assets"] = {"storyboard_image": "storyboards/scene_E1S02_first.png"}
        script_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        _register_all_artifacts(project_dir, pm.load_project("demo"), data)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            ok = await client.post(
                "/api/v1/projects/demo/generate/video/E1S02",
                json={"script_file": "episode_1.json", "prompt": "宫格切片后的动作"},
            )
            assert ok.status_code == 200, ok.text
            assert ok.json()["deduped"] is False

    @pytest.mark.parametrize(
        ("mutate_kind", "expected_key"),
        [
            ("non_dict_assets", "generate_storyboard_first"),
            ("empty_assets", "generate_storyboard_first"),
            ("unregistered", "generate_storyboard_first"),
            ("invalid_end_frame", "invalid_end_frame_image_path"),
            ("non_string_path", "invalid_storyboard_image_path"),
            ("abs_path", "invalid_storyboard_image_path"),
            ("traversal_path", "invalid_storyboard_image_path"),
        ],
    )
    async def test_video_storyboard_pointer_guards_reject_with_zero_tasks(
        self, tmp_path, monkeypatch, db_factory, mutate_kind, expected_key
    ):
        segments = _default_segments()
        register = True
        if mutate_kind == "non_dict_assets":
            segments[0]["generated_assets"] = ["bad"]
            register = False
        elif mutate_kind == "empty_assets":
            segments[0]["generated_assets"] = {}
        elif mutate_kind == "unregistered":
            register = False
        elif mutate_kind == "invalid_end_frame":
            segments[0]["end_frame_image"] = "end_frames/scene_E1S01.png"
        elif mutate_kind == "non_string_path":
            segments[0]["generated_assets"] = {"storyboard_image": 123}
            register = False
        elif mutate_kind == "abs_path":
            segments[0]["generated_assets"] = {"storyboard_image": "/etc/passwd"}
            register = False
        elif mutate_kind == "traversal_path":
            segments[0]["generated_assets"] = {"storyboard_image": "../../outside.png"}
            register = False

        pm, _dir = _seed_project(
            tmp_path,
            script={"episode": 1, "content_mode": "narration", "segments": segments},
            register_storyboards=register,
        )
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={"script_file": "episode_1.json", "prompt": "x"},
            )

        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"] == i18n_message(expected_key, segment_id="第 1 集 · S01")
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_unbound_dirty_and_missing_script_or_segment_fail_fast_with_zero_tasks(
        self, tmp_path, monkeypatch, db_factory
    ):
        pm, project_dir = _seed_project(tmp_path)
        (project_dir / "storyboards" / "scene_E1S99.png").write_bytes(b"png")
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Missing segment 404 even when scene_E1S99.png exists on disk
            assert (
                await client.post(
                    "/api/v1/projects/demo/generate/video/E1S99",
                    json={"script_file": "episode_1.json", "duration_seconds": 5, "prompt": "x"},
                )
            ).status_code == 404
            assert (
                await client.post(
                    "/api/v1/projects/demo/generate/storyboard/MISSING",
                    json={"script_file": "episode_1.json", "prompt": "test"},
                )
            ).status_code == 404

            # Bad / empty prompts
            assert (
                await client.post(
                    "/api/v1/projects/demo/generate/storyboard/E1S02",
                    json={"script_file": "episode_1.json", "prompt": {"composition": {}}},
                )
            ).status_code == 400
            assert (
                await client.post(
                    "/api/v1/projects/demo/generate/storyboard/E1S02",
                    json={"script_file": "episode_1.json", "prompt": ""},
                )
            ).status_code == 400
            assert (
                await client.post(
                    "/api/v1/projects/demo/generate/video/E1S02",
                    json={"script_file": "episode_1.json", "prompt": "   "},
                )
            ).status_code == 400

            # Unbound script rejected for both storyboard and video
            pm.update_project("demo", lambda p: p.update(episodes=[]))
            for endpoint in ("storyboard", "video"):
                resp = await client.post(
                    f"/api/v1/projects/demo/generate/{endpoint}/E1S01",
                    json={"script_file": "episode_1.json", "prompt": "x"},
                )
                assert resp.status_code == 400
                assert resp.json()["detail"] == i18n_message("invalid_script_file", name="「未命名集」的剧本")

            # Rebind, then corrupt script segments -> 400
            pm.update_project(
                "demo", lambda p: p.update(episodes=[{"episode": 1, "script_file": "scripts/episode_1.json"}])
            )
            script_path = project_dir / "scripts" / "episode_1.json"
            script_path.write_text(
                json.dumps({"episode": 1, "content_mode": "narration", "segments": None}), encoding="utf-8"
            )
            dirty = await client.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={"script_file": "episode_1.json", "duration_seconds": 5, "prompt": "fail fast"},
            )
            assert dirty.status_code == 400, dirty.text

            # Delete script file -> 404 without leaking path
            script_path.unlink()
            missing_script = await client.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={"script_file": "episode_1.json", "duration_seconds": 5, "prompt": "fail fast"},
            )
            assert missing_script.status_code == 404
            assert str(script_path) not in missing_script.text
            assert "/Users" not in missing_script.text

            # Missing assets -> 404
            pm.update_project("demo", lambda p: p.update(characters={}, scenes={}, props={}, products={}))
            for route in ("character/Alice", "scene/祠堂", "prop/玉佩", "product/保温杯"):
                assert (await client.post(f"/api/v1/projects/demo/generate/{route}")).status_code == 404

        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    @pytest.mark.parametrize(
        ("path", "bucket", "name"),
        [
            ("character/Alice", "characters", "Alice"),
            ("scene/祠堂", "scenes", "祠堂"),
            ("prop/玉佩", "props", "玉佩"),
            ("product/保温杯", "products", "保温杯"),
        ],
    )
    async def test_asset_without_a_stored_description_is_refused_before_enqueue(
        self, tmp_path, monkeypatch, db_factory, path, bucket, name
    ):
        pm, _dir = _seed_project(tmp_path)
        pm.update_project("demo", lambda p: p[bucket][name].update(description="  "))
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(f"/api/v1/projects/demo/generate/{path}", headers={"Accept-Language": "zh"})

        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"] == f"资产「{name}」还没有填写描述，无法生成资产图"
        assert (await queue.list_tasks(project_name="demo"))["items"] == []

    async def test_character_enqueue_resolves_nfd_registered_key(self, tmp_path, monkeypatch, db_factory):
        name_nfc = unicodedata.normalize("NFC", "Hiếu")
        name_nfd = unicodedata.normalize("NFD", "Hiếu")
        pm, _dir = _seed_project(
            tmp_path,
            project_updates={"characters": {name_nfd: {"description": "存量 NFD 角色"}}},
            register_storyboards=False,
        )
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.post(f"/api/v1/projects/demo/generate/character/{name_nfc}")
            assert resp.status_code == 200, resp.text
            stored = await queue.get_task(resp.json()["task_id"])
            assert stored is not None
            assert stored["resource_id"] == name_nfd


class TestVideoRouteGateAndAdAndReferenceAdmission:
    async def test_reference_route_rejected_with_or_without_leftover_storyboard_and_storyboard_uses_i2v(
        self, tmp_path, monkeypatch, db_factory
    ):
        pm = ProjectManager(tmp_path)
        _seed_project(
            tmp_path,
            name="ref-units",
            generation_mode="reference_video",
            script={
                "episode": 1,
                "content_mode": "narration",
                "video_units": [{"unit_id": "E1U01", "prompt": "镜头1：奔跑"}],
            },
            register_storyboards=False,
            existing_pm=pm,
        )
        _seed_project(
            tmp_path,
            name="ref-leftover",
            generation_mode="reference_video",
            existing_pm=pm,
        )
        _seed_project(tmp_path, name="sb-ok", generation_mode="storyboard", existing_pm=pm)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        seen_buckets: list[str] = []

        async def _record_bucket(_project, generation_type):
            seen_buckets.append(generation_type)

        monkeypatch.setattr(generate, "require_video_bucket_capability", _record_bucket)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for project_name, unit_id in (("ref-units", "E1U01"), ("ref-leftover", "E1S01")):
                resp = await client.post(
                    f"/api/v1/projects/{project_name}/generate/video/{unit_id}",
                    json={"script_file": "episode_1.json", "prompt": "x"},
                )
                assert resp.status_code == 409
                assert resp.json()["detail"] == i18n_message("video_route_is_reference_video")
                assert (await queue.list_tasks(project_name=project_name))["items"] == []

            ok = await client.post(
                "/api/v1/projects/sb-ok/generate/video/E1S01",
                json={"script_file": "episode_1.json", "prompt": "x"},
            )
            assert ok.status_code == 200
            assert seen_buckets == ["i2v"]
            assert (await queue.list_tasks(project_name="sb-ok"))["total"] == 1

    @pytest.mark.parametrize("endpoint", ["storyboard", "video"], ids=["分镜图", "图生视频"])
    async def test_reference_admission_blocks_unregistered_deleted_and_sheetless_assets(
        self, tmp_path, monkeypatch, db_factory, endpoint: str
    ):
        # 1) Unregistered reference
        seg_unreg = _default_segments()
        seg_unreg[1]["characters_in_segment"] = ["Alice", "李四"]
        pm = ProjectManager(tmp_path)
        _seed_project(
            tmp_path,
            name="p-unreg",
            script={"episode": 1, "content_mode": "narration", "segments": seg_unreg},
            existing_pm=pm,
        )
        # 2) Deleted asset
        _seed_project(tmp_path, name="p-deleted", existing_pm=pm)
        pm.update_project("p-deleted", lambda p: p["scenes"].pop("祠堂", None))
        # 3) Character without sheet (even though reference_image exists)
        _seed_project(tmp_path, name="p-nosheet", existing_pm=pm)
        pm.update_project("p-nosheet", lambda p: p["characters"]["Alice"].update(character_sheet=""))

        app, queue = _build_app(monkeypatch, pm, db_factory)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.post(
                f"/api/v1/projects/p-unreg/generate/{endpoint}/E1S02",
                json={"script_file": "episode_1.json", "prompt": "x"},
            )
            assert r1.status_code == 400
            assert r1.json()["detail"] == i18n_message("reference_asset_unregistered", missing_text="李四")

            r2 = await client.post(
                f"/api/v1/projects/p-deleted/generate/{endpoint}/E1S02",
                json={"script_file": "episode_1.json", "prompt": "x"},
            )
            assert r2.status_code == 400
            assert r2.json()["detail"] == i18n_message("reference_asset_unregistered", missing_text="祠堂")

            r3 = await client.post(
                f"/api/v1/projects/p-nosheet/generate/{endpoint}/E1S02",
                json={"script_file": "episode_1.json", "prompt": "x"},
            )
            assert r3.status_code == 400
            assert r3.json()["detail"] == i18n_message("reference_asset_missing", missing_text="character: Alice")

        assert (await queue.list_tasks())["items"] == []

    async def test_product_without_sheet_and_ad_shot_storyboard_enqueue(self, tmp_path, monkeypatch, db_factory):
        """商品原图免资产图阻断；ad 剧本 shots[] 正常入队且未知 shot 返回 404。"""
        pm = ProjectManager(tmp_path)
        nar_segs = _default_segments()
        nar_segs[0]["products_in_shot"] = ["保温杯"]
        _seed_project(
            tmp_path,
            name="p-prod",
            script={"episode": 1, "content_mode": "narration", "segments": nar_segs},
            existing_pm=pm,
        )
        ad_script = {
            "episode": 1,
            "content_mode": "ad",
            "shots": [
                {
                    "shot_id": "E1S01",
                    "section": "product_reveal",
                    "duration_seconds": 4,
                    "voiceover_text": "商品亮相",
                    "characters_in_shot": [],
                    "scenes": [],
                    "props": [],
                    "products_in_shot": ["保温杯"],
                    "image_prompt": {
                        "scene": "旷野",
                        "composition": {"shot_type": "Medium Shot", "lighting": "natural", "ambiance": "calm"},
                    },
                    "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
                }
            ],
        }
        _seed_project(tmp_path, name="p-ad", content_mode="ad", script=ad_script, existing_pm=pm)
        app, queue = _build_app(monkeypatch, pm, db_factory)

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.post(
                "/api/v1/projects/p-prod/generate/storyboard/E1S01",
                json={"script_file": "episode_1.json", "prompt": "x"},
            )
            assert r1.status_code == 200
            assert r1.json()["deduped"] is False

            r2 = await client.post(
                "/api/v1/projects/p-ad/generate/storyboard/E1S01",
                json={"script_file": "episode_1.json", "prompt": "商品特写"},
            )
            assert r2.status_code == 200
            assert r2.json()["deduped"] is False

            r3 = await client.post(
                "/api/v1/projects/p-ad/generate/storyboard/E9S99",
                json={"script_file": "episode_1.json", "prompt": "商品特写"},
            )
            assert r3.status_code == 404

        assert (await queue.list_tasks(project_name="p-prod"))["total"] == 1
        assert (await queue.list_tasks(project_name="p-ad"))["total"] == 1


class TestNoServerPathLeak:
    _PATH_SENTINELS = ("/Users", "/var", "/private", "\\Users")

    def _assert_no_path(self, resp) -> None:
        detail = resp.json()["detail"]
        assert isinstance(detail, str)
        assert detail
        for sentinel in self._PATH_SENTINELS:
            assert sentinel not in detail, f"detail 泄露路径片段 {sentinel!r}: {detail}"

    async def test_missing_project_404_hides_server_path_for_all_endpoints(self, tmp_path, monkeypatch, db_factory):
        pm = ProjectManager(tmp_path)
        app, queue = _build_app(monkeypatch, pm, db_factory)
        requests = [
            ("/api/v1/projects/missing/generate/storyboard/E1S01", {"script_file": "episode_1.json", "prompt": "x"}),
            ("/api/v1/projects/missing/generate/video/E1S01", {"script_file": "episode_1.json", "prompt": "x"}),
            ("/api/v1/projects/missing/generate/tts/E1S01", {"script_file": "episode_1.json"}),
            ("/api/v1/projects/missing/generate/tts", {"script_file": "episode_1.json"}),
            ("/api/v1/projects/missing/generate/character/Alice", {"prompt": "x"}),
            ("/api/v1/projects/missing/generate/scene/祠堂", {"prompt": "x"}),
            ("/api/v1/projects/missing/generate/prop/玉佩", {"prompt": "x"}),
            ("/api/v1/projects/missing/generate/product/保温杯", {"prompt": "x"}),
        ]
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for url, payload in requests:
                resp = await client.post(url, json=payload)
                assert resp.status_code == 404, f"{url}: {resp.status_code} {resp.text}"
                assert "/Users" not in resp.text, f"{url} 泄露路径: {resp.text}"
                self._assert_no_path(resp)
        assert (await queue.list_tasks())["items"] == []


@pytest.mark.parametrize("submitted_duration", [None, 6])
async def test_end_frame_out_of_range_duration_refused_before_enqueue_and_http(
    tmp_path, monkeypatch, db_factory, http_mock, submitted_duration
):
    from arcreel_catalog_core import DurationConstraints
    from lib.catalog.query import catalog_data
    from tests.catalog_support import install_catalog, with_entry_facts

    install_catalog(
        monkeypatch,
        with_entry_facts(
            catalog_data(),
            "gemini-vertex",
            "veo-3.1-generate-001",
            duration_constraints=DurationConstraints(with_end_frame=(4, 6)),
        ),
    )
    segments = _default_segments()
    segments[0].update(duration_seconds=8, end_frame_image="end_frames/scene_E1S01.png")
    pm, project_dir = _seed_project(
        tmp_path,
        project_updates={"video_provider_i2v": "gemini-vertex/veo-3.1-generate-001"},
        script={"episode": 1, "content_mode": "narration", "segments": segments},
    )
    (project_dir / "end_frames").mkdir(exist_ok=True)
    Image.new("RGB", (8, 8)).save(project_dir / "end_frames/scene_E1S01.png")
    app, queue = _build_app(monkeypatch, pm, db_factory)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/api/v1/projects/demo/generate/video/E1S01",
            json={"script_file": "episode_1.json", "prompt": "转身", "duration_seconds": submitted_duration},
        )
    assert response.status_code == 422, response.text
    assert "首尾帧" in response.json()["detail"]
    assert (await queue.list_tasks(project_name="demo"))["items"] == []
    assert len(http_mock.calls) == 0
    assert pm.load_script("demo", "episode_1.json")["segments"][0]["duration_seconds"] == 8
