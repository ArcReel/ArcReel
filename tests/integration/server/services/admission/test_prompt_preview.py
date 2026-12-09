"""Tests for prompt_preview."""

from pathlib import Path
from typing import Any, cast

import pytest

from lib.backends.image_errors import ImageCapabilityError
from lib.infra.api_errors import BadRequestError
from lib.project.project_manager import ProjectManager
from server.services.admission import prompt_preview
from server.services.tasks import generation_tasks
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
    seed_ad_task_project,
    seed_current_storyboard,
    seed_eight_reference_project,
    seed_real_task_project,
    skip_artifact_registration,
)

pytestmark = pytest.mark.usefixtures("bound_db_factory")

ITEM_ID = "E1S02"

STRUCTURED_IMAGE_PROMPT = {
    "scene": "在雨夜街道",
    "composition": {"shot_type": "Medium Shot", "lighting": "暖光", "ambiance": "薄雾"},
}
STRUCTURED_VIDEO_PROMPT = {
    "action": "撑伞走过",
    "camera_motion": "Static",
    "ambiance_audio": "雨声",
}


def _seed_drama(tmp_path: Path) -> tuple[ProjectManager, Path]:
    """drama 项目：条目携带有序 utterances，角色资产带非空 voice_style。"""
    drama_script = {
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
                "image_prompt": STRUCTURED_IMAGE_PROMPT,
                "video_prompt": STRUCTURED_VIDEO_PROMPT,
                "utterances": [
                    {"kind": "voiceover", "speaker": None, "text": "那是命运的开端。"},
                    {"kind": "dialogue", "speaker": "Alice", "text": "你来了。"},
                ],
            }
        ],
    }
    pm, project_path = seed_real_task_project(
        tmp_path,
        project_overrides={"content_mode": "drama"},
        script=drama_script,
        register_sheets=True,
    )
    mutate_project_json(project_path, lambda p: p["characters"]["Alice"].__setitem__("voice_style", "低沉沙哑"))
    return pm, project_path


def _seed_for(content_mode: str, tmp_path: Path) -> tuple[ProjectManager, Path]:
    if content_mode == "drama":
        return _seed_drama(tmp_path)
    if content_mode == "ad":
        pm, project_path = seed_ad_task_project(tmp_path, with_sheet=True)

        def _set_ad_prompts(script: dict) -> None:
            shot = script["shots"][1]
            shot["image_prompt"] = STRUCTURED_IMAGE_PROMPT
            shot["video_prompt"] = STRUCTURED_VIDEO_PROMPT

        mutate_script_json(project_path, _set_ad_prompts)
        return pm, project_path
    pm, project_path = seed_real_task_project(tmp_path, register_sheets=True)

    def _set_narration_prompts(script: dict) -> None:
        segment = script["segments"][1]
        segment["image_prompt"] = STRUCTURED_IMAGE_PROMPT
        segment["video_prompt"] = {**STRUCTURED_VIDEO_PROMPT, "dialogue": [{"speaker": "Alice", "line": "hello"}]}
        segment["novel_text"] = "旁白正文"

    mutate_script_json(project_path, _set_narration_prompts)
    return pm, project_path


def _mutate_item(project_path: Path, mutate) -> None:
    def _apply(script: dict) -> None:
        items, id_field, _kind = generation_tasks.resolve_items(script)
        item = next(candidate for candidate in items if str(candidate.get(id_field)) == ITEM_ID)
        mutate(item)

    mutate_script_json(project_path, _apply)


def _patch_execution(
    monkeypatch, pm: ProjectManager, generator: FakeGenerator, *, register_artifacts: bool = False
) -> None:
    use_project_manager(monkeypatch, pm)
    use_generation_context(monkeypatch, fake_resolve_ctx(generator))
    use_video_thumbnail_extractor(monkeypatch, async_return(None))
    if not register_artifacts:
        skip_artifact_registration(monkeypatch)


CONTENT_MODES = ["narration", "drama", "ad"]


class TestPreviewMatchesExecution:
    """预览文本与执行期实际发出的提示词逐字一致。"""

    @pytest.mark.parametrize("content_mode", CONTENT_MODES)
    async def test_storyboard_image_prompt_is_verbatim(self, tmp_path, monkeypatch, content_mode):
        pm, _project_path = _seed_for(content_mode, tmp_path)
        generator = FakeGenerator()
        _patch_execution(monkeypatch, pm, generator)

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        await generation_tasks.execute_storyboard_task(
            "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": STRUCTURED_IMAGE_PROMPT}
        )

        assert preview.storyboard_image.unavailable is None
        assert preview.storyboard_image.text == generator.image_calls[0]["prompt"]
        assert "在雨夜街道" in (preview.storyboard_image.text or "")

    @pytest.mark.parametrize("content_mode", CONTENT_MODES)
    async def test_video_prompt_is_verbatim(self, tmp_path, monkeypatch, content_mode):
        pm, project_path = _seed_for(content_mode, tmp_path)
        (project_path / "storyboards" / f"scene_{ITEM_ID}.png").write_bytes(b"png")
        seed_current_storyboard(project_path, ITEM_ID)
        generator = FakeGenerator()
        _patch_execution(monkeypatch, pm, generator)

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        await generation_tasks.execute_video_task("demo", ITEM_ID, {"script_file": "episode_1.json"})

        assert preview.video.unavailable is None
        assert preview.video.text == generator.video_calls[0]["prompt"]
        assert "撑伞走过" in (preview.video.text or "")

    async def test_drama_text_form_video_prompt_keeps_utterance_speech(self, tmp_path, monkeypatch):
        """文本形态不承载台词：发声序列仍由 utterances 决定，渲染层照常注入。"""
        pm, project_path = _seed_drama(tmp_path)
        _mutate_item(project_path, lambda item: item.__setitem__("video_prompt", "镜头缓缓推近，雨水顺着伞沿滑落"))
        (project_path / "storyboards" / f"scene_{ITEM_ID}.png").write_bytes(b"png")
        seed_current_storyboard(project_path, ITEM_ID)
        generator = FakeGenerator()
        _patch_execution(monkeypatch, pm, generator)

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        await generation_tasks.execute_video_task("demo", ITEM_ID, {"script_file": "episode_1.json"})

        text = preview.video.text
        assert text is not None
        assert preview.video.unavailable is None
        assert preview.video.is_text_form
        assert text.startswith("镜头缓缓推近，雨水顺着伞沿滑落")
        assert text.count("Line: 你来了。") == 1
        assert text.count("Voice_Style: 低沉沙哑") == 1
        assert "那是命运的开端。" not in text
        assert text == generator.video_calls[0]["prompt"]

    @pytest.mark.parametrize("content_mode", CONTENT_MODES)
    async def test_text_form_image_prompt_is_the_prompt_body(self, tmp_path, monkeypatch, content_mode):
        """文本形态的分镜图提示词就是提示词主体，渲染层只注入项目风格与反向约束。"""
        body = "一条被雨水打湿的老街，霓虹反射在积水上"
        pm, project_path = _seed_for(content_mode, tmp_path)
        _mutate_item(project_path, lambda item: item.__setitem__("image_prompt", body))
        generator = FakeGenerator()
        _patch_execution(monkeypatch, pm, generator)

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        await generation_tasks.execute_storyboard_task(
            "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": body}
        )

        text = preview.storyboard_image.text
        assert text is not None
        assert preview.storyboard_image.unavailable is None
        assert preview.storyboard_image.is_text_form
        assert text.startswith("Style: Anime\nVisual style: cinematic\nReference_Images: 图1")
        assert f"\n\n{body}\n\nAvoid: 水印、多余文字、Logo" in text
        assert text == generator.image_calls[0]["prompt"]

    async def test_reference_numbering_covers_the_previous_storyboard_and_mentions(self, tmp_path, monkeypatch):
        """预览与执行读同一份参考图装配：上一分镜图占最后一个序位，正文里的 @[登记名] 换成对应的图N。"""
        pm, project_path = _seed_for("narration", tmp_path)
        seed_current_storyboard(project_path, "E1S01")
        prompt = {
            **STRUCTURED_IMAGE_PROMPT,
            "scene": "@[Alice]站在@[祠堂]门口，手里握着@[玉佩]，身后是@[无名路人]",
        }
        _mutate_item(project_path, lambda item: item.__setitem__("image_prompt", prompt))
        generator = FakeGenerator()
        _patch_execution(monkeypatch, pm, generator)

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        await generation_tasks.execute_storyboard_task(
            "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": prompt}
        )

        assert preview.storyboard_image.previous_storyboard == "E1S01"
        assert preview.storyboard_image.reference_count == 4
        text = preview.storyboard_image.text
        assert text is not None
        assert (
            "Reference_Images: 图1为角色参考图；图2为场景参考图；图3为道具参考图；图4为上一分镜图，只参考构图与色调。\n"
            "Scene: 图1站在图2门口，手里握着图3，身后是无名路人\n"
        ) in text
        assert text == generator.image_calls[0]["prompt"]

    @pytest.mark.parametrize("content_mode", CONTENT_MODES)
    async def test_text_form_video_prompt_is_the_prompt_body(self, tmp_path, monkeypatch, content_mode):
        """视频侧同理：文本形态正文领先，逐字等于执行期实发文本。"""
        body = "镜头缓缓推近，雨水顺着伞沿滑落"
        pm, project_path = _seed_for(content_mode, tmp_path)
        _mutate_item(project_path, lambda item: item.__setitem__("video_prompt", body))
        (project_path / "storyboards" / f"scene_{ITEM_ID}.png").write_bytes(b"png")
        seed_current_storyboard(project_path, ITEM_ID)
        generator = FakeGenerator()
        _patch_execution(monkeypatch, pm, generator)

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        await generation_tasks.execute_video_task("demo", ITEM_ID, {"script_file": "episode_1.json"})

        text = preview.video.text
        assert text is not None
        assert preview.video.unavailable is None
        assert preview.video.is_text_form
        assert text.startswith(body)
        assert text == generator.video_calls[0]["prompt"]

    async def test_rendering_a_preview_text_again_does_not_duplicate_injections(self, tmp_path, monkeypatch):
        """结构化 → 文本以当前渲染结果为初值：再渲染一次不叠出第二份风格与反向约束。"""
        pm, project_path = _seed_for("narration", tmp_path)
        _patch_execution(monkeypatch, pm, FakeGenerator())

        structured = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        seed = structured.storyboard_image.text
        assert seed is not None
        _mutate_item(project_path, lambda item: item.__setitem__("image_prompt", seed))
        as_text = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)

        assert as_text.storyboard_image.text == seed

    @pytest.mark.parametrize("content_mode", CONTENT_MODES)
    async def test_rendering_a_preview_video_text_again_does_not_duplicate_injections(
        self, tmp_path, monkeypatch, content_mode
    ):
        """视频侧同理：drama 的 Voice_Profiles / Dialogue 声明段已在正文里时不再追加第二份。"""
        pm, project_path = _seed_for(content_mode, tmp_path)
        _patch_execution(monkeypatch, pm, FakeGenerator())

        structured = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        seed = structured.video.text
        assert seed is not None
        _mutate_item(project_path, lambda item: item.__setitem__("video_prompt", seed))
        as_text = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)

        assert as_text.video.text == seed


class TestPreviewMatchesReferenceLimit:
    """预览与执行按同一上限准入。"""

    async def test_preview_and_worker_report_the_same_over_limit_problem(self, tmp_path, monkeypatch):
        pm, project_path = seed_eight_reference_project(tmp_path)
        generator = FakeGenerator(project_path)
        _patch_execution(monkeypatch, pm, generator, register_artifacts=True)
        limited_lane = fake_resolve_ctx(generator, image_max_reference_images=7)
        use_generation_context(monkeypatch, limited_lane)
        use_image_admission_context(monkeypatch, limited_lane)

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        with pytest.raises(ImageCapabilityError) as exc:
            await generation_tasks.execute_storyboard_task(
                "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": "queued prompt"}
            )
        assert preview.storyboard_image.unavailable == exc.value.code
        assert preview.storyboard_image.unavailable_params == exc.value.params
        assert preview.storyboard_image.reference_count == 8
        assert not generator.image_calls

    async def test_preview_within_the_limit_carries_no_warning(self, tmp_path, monkeypatch):
        pm, project_path = seed_eight_reference_project(tmp_path)
        generator = FakeGenerator(project_path)
        _patch_execution(monkeypatch, pm, generator, register_artifacts=True)
        use_image_admission_context(monkeypatch, fake_resolve_ctx(generator, image_max_reference_images=8))

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)

        assert preview.storyboard_image.text is not None
        assert "图8为道具参考图。" in preview.storyboard_image.text
        assert preview.storyboard_image.warnings == ()

    async def test_preview_without_a_resolvable_lane(self, tmp_path, monkeypatch):
        """凭证缺失等解析失败只让预览退回不裁剪，仍渲染出提示词。"""
        pm, _project_path = seed_eight_reference_project(tmp_path)
        use_project_manager(monkeypatch, pm)

        async def _unresolvable(*_args, **_kwargs):
            raise RuntimeError("no image provider configured")

        use_image_admission_context(monkeypatch, _unresolvable)

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)

        assert preview.storyboard_image.text is not None
        assert "图8为道具参考图。" in preview.storyboard_image.text
        assert preview.storyboard_image.warnings == ()


class TestPreviewIsReadOnly:
    async def test_preview_calls_no_provider_and_writes_no_manifest(self, tmp_path, monkeypatch):
        pm, project_path = _seed_for("ad", tmp_path)
        (project_path / "storyboards" / f"scene_{ITEM_ID}.png").write_bytes(b"png")
        seed_current_storyboard(project_path, ITEM_ID)
        generator = FakeGenerator()
        _patch_execution(monkeypatch, pm, generator)
        manifest = project_path / ".arcreel_artifacts.json"
        manifest_before = manifest.read_bytes()

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)

        assert preview.storyboard_image.text
        assert preview.video.text
        assert preview.video.unavailable is None
        assert generator.image_calls == []
        assert generator.video_calls == []
        assert manifest.read_bytes() == manifest_before


class TestPreviewUnavailableSides:
    async def test_pending_image_prompt_reports_reference_gaps_together(self, tmp_path, monkeypatch):
        pm, project_path = _seed_for("narration", tmp_path)

        def _break_item(item: dict) -> None:
            item["image_prompt"] = None
            item["characters_in_segment"] = ["Alice", "未登记角色"]

        _mutate_item(project_path, _break_item)
        _patch_execution(monkeypatch, pm, FakeGenerator())

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)

        assert preview.storyboard_image.unavailable == "script_prompt_pending"
        gaps = preview.storyboard_image.unavailable_params["gaps"]
        assert isinstance(gaps, list)
        assert [gap["code"] for gap in gaps] == ["script_prompt_pending", "reference_asset_unregistered"]

    async def test_pending_prompt_reports_that_side_only(self, tmp_path, monkeypatch):
        """机械转换写下的 ``None`` 与根本没有该字段的存量条目都是待生成：另一侧照常渲染。"""
        pm, project_path = _seed_for("narration", tmp_path)
        _mutate_item(project_path, lambda item: item.__setitem__("video_prompt", None))
        _patch_execution(monkeypatch, pm, FakeGenerator())

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        assert preview.video.text is None
        assert preview.video.unavailable == prompt_preview.UNAVAILABLE_PENDING
        assert preview.storyboard_image.text

        _mutate_item(project_path, lambda item: item.pop("video_prompt", None))
        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        assert preview.video.unavailable == prompt_preview.UNAVAILABLE_PENDING

    @pytest.mark.parametrize(
        ("field", "value", "side", "expected_code"),
        [
            pytest.param("video_prompt", "   ", "video", prompt_preview.UNAVAILABLE_MISSING, id="blank-video"),
            pytest.param(
                "image_prompt",
                {"composition": {}},
                "storyboard_image",
                prompt_preview.UNAVAILABLE_INVALID,
                id="malformed-image",
            ),
        ],
    )
    async def test_blank_or_malformed_prompt_reports_unavailable_code(
        self, tmp_path, monkeypatch, field, value, side, expected_code
    ):
        pm, project_path = _seed_for("narration", tmp_path)
        _mutate_item(project_path, lambda item: item.__setitem__(field, value))
        _patch_execution(monkeypatch, pm, FakeGenerator())

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        side_preview = getattr(preview, side)
        assert side_preview.text is None
        assert side_preview.unavailable == expected_code

    async def test_refused_generation_input_reports_its_gaps_and_matches_execution(self, tmp_path, monkeypatch):
        """生成会被拒时预览显示不可用与缺口码，与执行期同一份拒绝；视频侧照常渲染。"""
        pm, project_path = _seed_for("narration", tmp_path)
        (project_path / "props" / "玉佩.png").unlink()
        _mutate_item(project_path, lambda item: item.__setitem__("characters_in_segment", ["Alice", "Bob"]))
        generator = FakeGenerator()
        _patch_execution(monkeypatch, pm, generator)

        preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        with pytest.raises(BadRequestError) as refused:
            await generation_tasks.execute_storyboard_task(
                "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": STRUCTURED_IMAGE_PROMPT}
            )

        assert preview.storyboard_image.text is None
        assert preview.storyboard_image.unavailable == "reference_asset_unregistered"
        assert preview.storyboard_image.unavailable_params == refused.value.params
        assert preview.storyboard_image.unavailable_params["gaps"] == [
            {"code": "reference_asset_unregistered", "asset_type": "character", "name": "Bob"},
            {"code": "reference_asset_missing", "asset_type": "prop", "name": "玉佩"},
        ]
        assert preview.video.text
        assert preview.video.unavailable is None
        assert generator.image_calls == []

    async def test_prompt_preview_route_localizes_missing_prop_and_preserves_gaps(self, tmp_path, monkeypatch):
        """路由层把单个资产图缺口渲染为可读四语摘要，同时保留机器可读 gaps 字段。"""
        from lib.i18n import _
        from server.routers.projects.projects import preview_script_item_prompts
        from tests.factories import make_display_names

        pm, project_path = _seed_for("narration", tmp_path)
        (project_path / "props" / "玉佩.png").unlink()
        _patch_execution(monkeypatch, pm, FakeGenerator())

        payload = await preview_script_item_prompts(
            "demo",
            ITEM_ID,
            lambda key, **params: _(key, locale="zh", **params),
            make_display_names("zh"),
            script_file="episode_1.json",
        )
        sb = payload["storyboard_image"]
        assert sb["text"] is None
        assert sb["unavailable_code"] == "reference_asset_missing"
        assert sb["unavailable"] == "道具「玉佩」缺少可用资产图；请先在对应资产页生成资产图"
        assert sb["gaps"] == [{"code": "reference_asset_missing", "asset_type": "prop", "name": "玉佩"}]
        assert payload["video"]["text"]

    async def test_unknown_item_id_is_reported(self, tmp_path, monkeypatch):
        pm, _project_path = _seed_for("narration", tmp_path)
        _patch_execution(monkeypatch, pm, FakeGenerator())

        with pytest.raises(prompt_preview.ScriptItemNotFound):
            await prompt_preview.preview_item_prompts("demo", "episode_1.json", "E9S99")


class TestPromptPreviewTool:
    """MCP 工具层是服务层的薄包装：同一份预览，两个 host 同一入口。"""

    def _services(self, pm: ProjectManager):
        from server.services.runtime import Services

        return Services(projects=pm, workflow_planner=cast(Any, None), capabilities=cast(Any, None))

    def _scope(self, project_path: Path):
        from server.services.runtime import ProjectScope

        return ProjectScope(project_name="demo", data_root=project_path.parent)

    async def _call(self, pm: ProjectManager, project_path: Path, **kwargs):
        from server.services.project.orientation import PromptPreviewRequest, get_prompt_preview
        from server.services.runtime import CallerContext, ToolRequest

        if "item_id" in kwargs:
            kwargs["target_id"] = kwargs.pop("item_id")
        request = PromptPreviewRequest(
            **{"target_type": "script_item", "script": "episode_1.json", "target_id": ITEM_ID, **kwargs}
        )
        return await get_prompt_preview(
            ToolRequest(request),
            self._scope(project_path),
            CallerContext(user_id="default", source="mcp"),
            self._services(pm),
        )

    async def test_returns_the_same_preview_as_the_service(self, tmp_path, monkeypatch):
        pm, project_path = _seed_for("drama", tmp_path)
        _patch_execution(monkeypatch, pm, FakeGenerator())

        outcome = await self._call(pm, project_path)

        assert outcome.problem is None
        expected = await prompt_preview.preview_item_prompts("demo", "episode_1.json", ITEM_ID)
        assert outcome.value is not None
        assert outcome.value.target_type == "script_item"
        assert outcome.value.target_id == expected.item_id
        assert outcome.value.content_mode == expected.content_mode
        assert outcome.value.prompts["storyboard_image"] == expected.storyboard_image
        assert outcome.value.prompts["video"] == expected.video
        assert outcome.value.prompts["video"].unavailable is None
        assert "撑伞走过" in (outcome.value.prompts["video"].text or "")

    async def test_agent_preview_reports_the_same_over_limit_reference_as_the_worker(self, tmp_path, monkeypatch):
        pm, project_path = seed_eight_reference_project(tmp_path)
        generator = FakeGenerator(project_path)
        _patch_execution(monkeypatch, pm, generator, register_artifacts=True)
        lane = fake_resolve_ctx(generator, image_max_reference_images=7)
        use_generation_context(monkeypatch, lane)
        use_image_admission_context(monkeypatch, lane)

        preview = await self._call(pm, project_path)
        with pytest.raises(ImageCapabilityError) as failure:
            await generation_tasks.execute_storyboard_task(
                "demo", ITEM_ID, {"script_file": "episode_1.json", "prompt": "queued prompt"}
            )

        assert preview.value is not None
        sb_prompt = preview.value.prompts["storyboard_image"]
        assert sb_prompt.unavailable == failure.value.code == "image_reference_images_exceeded"
        assert sb_prompt.unavailable_params == failure.value.params
        assert not generator.image_calls

    async def test_unknown_item_is_a_typed_problem(self, tmp_path, monkeypatch):
        pm, project_path = _seed_for("narration", tmp_path)
        _patch_execution(monkeypatch, pm, FakeGenerator())

        outcome = await self._call(pm, project_path, item_id="E9S99")

        assert outcome.value is None
        assert outcome.problem is not None
        assert outcome.problem.code == "item_not_found"

    async def test_script_must_be_a_bare_filename(self, tmp_path, monkeypatch):
        from pydantic import ValidationError

        pm, project_path = _seed_for("narration", tmp_path)
        _patch_execution(monkeypatch, pm, FakeGenerator())

        with pytest.raises(ValidationError, match="纯文件名"):
            await self._call(pm, project_path, script="../other/episode_1.json")

    def test_registered_in_the_tool_catalogue(self):
        """内嵌 host 的工具目录；远程 host 的等价由 test_remote_mcp 的工具集相等断言兜住。"""
        from server.agent_toolset.toolset import ARCREEL_MCP_TOOL_IDS

        assert "get_prompt_preview" in ARCREEL_MCP_TOOL_IDS

    async def test_reference_unit_matches_shared_renderer(self, tmp_path, set_video_request_facts):
        import asyncio

        from lib.script.reference_video.request_projection import project_reference_unit_request
        from server.services.admission.reference_prompt_preview import render_reference_prompt_preview
        from tests.factories import make_display_names, make_video_request_facts

        unit = {"unit_id": "E1U01", "text": "A tree sways in the breeze.", "duration_seconds": 8}
        pm, project_path = _seed_drama(tmp_path)
        mutate_project_json(project_path, lambda p: p.__setitem__("generation_mode", "reference_video"))
        mutate_script_json(
            project_path,
            lambda s: (s.clear(), s.update({"episode": 1, "content_mode": "drama", "video_units": [unit]})),
        )
        set_video_request_facts(make_video_request_facts(route="reference_video"))
        outcome = await self._call(pm, project_path, item_id="E1U01")

        assert outcome.problem is None
        assert outcome.value is not None
        project = pm.load_project("demo")
        script = pm.load_script("demo", "episode_1.json")
        projection = await project_reference_unit_request(
            project=project, script=script, unit=unit, project_path=project_path
        )
        shared = await asyncio.to_thread(
            render_reference_prompt_preview,
            project=project,
            unit=unit,
            project_path=project_path,
            projection=projection,
            translate=lambda key, **params: key,
            names=make_display_names(),
        )
        assert outcome.value.prompts["video"].unavailable is None
        assert outcome.value.prompts["video"].text == shared["text"]
        assert "A tree sways in the breeze." in (outcome.value.prompts["video"].text or "")
        assert outcome.value.prompts["storyboard_image"].unavailable == "storyboard_script_required"

    async def test_reference_product_preview_exposes_structured_gap_and_image_recovery(
        self, tmp_path, set_video_request_facts
    ):
        import asyncio

        from lib.i18n import _
        from lib.script.reference_video.request_projection import project_reference_unit_request
        from server.services.admission.reference_prompt_preview import render_reference_prompt_preview
        from tests.factories import make_display_names, make_video_request_facts

        pm, project_path = _seed_for("ad", tmp_path)
        (project_path / "products" / "保温杯.png").unlink()
        mutate_project_json(project_path, lambda p: p.__setitem__("generation_mode", "reference_video"))
        unit = {"unit_id": "E1U01", "text": "@[保温杯] 放在桌上。", "duration_seconds": 8}
        script = {"episode": 1, "content_mode": "ad", "video_units": [unit]}
        mutate_script_json(project_path, lambda s: (s.clear(), s.update(script)))
        project = pm.load_project("demo")
        set_video_request_facts(make_video_request_facts(route="reference_video"))
        projection = await project_reference_unit_request(
            project=project, script=script, unit=unit, project_path=project_path
        )

        preview = await asyncio.to_thread(
            render_reference_prompt_preview,
            project=project,
            unit=unit,
            project_path=project_path,
            projection=projection,
            translate=_,
            names=make_display_names(),
        )
        assert preview["unavailable_code"] == "reference_asset_missing"
        assert preview["gaps"] == [{"code": "reference_asset_missing", "asset_type": "product", "name": "保温杯"}]
        assert preview["unavailable"] == "商品「保温杯」缺少可用参考图片；请先生成资产图（商品也可上传商品原图）"

        item_preview = await prompt_preview.preview_item_prompts("demo", "episode_1.json", "E1U01", projects=pm)
        assert item_preview.video.unavailable == "reference_asset_missing"
        assert item_preview.video.unavailable_params["gaps"] == preview["gaps"]

    async def test_reference_project_reads_units_despite_residual_storyboard_items(
        self, tmp_path, monkeypatch, set_video_request_facts
    ):
        """残留的分镜数组不改变路径：参考生视频项目按生成模式读 video_units，与执行期相同。"""
        from tests.factories import make_video_request_facts

        pm, project_path = _seed_drama(tmp_path)
        mutate_project_json(project_path, lambda p: p.__setitem__("generation_mode", "reference_video"))
        unit = {"unit_id": "E1U01", "text": "A tree sways in the breeze.", "duration_seconds": 8}
        mutate_script_json(project_path, lambda s: s.__setitem__("video_units", [unit]))
        _patch_execution(monkeypatch, pm, FakeGenerator())
        set_video_request_facts(make_video_request_facts(route="reference_video"))

        outcome = await self._call(pm, project_path, item_id="E1U01")

        assert outcome.problem is None
        assert outcome.value is not None
        assert outcome.value.prompts["video"].unavailable is None
        assert "A tree sways in the breeze." in (outcome.value.prompts["video"].text or "")

    async def test_stray_unit_in_storyboard_project_stays_not_found(self, tmp_path, monkeypatch):
        """分镜图生视频项目不会按 video_units 生成，失配剧本的单元不能预览出一份不会发出的文本。"""
        pm, project_path = _seed_drama(tmp_path)
        unit = {"unit_id": "E1U01", "text": "A tree sways in the breeze.", "duration_seconds": 8}
        mutate_script_json(
            project_path,
            lambda s: (s.clear(), s.update({"episode": 1, "content_mode": "drama", "video_units": [unit]})),
        )
        _patch_execution(monkeypatch, pm, FakeGenerator())

        outcome = await self._call(pm, project_path, item_id="E1U01")

        assert outcome.value is None
        assert outcome.problem is not None
        assert outcome.problem.code == "item_not_found"
