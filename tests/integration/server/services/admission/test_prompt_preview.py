"""Integration tests for prompt_preview against real ProjectManager."""

import asyncio
from pathlib import Path
from typing import Any, cast

import pytest

from lib.artifacts.artifact_manifest import ArtifactKey
from lib.backends.image_errors import ImageCapabilityError
from lib.i18n import _
from lib.infra.api_errors import BadRequestError
from lib.project.project_manager import ProjectManager
from server.services.admission import prompt_preview
from server.services.tasks import generation_tasks
from tests.factories import make_display_names, make_video_request_facts
from tests.fakes import (
    use_generation_context,
    use_image_admission_context,
    use_project_manager,
    use_video_thumbnail_extractor,
)
from tests.integration.server.services.tasks.generation_tasks_support import (
    FakeGenerator,
    async_return,
    fake_resolve_ctx,
    mutate_project_json,
    mutate_script_json,
    register_stale_visual_claim,
    seed_real_storyboard,
    seed_real_task_project,
    skip_artifact_registration,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")

ITEM_ID = "E1S02"
CONTENT_MODES = ["narration", "drama", "ad"]
STRUCTURED_IMAGE_PROMPT = {
    "scene": "在雨夜街道",
    "composition": {"shot_type": "Medium Shot", "lighting": "暖光", "ambiance": "薄雾"},
}
STRUCTURED_VIDEO_PROMPT = {"action": "撑伞走过", "camera_motion": "Static", "ambiance_audio": "雨声"}


def _seed_mode_project(
    tmp_path: Path, content_mode: str, *, with_storyboard: bool = False
) -> tuple[ProjectManager, Path]:
    if content_mode == "drama":
        pm, p = seed_real_task_project(
            tmp_path,
            register_sheets=True,
            project_overrides={"content_mode": "drama"},
            script_override={
                "episode": 1,
                "content_mode": "drama",
                "scenes": [
                    {
                        "scene_id": ITEM_ID,
                        "duration_seconds": 4,
                        "segment_break": False,
                        "characters_in_scene": ["Alice"],
                        "scenes": ["祠堂"],
                        "props": [],
                        "image_prompt": dict(STRUCTURED_IMAGE_PROMPT),
                        "video_prompt": dict(STRUCTURED_VIDEO_PROMPT),
                        "utterances": [
                            {"kind": "voiceover", "speaker": None, "text": "那是命运的开端。"},
                            {"kind": "dialogue", "speaker": "Alice", "text": "你来了。"},
                        ],
                    }
                ],
            },
        )
        mutate_project_json(p, lambda proj: proj["characters"]["Alice"].update(voice_style="低沉沙哑"))
    elif content_mode == "ad":
        pm, p = seed_real_task_project(
            tmp_path,
            project_overrides={"content_mode": "ad"},
            script_override={
                "episode": 1,
                "content_mode": "ad",
                "shots": [
                    {
                        "shot_id": "E1S01",
                        "section": "hook",
                        "duration_seconds": 4,
                        "voiceover_text": "开场",
                        "characters_in_shot": ["Alice"],
                        "scenes": ["祠堂"],
                        "props": [],
                        "products_in_shot": [],
                        "image_prompt": "氛围开场",
                    },
                    {
                        "shot_id": ITEM_ID,
                        "section": "product_reveal",
                        "duration_seconds": 4,
                        "voiceover_text": "商品亮相",
                        "characters_in_shot": ["Alice"],
                        "scenes": ["祠堂"],
                        "props": [],
                        "products_in_shot": ["保温杯"],
                        "image_prompt": dict(STRUCTURED_IMAGE_PROMPT),
                        "video_prompt": dict(STRUCTURED_VIDEO_PROMPT),
                    },
                ],
            },
            register_sheets=True,
        )
        (p / "products" / "保温杯.png").write_bytes(b"png")
        mutate_project_json(p, lambda proj: proj["products"]["保温杯"].update(product_sheet="products/保温杯.png"))
        register_stale_visual_claim(p, ArtifactKey.asset_sheet("product", "保温杯"), "products/保温杯.png")
    else:
        pm, p = seed_real_task_project(tmp_path, register_sheets=True)
        mutate_script_json(
            p,
            lambda s: s["segments"][1].update(
                image_prompt=dict(STRUCTURED_IMAGE_PROMPT),
                video_prompt={**STRUCTURED_VIDEO_PROMPT, "dialogue": [{"speaker": "Alice", "line": "hello"}]},
                novel_text="旁白正文",
            ),
        )

    if with_storyboard:
        (p / "storyboards" / f"scene_{ITEM_ID}.png").write_bytes(b"png")
        seed_real_storyboard(p, ITEM_ID)
    return pm, p


def _seed_eight_refs(tmp_path: Path) -> tuple[ProjectManager, Path]:
    pm, p = seed_real_task_project(tmp_path, register_sheets=True)
    extra = ["配角1", "配角2", "配角3", "配角4", "配角5"]
    for name in extra:
        (p / "characters" / f"{name}.png").write_bytes(b"png")
    mutate_project_json(
        p,
        lambda proj: [
            proj["characters"].__setitem__(n, {"description": n, "character_sheet": f"characters/{n}.png"})
            for n in extra
        ],
    )
    for name in extra:
        register_stale_visual_claim(p, ArtifactKey.asset_sheet("character", name), f"characters/{name}.png")
    mutate_script_json(
        p,
        lambda s: s["segments"][1].update(
            characters_in_segment=["Alice", *extra],
            image_prompt={
                "scene": "@[Alice]握着@[玉佩]立在@[祠堂]门口",
                "composition": {"shot_type": "Medium Shot", "lighting": "暖光", "ambiance": "薄雾"},
            },
        ),
    )
    return pm, p


def _mutate_item(project_path: Path, fn) -> None:
    def _apply(script: dict) -> None:
        items, id_field, _kind = generation_tasks.resolve_items(script)
        item = next(c for c in items if str(c.get(id_field)) == ITEM_ID)
        fn(item)

    mutate_script_json(project_path, _apply)


def _wire_execution(
    monkeypatch, pm: ProjectManager, generator: FakeGenerator, *, register_artifacts: bool = False
) -> None:
    use_project_manager(monkeypatch, pm)
    use_generation_context(monkeypatch, fake_resolve_ctx(generator))
    use_video_thumbnail_extractor(monkeypatch, async_return(None))
    if not register_artifacts:
        skip_artifact_registration(monkeypatch)


class TestPreviewMatchesExecution:
    @pytest.mark.parametrize("content_mode", CONTENT_MODES)
    async def test_storyboard_and_video_prompts_are_verbatim_and_idempotent(self, tmp_path, monkeypatch, content_mode):
        """Structured & text-form image/video previews match worker prompts verbatim and do not duplicate on re-render."""
        pm, p = _seed_mode_project(tmp_path / "struct", content_mode, with_storyboard=True)
        gen = FakeGenerator()
        _wire_execution(monkeypatch, pm, gen)

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        await generation_tasks.execute_storyboard_task(
            "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": STRUCTURED_IMAGE_PROMPT}
        )
        await generation_tasks.execute_video_task("demo", ITEM_ID, {"script_file": "episode_1.json"})
        assert preview.storyboard_image.text == gen.image_calls[0]["prompt"]
        assert preview.video.text == gen.video_calls[0]["prompt"]

        # Re-rendering preview output as text-form is idempotent (no duplicate injections)
        img_seed, vid_seed = preview.storyboard_image.text, preview.video.text
        _mutate_item(p, lambda it: it.update(image_prompt=img_seed, video_prompt=vid_seed))
        again = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        assert again.storyboard_image.text == img_seed
        assert again.video.text == vid_seed

        # Plain text-form body matches execution verbatim (including drama utterance injection)
        img_body = "一条被雨水打湿的老街，霓虹反射在积水上"
        vid_body = "镜头缓缓推近，雨水顺着伞沿滑落"
        _mutate_item(p, lambda it: it.update(image_prompt=img_body, video_prompt=vid_body))
        gen.image_calls.clear()
        gen.video_calls.clear()
        txt_preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        await generation_tasks.execute_storyboard_task(
            "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": img_body}
        )
        await generation_tasks.execute_video_task("demo", ITEM_ID, {"script_file": "episode_1.json"})
        assert txt_preview.storyboard_image.is_text_form
        assert txt_preview.video.is_text_form
        assert txt_preview.storyboard_image.text == gen.image_calls[0]["prompt"]
        assert f"\n\n{img_body}\n\nAvoid: 水印、多余文字、Logo" in (txt_preview.storyboard_image.text or "")
        assert txt_preview.video.text == gen.video_calls[0]["prompt"]
        assert (txt_preview.video.text or "").startswith(vid_body)
        if content_mode == "drama":
            assert (txt_preview.video.text or "").count("Line: 你来了。") == 1
            assert (txt_preview.video.text or "").count("Voice_Style: 低沉沙哑") == 1
            assert "那是命运的开端。" not in (txt_preview.video.text or "")

    async def test_reference_numbering_covers_previous_storyboard_and_mentions_and_is_read_only(
        self, tmp_path, monkeypatch
    ):
        pm, p = _seed_mode_project(tmp_path, "narration")
        seed_real_storyboard(p, "E1S01")
        _mutate_item(
            p,
            lambda it: it.update(
                image_prompt={
                    **STRUCTURED_IMAGE_PROMPT,
                    "scene": "@[Alice]站在@[祠堂]门口，手里握着@[玉佩]，身后是@[无名路人]",
                }
            ),
        )
        gen = FakeGenerator()
        _wire_execution(monkeypatch, pm, gen)
        manifest_before = (p / ".arcreel_artifacts.json").read_bytes()

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        assert gen.image_calls == []
        assert gen.video_calls == []
        assert (p / ".arcreel_artifacts.json").read_bytes() == manifest_before
        assert preview.storyboard_image.previous_storyboard == "E1S01"
        assert preview.storyboard_image.reference_count == 4
        assert (
            "Reference_Images: 图1为角色参考图；图2为场景参考图；图3为道具参考图；图4为上一分镜图，只参考构图与色调。\n"
            "Scene: 图1站在图2门口，手里握着图3，身后是无名路人\n"
        ) in (preview.storyboard_image.text or "")

        await generation_tasks.execute_storyboard_task(
            "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": "ignored"}
        )
        assert preview.storyboard_image.text == gen.image_calls[0]["prompt"]


class TestPreviewReferenceLimitAndUnavailableSides:
    async def test_reference_limit_matches_worker_and_handles_within_limit_or_unresolvable_lane(
        self, tmp_path, monkeypatch
    ):
        pm, p = _seed_eight_refs(tmp_path)
        gen = FakeGenerator(p)
        _wire_execution(monkeypatch, pm, gen, register_artifacts=True)

        # Over limit matches worker error code & params
        limited = fake_resolve_ctx(gen, image_max_reference_images=7)
        use_generation_context(monkeypatch, limited)
        use_image_admission_context(monkeypatch, limited)
        over = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        with pytest.raises(ImageCapabilityError) as exc:
            await generation_tasks.execute_storyboard_task(
                "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": "q"}
            )
        assert (
            over.storyboard_image.unavailable,
            over.storyboard_image.unavailable_params,
            over.storyboard_image.reference_count,
        ) == (
            exc.value.code,
            exc.value.params,
            8,
        )
        assert not gen.image_calls

        # Within limit & unresolvable lane both render cleanly with no warnings
        def _fail_ctx(*_a, **_kw):
            raise RuntimeError("no image provider")

        for ctx_fn in (fake_resolve_ctx(gen, image_max_reference_images=8), _fail_ctx):

            async def _resolve(*a, _fn=ctx_fn, **kw):
                res = _fn(*a, **kw)
                return await res if asyncio.iscoroutine(res) else res

            use_image_admission_context(monkeypatch, _resolve)
            ok = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
            assert ok.storyboard_image.text is not None
            assert "图8为道具参考图。" in ok.storyboard_image.text
            assert ok.storyboard_image.warnings == ()

    async def test_unavailable_states_gaps_localization_and_unknown_item(self, tmp_path, monkeypatch):
        from server.routers.projects.projects import preview_script_item_prompts

        pm, p = _seed_mode_project(tmp_path, "narration")
        gen = FakeGenerator()
        _wire_execution(monkeypatch, pm, gen)

        # Pending image prompt + unregistered ref reported together
        _mutate_item(p, lambda it: it.update(image_prompt=None, characters_in_segment=["Alice", "未登记角色"]))
        res = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        assert res.storyboard_image.unavailable == "script_prompt_pending"
        gaps = res.storyboard_image.unavailable_params["gaps"]
        assert isinstance(gaps, list)
        assert [g["code"] for g in gaps] == [
            "script_prompt_pending",
            "reference_asset_unregistered",
        ]

        # Video pending (None / absent), blank, malformed image prompt
        _mutate_item(
            p,
            lambda it: it.update(
                image_prompt=dict(STRUCTURED_IMAGE_PROMPT), characters_in_segment=["Alice"], video_prompt=None
            ),
        )
        assert (
            await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        ).video.unavailable == prompt_preview.UNAVAILABLE_PENDING
        _mutate_item(p, lambda it: it.pop("video_prompt", None))
        assert (
            await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        ).video.unavailable == prompt_preview.UNAVAILABLE_PENDING
        _mutate_item(p, lambda it: it.update(video_prompt="   "))
        assert (
            await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        ).video.unavailable == prompt_preview.UNAVAILABLE_MISSING
        _mutate_item(p, lambda it: it.update(image_prompt={"composition": {}}))
        assert (
            await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        ).storyboard_image.unavailable == prompt_preview.UNAVAILABLE_INVALID

        # Refused generation inputs match worker & route localization preserves gaps
        _mutate_item(
            p,
            lambda it: it.update(
                image_prompt=dict(STRUCTURED_IMAGE_PROMPT),
                video_prompt=dict(STRUCTURED_VIDEO_PROMPT),
                characters_in_segment=["Alice", "Bob"],
            ),
        )
        (p / "props" / "玉佩.png").unlink()
        refused_preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        with pytest.raises(BadRequestError) as refused:
            await generation_tasks.execute_storyboard_task(
                "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": STRUCTURED_IMAGE_PROMPT}
            )
        assert refused_preview.storyboard_image.unavailable == "reference_asset_unregistered"
        assert refused_preview.storyboard_image.unavailable_params == refused.value.params
        assert refused_preview.video.text
        assert not gen.image_calls

        _mutate_item(p, lambda it: it.update(characters_in_segment=["Alice"]))
        route_payload = await preview_script_item_prompts(
            "demo",
            ITEM_ID,
            lambda key, **params: _(key, locale="zh", **params),
            make_display_names("zh"),
            script_file="episode_1.json",
        )
        assert route_payload["storyboard_image"]["unavailable_code"] == "reference_asset_missing"
        assert (
            route_payload["storyboard_image"]["unavailable"] == "道具「玉佩」缺少可用资产图；请先在对应资产页生成资产图"
        )
        assert route_payload["storyboard_image"]["gaps"] == [
            {"code": "reference_asset_missing", "asset_type": "prop", "name": "玉佩"}
        ]

        with pytest.raises(prompt_preview.ScriptItemNotFound):
            await prompt_preview.preview_item_prompts("demo", "episode_1.json", "E9S99")


class TestPromptPreviewTool:
    async def _call(self, pm: ProjectManager, project_path: Path, **kwargs):
        from server.services.project.orientation import PromptPreviewRequest, get_prompt_preview
        from server.services.runtime import CallerContext, ProjectScope, Services, ToolRequest

        if "item_id" in kwargs:
            kwargs["target_id"] = kwargs.pop("item_id")
        request = PromptPreviewRequest(
            **{"target_type": "script_item", "script": "episode_1.json", "target_id": ITEM_ID, **kwargs}
        )
        return await get_prompt_preview(
            ToolRequest(request),
            ProjectScope(project_name="demo", data_root=project_path.parent),
            CallerContext(user_id="default", source="mcp"),
            Services(projects=pm, workflow_planner=cast(Any, None), capabilities=cast(Any, None)),
        )

    async def test_mcp_tool_parity_limits_validation_and_reference_units(
        self, tmp_path, monkeypatch, set_video_request_facts
    ):
        from pydantic import ValidationError

        from lib.script.reference_video.request_projection import project_reference_unit_request
        from server.services.admission.reference_prompt_preview import render_reference_prompt_preview

        # Parity with service, unknown item, bare-filename validation
        pm, p = _seed_mode_project(tmp_path / "drama", "drama")
        _wire_execution(monkeypatch, pm, FakeGenerator())
        outcome = await self._call(pm, p)
        expected = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        assert outcome.problem is None
        assert outcome.value is not None
        assert outcome.value.prompts["storyboard_image"] == expected.storyboard_image
        assert outcome.value.prompts["video"] == expected.video
        assert (await self._call(pm, p, item_id="E9S99")).problem.code == "item_not_found"
        with pytest.raises(ValidationError, match="纯文件名"):
            await self._call(pm, p, script="../other/episode_1.json")

        # Agent preview matches worker over-limit error
        pm8, p8 = _seed_eight_refs(tmp_path / "eight")
        gen8 = FakeGenerator(p8)
        _wire_execution(monkeypatch, pm8, gen8, register_artifacts=True)
        lane = fake_resolve_ctx(gen8, image_max_reference_images=7)
        use_generation_context(monkeypatch, lane)
        use_image_admission_context(monkeypatch, lane)
        p8_out = await self._call(pm8, p8)
        with pytest.raises(ImageCapabilityError) as err8:
            await generation_tasks.execute_storyboard_task(
                "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": "q"}
            )
        assert (
            p8_out.value.prompts["storyboard_image"].unavailable == err8.value.code == "image_reference_images_exceeded"
        )

        # Reference unit matches shared renderer, ignores residual storyboard items, and rejects stray units in storyboard mode
        pm_r, p_r = _seed_mode_project(tmp_path / "ref", "drama")
        unit = {"unit_id": "E1U01", "text": "A tree sways in the breeze.", "duration_seconds": 8}
        mutate_script_json(p_r, lambda s: s.update(video_units=[unit]))
        _wire_execution(monkeypatch, pm_r, FakeGenerator())
        assert (await self._call(pm_r, p_r, item_id="E1U01")).problem.code == "item_not_found"

        mutate_project_json(p_r, lambda proj: proj.update(generation_mode="reference_video"))
        set_video_request_facts(make_video_request_facts(route="reference_video"))
        ref_out = await self._call(pm_r, p_r, item_id="E1U01")
        assert ref_out.problem is None
        assert ref_out.value is not None
        proj_dict, scr_dict = pm_r.load_project("demo"), pm_r.load_script("demo", "episode_1.json")
        projection = await project_reference_unit_request(
            project=proj_dict, script=scr_dict, unit=unit, project_path=p_r
        )
        shared = await asyncio.to_thread(
            render_reference_prompt_preview,
            project=proj_dict,
            unit=unit,
            project_path=p_r,
            projection=projection,
            translate=lambda key, **params: key,
            names=make_display_names(),
        )
        assert ref_out.value.prompts["video"].text == shared["text"]
        assert ref_out.value.prompts["storyboard_image"].unavailable == "storyboard_script_required"

        # Ad product gap in reference_video mode
        pm_ad, p_ad = _seed_mode_project(tmp_path / "ref-ad", "ad")
        (p_ad / "products" / "保温杯.png").unlink()
        mutate_project_json(p_ad, lambda proj: proj.update(generation_mode="reference_video"))
        mutate_script_json(p_ad, lambda _s: None)
        (p_ad / "scripts" / "episode_1.json").write_text(
            '{"episode": 1, "content_mode": "ad", "video_units": [{"unit_id": "E1U01", "text": "@[保温杯] 放在桌上。", "duration_seconds": 8}]}',
            encoding="utf-8",
        )
        item_preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", "E1U01", projects=pm_ad)
        assert item_preview.video.unavailable == "reference_asset_missing"
        assert item_preview.video.unavailable_params["gaps"] == [
            {"code": "reference_asset_missing", "asset_type": "product", "name": "保温杯"}
        ]
