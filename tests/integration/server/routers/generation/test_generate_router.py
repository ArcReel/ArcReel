"""Integration tests for generate router against real ProjectManager & GenerationQueue."""

import asyncio
import json
import unicodedata
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from lib.artifacts.artifact_activation import ArtifactKey, register_current_artifact_if_provable
from lib.generation.generation_queue import GenerationQueue
from lib.i18n import _ as i18n_message
from lib.infra.api_errors import BadRequestError
from lib.project.project_manager import ProjectManager
from lib.project.project_schema import CURRENT_PROJECT_SCHEMA_VERSION
from server.http.auth import CurrentUserInfo, get_current_user
from server.http.error_handlers import register_error_handlers
from server.routers.generation import generate
from tests.auth_deps import AUTH_DEPENDENCIES
from tests.factories import make_display_names
from tests.fakes import use_generation_queue, use_image_admission_context, use_project_manager
from tests.integration.server.services.tasks.generation_tasks_support import FakeGenerator, fake_resolve_ctx
from tests.speech_contract_cases import SPEECH_CONTRACT_CASES, SpeechContractCase

pytestmark = pytest.mark.usefixtures("bound_db_factory")


def _default_project() -> dict[str, Any]:
    return {
        "schema_version": CURRENT_PROJECT_SCHEMA_VERSION,
        "episodes": [{"episode": 1, "script_file": "episode_1.json"}],
        "generation_mode": "storyboard",
        "style": "Anime",
        "style_description": "cinematic",
        "content_mode": "narration",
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


def _default_script() -> dict[str, Any]:
    prompt = {"scene": "旷野", "composition": {"shot_type": "medium", "lighting": "natural", "ambiance": "calm"}}
    return {
        "episode": 1,
        "content_mode": "narration",
        "segments": [
            {
                "segment_id": "E1S01",
                "duration_seconds": 4,
                "novel_text": "风吹过旷野。",
                "image_prompt": dict(prompt),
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
                "image_prompt": dict(prompt),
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
                "image_prompt": dict(prompt),
                "video_prompt": {},
                "segment_break": True,
                "characters_in_segment": ["Alice"],
                "scenes": ["祠堂"],
                "props": ["玉佩"],
                "generated_assets": {"storyboard_image": "storyboards/scene_E1S03.png"},
            },
        ],
    }


def _register_project_artifacts(project_path: Path, project: dict[str, Any], script: dict[str, Any]) -> None:
    for asset_type, bucket in (("character", "characters"), ("scene", "scenes"), ("prop", "props")):
        for name in project.get(bucket) or {}:
            register_current_artifact_if_provable(project_path, ArtifactKey.asset_sheet(asset_type, name))
    for container in ("segments", "shots", "scenes", "units"):
        items = script.get(container)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    uid = item.get("segment_id") or item.get("shot_id") or item.get("scene_id") or item.get("unit_id")
                    if uid:
                        register_current_artifact_if_provable(project_path, ArtifactKey.episode_storyboard(1, str(uid)))


async def _noop_precheck(_project, _generation_type):
    return None


def _setup_generate_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db_factory,
    *,
    project_overrides: dict[str, Any] | None = None,
    script: dict[str, Any] | None = None,
    register_storyboards: bool = True,
    user_id: str = "default",
) -> tuple[TestClient, ProjectManager, Path, GenerationQueue]:
    project_path = tmp_path / "projects" / "demo"
    for folder in ("storyboards", "characters/refs", "scenes", "props", "products/refs", "source", "scripts"):
        (project_path / folder).mkdir(parents=True, exist_ok=True)
    (project_path / "characters" / "refs" / "Alice_ref.png").write_bytes(b"png")
    (project_path / "products" / "refs" / "保温杯_1.jpg").write_bytes(b"jpg")
    for sid in ("E1S01", "E1S02", "E1S03"):
        (project_path / "storyboards" / f"scene_{sid}.png").write_bytes(b"png")
    (project_path / "characters" / "Alice.png").write_bytes(b"png")
    (project_path / "scenes" / "祠堂.png").write_bytes(b"png")
    (project_path / "props" / "玉佩.png").write_bytes(b"png")

    proj = _default_project()
    if project_overrides:
        proj.update(project_overrides)
    scr = script if script is not None else _default_script()
    (project_path / "project.json").write_text(json.dumps(proj, ensure_ascii=False), encoding="utf-8")
    (project_path / "scripts" / "episode_1.json").write_text(json.dumps(scr, ensure_ascii=False), encoding="utf-8")
    if register_storyboards:
        _register_project_artifacts(project_path, proj, scr)

    pm = ProjectManager(tmp_path)
    queue = GenerationQueue(session_factory=db_factory)
    use_project_manager(monkeypatch, pm)
    use_generation_queue(monkeypatch, queue)
    monkeypatch.setattr(generate, "require_video_bucket_capability", _noop_precheck)
    monkeypatch.setattr(generate, "require_audio_switch_supported", _noop_precheck)

    app = FastAPI()
    register_error_handlers(app)
    app.dependency_overrides[get_current_user] = lambda: CurrentUserInfo(id=user_id, sub="testuser", role="admin")
    app.include_router(generate.router, prefix="/api/v1", dependencies=AUTH_DEPENDENCIES)
    return TestClient(app, raise_server_exceptions=False), pm, project_path, queue


def _queued(queue: GenerationQueue) -> list[dict[str, Any]]:
    return asyncio.run(queue.list_tasks(project_name="demo"))["items"]


class TestGenerateRouter:
    def test_storyboard_video_and_asset_enqueue_plus_dedup(self, tmp_path, monkeypatch, db_factory):
        """Storyboard, video, asset sheets, NFD key resolution, and ad-shot enqueue persist to real queue with dedup."""
        client, _pm, _path, queue = _setup_generate_env(tmp_path / "std", monkeypatch, db_factory)
        with client:
            # Storyboard fresh + dedupe hit
            sb1 = client.post(
                "/api/v1/projects/demo/generate/storyboard/E1S02",
                json={
                    "script_file": "episode_1.json",
                    "prompt": {"scene": "雨夜", "composition": {"shot_type": "Medium Shot"}},
                },
            )
            assert sb1.status_code == 200
            assert sb1.json()["success"] is True
            assert sb1.json()["deduped"] is False
            sb2 = client.post(
                "/api/v1/projects/demo/generate/storyboard/E1S02",
                json={
                    "script_file": "episode_1.json",
                    "prompt": {"scene": "雨夜", "composition": {"shot_type": "Medium Shot"}},
                },
            )
            assert sb2.status_code == 200
            assert sb2.json()["deduped"] is True
            assert sb2.json()["task_id"] == sb1.json()["task_id"]

            # Video enqueue + i2v bucket check
            seen_buckets: list[str] = []

            async def _record_bucket(_p, gt):
                seen_buckets.append(gt)

            monkeypatch.setattr(generate, "require_video_bucket_capability", _record_bucket)
            vid = client.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={
                    "script_file": "episode_1.json",
                    "duration_seconds": 5,
                    "prompt": {"action": "奔跑", "camera_motion": "Static"},
                },
            )
            assert vid.status_code == 200
            assert seen_buckets == ["i2v"]

            # Assets (character + dedup, scene, prop, product, unknown product 404)
            for route, _task_type, _rid in (
                ("character/Alice", "character", "Alice"),
                ("scene/祠堂", "scene", "祠堂"),
                ("prop/玉佩", "prop", "玉佩"),
                ("product/保温杯", "product", "保温杯"),
            ):
                r = client.post(f"/api/v1/projects/demo/generate/{route}")
                assert r.status_code == 200
                assert r.json()["success"] is True
                assert r.json()["deduped"] is False
            r_dup = client.post("/api/v1/projects/demo/generate/character/Alice")
            assert r_dup.status_code == 200
            assert r_dup.json()["deduped"] is True
            assert client.post("/api/v1/projects/demo/generate/product/不存在").status_code == 404

        tasks = _queued(queue)
        assert {(t["task_type"], t["resource_id"], t["media_type"]) for t in tasks} == {
            ("storyboard", "E1S02", "image"),
            ("video", "E1S01", "video"),
            ("character", "Alice", "image"),
            ("scene", "祠堂", "image"),
            ("prop", "玉佩", "image"),
            ("product", "保温杯", "image"),
        }

        # NFD registered character key resolved from NFC URL
        name_nfc = unicodedata.normalize("NFC", "Hiếu")
        name_nfd = unicodedata.normalize("NFD", "Hiếu")
        c_nfd, _, _, q_nfd = _setup_generate_env(
            tmp_path / "nfd",
            monkeypatch,
            db_factory,
            project_overrides={"characters": {name_nfd: {"description": "存量 NFD"}}},
        )
        with c_nfd:
            r = c_nfd.post(f"/api/v1/projects/demo/generate/character/{name_nfc}")
            assert r.status_code == 200
        assert any(t["resource_id"] == name_nfd for t in _queued(q_nfd))

        # Ad project storyboard enqueue & 404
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
                    "image_prompt": {"scene": "旷野", "composition": {"shot_type": "medium"}},
                    "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
                }
            ],
        }
        c_ad, _, _, _ = _setup_generate_env(
            tmp_path / "ad", monkeypatch, db_factory, project_overrides={"content_mode": "ad"}, script=ad_script
        )
        with c_ad:
            assert (
                c_ad.post(
                    "/api/v1/projects/demo/generate/storyboard/E1S01",
                    json={"script_file": "episode_1.json", "prompt": "特写"},
                ).status_code
                == 200
            )
            assert (
                c_ad.post(
                    "/api/v1/projects/demo/generate/storyboard/E9S99",
                    json={"script_file": "episode_1.json", "prompt": "特写"},
                ).status_code
                == 404
            )

    @pytest.mark.parametrize(
        ("route", "payload", "excess"),
        [
            ("storyboard/E1S01", {"script_file": "episode_1.json", "prompt": "雨夜"}, "Alice"),
            ("product/保温杯", None, "保温杯"),
            ("character/Alice/derivatives/winter", None, "Alice"),
        ],
    )
    def test_single_image_generation_exposes_limit_diagnostic(
        self, tmp_path, monkeypatch, db_factory, route, payload, excess
    ):
        proj = _default_project()
        proj["characters"]["Alice"]["derivatives"] = {"winter": {"description": "Winter coat"}}
        scr = _default_script()
        scr["segments"][0]["characters_in_segment"] = ["Alice"]
        use_image_admission_context(monkeypatch, fake_resolve_ctx(FakeGenerator(), image_max_reference_images=0))
        client, _, _, queue = _setup_generate_env(tmp_path, monkeypatch, db_factory, project_overrides=proj, script=scr)
        with client:
            result = client.post(f"/api/v1/projects/demo/generate/{route}", json=payload)
        assert result.status_code == 400
        assert result.json()["diagnostic"] == {
            "code": "image_reference_images_exceeded",
            "params": {"model": "gpt-image-2", "count": 1, "limit": 0, "names": excess},
        }
        assert _queued(queue) == []

    @pytest.mark.parametrize("previous_state", ["active-pending", "available"])
    def test_storyboard_counts_active_or_available_previous_image_against_limit(
        self, tmp_path, monkeypatch, db_factory, previous_state
    ):
        scr = _default_script()
        scr["segments"][1]["products_in_shot"] = ["保温杯"]
        if previous_state == "active-pending":
            scr["segments"][0]["generated_assets"] = {}
        use_image_admission_context(monkeypatch, fake_resolve_ctx(FakeGenerator(), image_max_reference_images=4))
        client, _, project_path, queue = _setup_generate_env(tmp_path, monkeypatch, db_factory, script=scr)
        if previous_state == "active-pending":
            (project_path / "storyboards" / "scene_E1S01.png").unlink()
            asyncio.run(
                queue.enqueue_task(
                    user_id="default",
                    project_name="demo",
                    task_type="storyboard",
                    media_type="image",
                    resource_id="E1S01",
                    script_file="episode_1.json",
                    payload={},
                )
            )
        before = len(_queued(queue))
        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/storyboard/E1S02",
                json={"script_file": "episode_1.json", "prompt": "雨夜"},
            )
        assert response.status_code == 400
        assert response.json()["diagnostic"]["params"]["previous_storyboard"] == "E1S01"
        assert len(_queued(queue)) == before

    @pytest.mark.parametrize(
        "previous",
        ["first-shot", "chapter-break", "previous-idle", "available-no-double-count", "shared-path-no-double-count"],
    )
    def test_storyboard_admits_four_planned_references(self, tmp_path, monkeypatch, db_factory, previous):
        proj, scr = _default_project(), _default_script()
        first, target, _ = scr["segments"]
        segment_id = "E1S02"
        enqueue_prev = False
        unlink_prev = False
        if previous == "first-shot":
            segment_id = "E1S01"
            first.update(characters_in_segment=["Alice"], scenes=["祠堂"], props=["玉佩"], products_in_shot=["保温杯"])
        elif previous == "chapter-break":
            target.update(products_in_shot=["保温杯"], segment_break=True)
            enqueue_prev = True
        elif previous == "previous-idle":
            target["products_in_shot"] = ["保温杯"]
            first["generated_assets"] = {}
            unlink_prev = True
        elif previous == "available-no-double-count":
            target.update(products_in_shot=["保温杯"], props=[])
            enqueue_prev = True
        elif previous == "shared-path-no-double-count":
            target["products_in_shot"] = ["保温杯"]
            first["generated_assets"] = {}
            proj["products"]["保温杯"]["reference_images"] = ["storyboards/scene_E1S01.png"]
            enqueue_prev = True

        use_image_admission_context(monkeypatch, fake_resolve_ctx(FakeGenerator(), image_max_reference_images=4))
        client, _, project_path, queue = _setup_generate_env(
            tmp_path, monkeypatch, db_factory, project_overrides=proj, script=scr
        )
        if unlink_prev:
            (project_path / "storyboards" / "scene_E1S01.png").unlink()
        if enqueue_prev:
            asyncio.run(
                queue.enqueue_task(
                    user_id="default",
                    project_name="demo",
                    task_type="storyboard",
                    media_type="image",
                    resource_id="E1S01",
                    script_file="episode_1.json",
                    payload={},
                )
            )
        with client:
            resp = client.post(
                f"/api/v1/projects/demo/generate/storyboard/{segment_id}",
                json={"script_file": "episode_1.json", "prompt": "雨夜"},
            )
        assert resp.status_code == 200, resp.text
        assert any(t["resource_id"] == segment_id for t in _queued(queue))

    def test_video_speech_legacy_narration_and_capability_gates(self, tmp_path, monkeypatch, db_factory):
        """Video admission: pending prompts, narration_delivery invariance & 422, legacy drama/narration, bucket & audio switch errors, route gate."""
        # 1. Pending prompt & pending_authoring -> 409 (must enqueue zero tasks)
        scr_p = _default_script()
        scr_p["segments"][1]["image_prompt"] = None
        scr_p["segments"][0]["video_prompt"] = None
        c1, _, p1, q1 = _setup_generate_env(tmp_path / "p1", monkeypatch, db_factory, script=scr_p)
        with c1:
            assert (
                c1.post(
                    "/api/v1/projects/demo/generate/storyboard/E1S02",
                    json={"script_file": "episode_1.json", "prompt": "x"},
                ).status_code
                == 409
            )
            assert (
                c1.post(
                    "/api/v1/projects/demo/generate/video/E1S01", json={"script_file": "episode_1.json", "prompt": "x"}
                ).status_code
                == 409
            )
            scr_p["segments"][0].update(video_prompt="非空", pending_authoring=True)
            (p1 / "scripts" / "episode_1.json").write_text(json.dumps(scr_p, ensure_ascii=False), encoding="utf-8")
            assert (
                c1.post(
                    "/api/v1/projects/demo/generate/video/E1S01", json={"script_file": "episode_1.json", "prompt": "x"}
                ).status_code
                == 409
            )
            assert _queued(q1) == []

        # 2. Bucket capability error & audio switch unsupported -> 400 (must enqueue zero tasks)
        c3, _, _, q3 = _setup_generate_env(tmp_path / "p3", monkeypatch, db_factory)

        async def _reject_bucket(_p, gt):
            assert gt == "i2v"
            raise BadRequestError("video_capability_missing_i2v", provider="dashscope", model="happyhorse-1.0-r2v")

        async def _reject_audio(_p, _gt):
            raise BadRequestError("video_audio_switch_not_supported", provider="dashscope", model="wan2.7-i2v")

        with c3:
            monkeypatch.setattr(generate, "require_video_bucket_capability", _reject_bucket)
            rb = c3.post(
                "/api/v1/projects/demo/generate/video/E1S01", json={"script_file": "episode_1.json", "prompt": "x"}
            )
            assert rb.status_code == 400
            assert rb.json()["detail"] == i18n_message(
                "video_capability_missing_i2v",
                **make_display_names().apply({"provider": "dashscope", "model": "happyhorse-1.0-r2v"}),
            )
            assert _queued(q3) == []
            monkeypatch.setattr(generate, "require_video_bucket_capability", _noop_precheck)
            monkeypatch.setattr(generate, "require_audio_switch_supported", _reject_audio)
            ra = c3.post(
                "/api/v1/projects/demo/generate/video/E1S01", json={"script_file": "episode_1.json", "prompt": "x"}
            )
            assert ra.status_code == 400
            assert ra.json()["detail"] == i18n_message(
                "video_audio_switch_not_supported",
                **make_display_names().apply({"provider": "dashscope", "model": "wan2.7-i2v"}),
            )
            assert _queued(q3) == []

        # 3. Reference route rejected with 409 guidance even with leftover storyboard (must enqueue zero tasks)
        c4, _, _, q4 = _setup_generate_env(
            tmp_path / "p4", monkeypatch, db_factory, project_overrides={"generation_mode": "reference_video"}
        )
        with c4:
            rr = c4.post(
                "/api/v1/projects/demo/generate/video/E1S01", json={"script_file": "episode_1.json", "prompt": "x"}
            )
            assert rr.status_code == 409
            assert rr.json()["detail"] == i18n_message("video_route_is_reference_video")
            assert _queued(q4) == []

        # 4. Retired narration_delivery field rejected 422; project narration_delivery does not alter queued payload
        c2, _, _, q2 = _setup_generate_env(
            tmp_path / "p2", monkeypatch, db_factory, project_overrides={"narration_delivery": "post_production"}
        )
        with c2:
            for delivery in ("post_production", "use_tts"):
                r = c2.post(
                    "/api/v1/projects/demo/generate/video/E1S01",
                    json={"script_file": "episode_1.json", "prompt": "跑", "narration_delivery": delivery},
                )
                assert r.status_code == 422
            assert _queued(q2) == []
            ok1 = c2.post(
                "/api/v1/projects/demo/generate/video/E1S01",
                json={"script_file": "episode_1.json", "duration_seconds": 5, "prompt": "跑"},
            )
            assert ok1.status_code == 200
            assert "narration_delivery" not in ok1.json()
        p_post = next(t["payload"] for t in _queued(q2) if t["task_id"] == ok1.json()["task_id"])
        assert p_post["duration_seconds"] == 5
        assert "narration_delivery_options" not in p_post

        # 5. Legacy drama (with/without dialogue), legacy narration string prompt, narrator saved-unit admission, grid _first.png
        drama_scr = {
            "episode": 1,
            "content_mode": "drama",
            "scenes": [
                {
                    "scene_id": "E1S01",
                    "image_prompt": {"scene": "旷野"},
                    "video_prompt": {
                        "action": "转身",
                        "camera_motion": "Static",
                        "dialogue": [{"speaker": "Alice", "line": "走"}],
                    },
                    "voiceover": [],
                    "generated_assets": {"storyboard_image": "storyboards/scene_E1S01.png"},
                }
            ],
        }
        c5, _, _p5, _ = _setup_generate_env(
            tmp_path / "p5", monkeypatch, db_factory, project_overrides={"content_mode": "drama"}, script=drama_scr
        )
        with c5:
            assert (
                c5.post(
                    "/api/v1/projects/demo/generate/video/E1S01",
                    json={"script_file": "episode_1.json", "prompt": "转身"},
                ).status_code
                == 200
            )

        # Grid _first.png
        scr_g = _default_script()
        scr_g["segments"][1]["generated_assets"] = {"storyboard_image": "storyboards/scene_E1S02_first.png"}
        c6, _, p6, _ = _setup_generate_env(
            tmp_path / "p6", monkeypatch, db_factory, script=scr_g, register_storyboards=False
        )
        (p6 / "storyboards" / "scene_E1S02_first.png").write_bytes(b"png")
        _register_project_artifacts(p6, _default_project(), scr_g)
        with c6:
            assert (
                c6.post(
                    "/api/v1/projects/demo/generate/video/E1S02",
                    json={"script_file": "episode_1.json", "prompt": "动作"},
                ).status_code
                == 200
            )

    @pytest.mark.parametrize(
        "case",
        [case for case in SPEECH_CONTRACT_CASES if case.generation_mode == "storyboard"],
        ids=lambda c: c.route_id,
    )
    def test_three_storyboard_web_video_entries_return_structured_speech_admission(
        self, tmp_path, monkeypatch, db_factory, case: SpeechContractCase
    ):
        client, _, _, queue = _setup_generate_env(
            tmp_path,
            monkeypatch,
            db_factory,
            project_overrides={"content_mode": case.content_mode, "generation_mode": "storyboard"},
            script=case.script(),
        )
        with client:
            response = client.post(
                "/api/v1/projects/demo/generate/video/E1S01", json={"script_file": "episode_1.json", "prompt": "奔跑"}
            )
        assert response.status_code == 409
        detail = response.json()["detail"]
        problem = detail["problems"][0]
        assert detail["allowed"] is False
        assert detail["unit_id"] == "E1S01"
        assert problem["code"] == "mixed_speech"
        assert problem["action"] == "replan_unit"
        assert [tuple(loc["path"]) for loc in problem["locations"]] == list(case.expected_locations)
        assert _queued(queue) == []

    def test_storyboard_and_video_input_guards_reference_admission_and_no_path_leak(
        self, tmp_path, monkeypatch, db_factory
    ):
        """Unbound script, unregistered/bad storyboard & end-frame paths, dirty/missing script, missing refs/descriptions, and zero path leakage."""
        # 1. Unbound script rejected before storyboard/video validation
        c_ub, _, _, q_ub = _setup_generate_env(
            tmp_path / "ub", monkeypatch, db_factory, project_overrides={"episodes": []}
        )
        with c_ub:
            for ep in ("storyboard/E1S01", "video/E1S01"):
                r = c_ub.post(
                    f"/api/v1/projects/demo/generate/{ep}", json={"script_file": "episode_1.json", "prompt": "x"}
                )
                assert r.status_code == 400
                assert r.json()["detail"] == i18n_message("invalid_script_file", name="「未命名集」的剧本")
        assert _queued(q_ub) == []

        # 2. Unregistered storyboard, non-dict generated_assets, empty generated_assets, invalid storyboard/end-frame paths, missing segment
        c_unreg, _, _, _ = _setup_generate_env(
            tmp_path / "unreg_sb", monkeypatch, db_factory, register_storyboards=False
        )
        with c_unreg:
            r = c_unreg.post(
                "/api/v1/projects/demo/generate/video/E1S01", json={"script_file": "episode_1.json", "prompt": "x"}
            )
            assert r.status_code == 400
            assert r.json()["detail"] == i18n_message("generate_storyboard_first", segment_id="第 1 集 · S01")

        c_v, _, p_v, _ = _setup_generate_env(tmp_path / "paths", monkeypatch, db_factory)
        with c_v:
            # Missing segment 404 even when same-name file exists on disk
            (p_v / "storyboards" / "scene_E1S99.png").write_bytes(b"png")
            assert (
                c_v.post(
                    "/api/v1/projects/demo/generate/video/E1S99", json={"script_file": "episode_1.json", "prompt": "x"}
                ).status_code
                == 404
            )
            assert (
                c_v.post(
                    "/api/v1/projects/demo/generate/storyboard/MISSING",
                    json={"script_file": "episode_1.json", "prompt": "x"},
                ).status_code
                == 404
            )
            assert (
                c_v.post(
                    "/api/v1/projects/demo/generate/storyboard/E1S02",
                    json={"script_file": "episode_1.json", "prompt": ""},
                ).status_code
                == 400
            )
            assert (
                c_v.post(
                    "/api/v1/projects/demo/generate/video/E1S02",
                    json={"script_file": "episode_1.json", "prompt": "   "},
                ).status_code
                == 400
            )

            for bad_ga, expected_key in (
                (["bad"], "generate_storyboard_first"),
                ({}, "generate_storyboard_first"),
                ({"storyboard_image": 123}, "invalid_storyboard_image_path"),
                ({"storyboard_image": "/etc/passwd"}, "invalid_storyboard_image_path"),
                ({"storyboard_image": "../../outside.png"}, "invalid_storyboard_image_path"),
            ):
                s = _default_script()
                s["segments"][0]["generated_assets"] = bad_ga
                (p_v / "scripts" / "episode_1.json").write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
                r = c_v.post(
                    "/api/v1/projects/demo/generate/video/E1S01", json={"script_file": "episode_1.json", "prompt": "x"}
                )
                assert r.status_code == 400
                assert r.json()["detail"] == i18n_message(expected_key, segment_id="第 1 集 · S01")

            # Invalid end-frame path message
            s_ef = _default_script()
            s_ef["segments"][0]["end_frame_image"] = "end_frames/scene_E1S01.png"
            (p_v / "scripts" / "episode_1.json").write_text(json.dumps(s_ef, ensure_ascii=False), encoding="utf-8")
            r_ef = c_v.post(
                "/api/v1/projects/demo/generate/video/E1S01", json={"script_file": "episode_1.json", "prompt": "x"}
            )
            assert r_ef.status_code == 400
            assert r_ef.json()["detail"] == i18n_message("invalid_end_frame_image_path", segment_id="第 1 集 · S01")

            # Dirty script (segments=None) -> 400 fail-fast
            (p_v / "scripts" / "episode_1.json").write_text(
                json.dumps({"episode": 1, "content_mode": "narration", "segments": None}), encoding="utf-8"
            )
            assert (
                c_v.post(
                    "/api/v1/projects/demo/generate/video/E1S01", json={"script_file": "episode_1.json", "prompt": "x"}
                ).status_code
                == 400
            )

            # Missing script on disk -> 404 without path leak
            (p_v / "scripts" / "episode_1.json").unlink()
            for ep in ("storyboard/E1S01", "video/E1S01"):
                r_ms = c_v.post(
                    f"/api/v1/projects/demo/generate/{ep}", json={"script_file": "episode_1.json", "prompt": "x"}
                )
                assert r_ms.status_code == 404
                assert str(tmp_path) not in r_ms.text
                assert "/Users" not in r_ms.text

        # 3. Missing project 404 hides paths across all generate endpoints
        with c_v:
            for url, body in (
                (
                    "/api/v1/projects/missing-proj/generate/storyboard/E1S01",
                    {"script_file": "episode_1.json", "prompt": "x"},
                ),
                (
                    "/api/v1/projects/missing-proj/generate/video/E1S01",
                    {"script_file": "episode_1.json", "prompt": "x"},
                ),
                ("/api/v1/projects/missing-proj/generate/tts/E1S01", {"script_file": "episode_1.json"}),
                ("/api/v1/projects/missing-proj/generate/character/Alice", {"prompt": "x"}),
                ("/api/v1/projects/missing-proj/generate/scene/祠堂", {"prompt": "x"}),
                ("/api/v1/projects/missing-proj/generate/prop/玉佩", {"prompt": "x"}),
                ("/api/v1/projects/missing-proj/generate/product/保温杯", {"prompt": "x"}),
            ):
                r404 = c_v.post(url, json=body)
                assert r404.status_code == 404
                assert "/Users" not in r404.text
                assert "/var" not in r404.text
                assert "/private" not in r404.text

        # 4. Reference admission: unregistered ref, deleted asset, character without sheet, blank asset description, product without sheet OK
        s_ur = _default_script()
        s_ur["segments"][1]["characters_in_segment"] = ["Alice", "李四"]
        c_ra, _, _p_ra, _ = _setup_generate_env(tmp_path / "ra", monkeypatch, db_factory, script=s_ur)
        with c_ra:
            for ep in ("storyboard", "video"):
                r = c_ra.post(
                    f"/api/v1/projects/demo/generate/{ep}/E1S02", json={"script_file": "episode_1.json", "prompt": "x"}
                )
                assert r.status_code == 400
                assert r.json()["detail"] == i18n_message("reference_asset_unregistered", missing_text="李四")

        proj_ns = _default_project()
        proj_ns["characters"]["Alice"]["character_sheet"] = ""
        proj_ns["characters"]["Alice"]["description"] = "   "
        c_ns, _, _, _ = _setup_generate_env(tmp_path / "ns", monkeypatch, db_factory, project_overrides=proj_ns)
        with c_ns:
            r_desc = c_ns.post("/api/v1/projects/demo/generate/character/Alice", headers={"Accept-Language": "zh"})
            assert r_desc.status_code == 400
            assert r_desc.json()["detail"] == "资产「Alice」还没有填写描述，无法生成资产图"
            for ep in ("storyboard", "video"):
                r_sh = c_ns.post(
                    f"/api/v1/projects/demo/generate/{ep}/E1S02", json={"script_file": "episode_1.json", "prompt": "x"}
                )
                assert r_sh.status_code == 400
                assert r_sh.json()["detail"] == i18n_message("reference_asset_missing", missing_text="character: Alice")

        # Product without sheet still enqueues (ADR 0034)
        s_prod = _default_script()
        s_prod["segments"][0]["products_in_shot"] = ["保温杯"]
        c_prod, _, _, _ = _setup_generate_env(tmp_path / "prod", monkeypatch, db_factory, script=s_prod)
        with c_prod:
            assert (
                c_prod.post(
                    "/api/v1/projects/demo/generate/storyboard/E1S01",
                    json={"script_file": "episode_1.json", "prompt": "x"},
                ).status_code
                == 200
            )


@pytest.mark.parametrize("submitted_duration", [None, 6])
def test_end_frame_out_of_range_duration_refused_before_enqueue_and_http(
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
    scr = _default_script()
    scr["segments"][0].update(duration_seconds=8, end_frame_image="end_frames/scene_E1S01.png")
    client, _pm, project_path, queue = _setup_generate_env(
        tmp_path,
        monkeypatch,
        db_factory,
        project_overrides={"video_provider_i2v": "gemini-vertex/veo-3.1-generate-001"},
        script=scr,
    )
    (project_path / "end_frames").mkdir()
    Image.new("RGB", (8, 8)).save(project_path / "end_frames/scene_E1S01.png")
    with client:
        response = client.post(
            "/api/v1/projects/demo/generate/video/E1S01",
            json={"script_file": "episode_1.json", "prompt": "转身", "duration_seconds": submitted_duration},
        )
    assert response.status_code == 422, response.text
    assert "首尾帧" in response.json()["detail"]
    assert _queued(queue) == []
    assert len(http_mock.calls) == 0
